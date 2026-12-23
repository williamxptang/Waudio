"""A model worker: python -m waudio.worker (started by worker/client.py, never by hand).

It loads one model and runs it for the engine until told to quit or until its stdin closes; then the
process exits, and everything the model took goes back to the system: the weights, the model
libraries (mlx, torch, …) and the memory they kept. The engine itself never imports them.

The engine may be on this computer (a pipe) or far away (a link: worker/protocol.py). Nothing here ever
waits on it mid-call: a handler's method gets a Call, sends events with call.emit (never answered) and
checks call.stopped() between steps (the engine's "cancel", read by a thread of its own).

For a far engine, a handler warms its model up while it starts (in __init__: compiling kernels, a first run),
where the start's allowance covers it: mid-call, a step that holds Python's lock longer than the engine's
link deadline (2 s) keeps the heartbeat back and is taken for a lost link.
"""
import faulthandler, logging, os, queue, sys, threading, time

import numpy as np

from .. import NAME, VERSION, priority
from ..procname import name_process
from . import protocol

PARTIAL_EVERY_S = 0.1  # a dictation's text so far goes to the engine at most this often (each time whole: bounded)
ENGINE_GONE_GRACE_S = 2  # after the engine's side closes, the process ends within this long, even if a model mid-call
                         # never looks up (an ordinary end, nothing running, is over well before)


class WorkerMismatch(RuntimeError):
    """The engine speaks another protocol than this worker (another version of the app on the other side)."""


class CallCancelled(RuntimeError):
    """The engine asked a call to stop that can only stop by giving up (a page half read)."""


class Call:
    """What a handler's method gets besides its args and arrays: emit(name, args, arrays) sends an event to
    the engine (a chunk of speech, a page's progress; never answered); stopped() is true once the engine
    asked this call to stop, or has gone."""

    def __init__(self, writer, stopped, cid=None):
        self._writer, self._stopped, self._cid = writer, stopped, cid

    def emit(self, name, args=None, arrays=()):
        self._writer.send({"op": "event", "id": self._cid, "name": name, "args": args or {}}, arrays)

    def stopped(self):
        return self._stopped()


class Asr:
    """Speech to text: a runner from engine/models (models.load_here)."""
    methods = ("transcribe", "rollback")

    def __init__(self, start):
        from ..engine import models
        self.runner = models.load_here(start["runner"], start["model"])
        self.info = {}

    def transcribe(self, args, arrays, call):
        from ..engine.safeguards import STOP_RULES
        rule = args.get("stop")
        if rule is not None and rule not in STOP_RULES:
            raise ValueError(f"no stop rule {rule!r}")
        check = STOP_RULES.get(rule, lambda so_far: False)
        last = [None]  # when the last partial went (None: none yet)

        def should_stop(so_far):  # beside the model: no round trip per check
            if call.stopped():
                return True  # nothing more is sent once the stop has come
            if args.get("partial") and (last[0] is None or time.monotonic() - last[0] >= PARTIAL_EVERY_S):
                call.emit("partial", {"text": so_far})  # the text so far, never answered
                last[0] = time.monotonic()
            return check(so_far)
        lang, text, raw, *capped = self.runner.transcribe(arrays[0], args["language"], args["max_tokens"], args["context"],
                                                          should_stop, prefix=args["prefix"], strict=args["strict"],
                                                          draft=args.get("draft", ""))
        return [lang, text, raw, bool(capped and capped[0])], []

    def rollback(self, args, arrays, call):
        return self.runner.rollback(args["raw"], args["tokens"]), []


class Tts:
    """Text to speech: engine/tts.py's TtsEngine, model and all."""
    methods = ("speak",)

    def __init__(self, start):
        from ..engine.tts import TtsEngine
        self.engine = TtsEngine(start["cfg"])
        self.engine.load()
        self.info = {"sample_rate": int(self.engine.sample_rate), "is_breeze": self.engine.is_breeze}

    def speak(self, args, arrays, call):
        self.engine.cfg = args["cfg"]  # the settings as they are now (they change while it is loaded)
        self.engine.sampling = {k: v for k, v in (args.get("options") or {}).items()
                                if k in ("temperature", "top_p", "top_k")}  # the owner's, for this model
        from ..engine.tts import Moody
        on_chunk = (lambda a: call.emit("chunk", {}, [protocol.audio(np.asarray(a, np.float32))])) if args["stream"] else None
        persona = Moody(args["persona_text"]) if args.get("mood") and args["persona_text"] else args["persona_text"]
        audio = self.engine.speak(args["text"], should_stop=call.stopped, voice=args["voice"],
                                  persona_text=persona, on_chunk=on_chunk, speed=args.get("speed", 1.0))
        return None, [protocol.audio(np.asarray(audio, np.float32))]


class Ocr:
    """Page reading: engine/ocr/page.py's PageReader, the models of one setup."""
    methods = ("read",)

    def __init__(self, start):
        from ..engine.ocr.page import PageReader
        self.reader = PageReader.load(start["setup"], start["models_dir"], start.get("reader"))
        self.info = self.reader.info

    def read(self, args, arrays, call):
        def progress(info):  # after each block: say so, and give up if the engine asked to stop
            call.emit("progress", info)
            if call.stopped():
                raise CallCancelled("stopped mid-page")
        return self.reader.read(arrays[0], progress=progress, route=args.get("route")), []


HANDLERS = {"asr": Asr, "tts": Tts, "ocr": Ocr}


def serve(handlers, inp, out, exit_when_gone=False):
    """Answer the engine's messages until quit or the end of inp. A thread of its own reads inp (so a
    cancel reaches a call while its model works) and another says "alive" every HEARTBEAT_S. With "watch"
    at the start (a far engine), a third ends the process when nothing has come from the engine for that
    many seconds: its link is gone, and the model's memory is better given back."""
    writer = protocol.Writer(out)
    inbox = queue.Queue()
    cancelled = set()  # ids of calls the engine asked to stop
    gone = threading.Event()  # the engine's side has closed
    heard = [time.monotonic()]  # when anything last came from the engine (any piece of a message)

    def stamp():
        heard[0] = time.monotonic()

    def read():
        stream = protocol.Stamped(inp, stamp)
        try:
            while (msg := protocol.recv(stream)) is not None:
                if msg[0].get("op") == "alive":
                    continue  # the engine is there: stamped, nothing else
                if msg[0].get("op") == "cancel":
                    if msg[0].get("id") is not None:  # a cancel names its call: never another
                        cancelled.add(msg[0]["id"])
                else:
                    inbox.put(msg)
        except Exception as e:  # the stream ended, or brought what isn't a message: either way the engine is gone to us
            if not isinstance(e, (OSError, EOFError)):
                log.warning(f"the engine sent what isn't a message ({type(e).__name__}: {e}); ending")
        gone.set()
        inbox.put(None)
        # a model mid-call may never look up: the process ends after the grace regardless (a daemon timer:
        # an ordinary end, nothing running, doesn't wait for it)
        if exit_when_gone:  # the worker process only: never the process of a test that runs serve() itself
            timer = threading.Timer(ENGINE_GONE_GRACE_S, lambda: os._exit(0))
            timer.daemon = True
            timer.start()

    def beat():
        while not gone.wait(protocol.HEARTBEAT_S):
            try:
                writer.send({"op": "alive"})
            except (OSError, ValueError):
                return

    def watch(seconds):
        while not gone.wait(0.25):
            if time.monotonic() - heard[0] > seconds:
                log.warning(f"nothing from the engine for {seconds:g} s: its link is gone; ending")
                os._exit(0)

    threading.Thread(target=read, daemon=True).start()
    threading.Thread(target=beat, daemon=True).start()
    handler = None
    while (msg := inbox.get()) is not None:
        header, arrays = msg
        try:
            if header["op"] == "quit":
                return
            if header["op"] == "start":
                if header.get("protocol") != protocol.PROTOCOL:
                    raise WorkerMismatch(f"the engine speaks protocol {header.get('protocol')} ({NAME} {header.get('version', 'before 0.5')}); "
                                         f"this model worker speaks protocol {protocol.PROTOCOL} ({NAME} {VERSION})")
                writer.pack = bool(header.get("pack"))
                if header.get("watch"):
                    threading.Thread(target=watch, args=(float(header["watch"]),), daemon=True).start()
                if header.get("kind") not in handlers:
                    raise ValueError(f"this model worker has no {header.get('kind')!r} models; it has {sorted(handlers)}")
                handler = handlers[header["kind"]](header)
                priority.wire_model()  # its weights stay in RAM while it is loaded
                writer.send({"op": "ready", "info": handler.info, "protocol": protocol.PROTOCOL, "version": VERSION,
                             "kinds": sorted(handlers)})
            elif header["op"] == "call":
                if handler is None:
                    raise ValueError("no model started")
                if header["method"] not in handler.methods:
                    raise ValueError(f"no method {header['method']!r}")
                cid = header.get("id")
                call = Call(writer, lambda: gone.is_set() or (cid is not None and cid in cancelled), cid)
                try:
                    value, outs = getattr(handler, header["method"])(header.get("args") or {}, arrays, call)
                finally:
                    if cid is not None:  # this call's cancel and any older one that came too late: done with
                        cancelled.difference_update([i for i in list(cancelled) if i <= cid])
                writer.send({"op": "result", "id": cid, "value": value}, outs)
        except protocol.LinkClosed:
            return  # the engine is gone: nobody to answer
        except Exception as e:
            if isinstance(e, WorkerMismatch):
                log.warning(f"refused: {e}")  # expected between versions: no traceback
            else:
                log.exception(f"{header.get('op')} {header.get('method') or header.get('kind', '')} failed")
            try:
                writer.send({"op": "error", "id": header.get("id"), "type": type(e).__name__, "message": str(e)})
            except protocol.LinkClosed:
                return


_crash_file = None  # kept open: faulthandler writes to it from a signal handler


def trace_crashes(path):
    """A crash in C (a segfault in a model library) writes Python's stacks here: the app's side puts
    them in its error instead of an exit code alone (worker/client.py)."""
    global _crash_file
    if not path:
        return
    try:
        _crash_file = open(path, "w")
        faulthandler.enable(file=_crash_file, all_threads=True)
    except OSError as e:
        log.warning(f"no crash trace ({e})")


def main(handlers=HANDLERS):
    # the messages get their own copy of stdout; fd 1 itself then goes to stderr, so whatever a model
    # library prints (Python or C) lands in the log instead of in the middle of a message
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format=f"%(asctime)s model worker {os.getpid()}: %(message)s")
    trace_crashes(os.environ.get("WAUDIO_CRASH_LOG"))
    name_process(f"{NAME.lower()}-worker")  # what ps and top call it on the model server's machine
    priority.urgent_thread()  # this thread runs the model: its work is waited for
    # the messages are read from a copy of fd 0 without a buffer: the reading thread is still waiting on it
    # when the process ends, and a buffered stdin's lock held then makes Python abort at shutdown
    inp = os.fdopen(os.dup(0), "rb", buffering=0)
    try:
        serve(handlers, inp, out, exit_when_gone=True)
    finally:
        try:
            out.close()  # here, not at Python's exit: a link already gone is no news then
        except OSError:
            pass


log = logging.getLogger("waudio.worker")

if __name__ == "__main__":
    main()
