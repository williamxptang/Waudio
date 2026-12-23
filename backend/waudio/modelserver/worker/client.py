"""The engine's side of a model worker (worker/__main__.py): start one, call it, close it.

Closing it ends the process, so all the memory the model took goes back to the system. A worker
that crashes, is killed or stops answering raises WorkerDied; the engine stays up.

The worker may run here (a pipe) or far away (over_network: its command reaches it through a link, e.g.
SSH). Over a link the marked arrays are packed (protocol.audio, protocol.image), and a link with no word
at all for LINK_TIMEOUT_S (not even the worker's "alive") counts as lost. Nothing in a call waits on the
engine: events come in and are handled here, and should_cancel is checked here, which sends "cancel".
(The model server's own copy of the app's worker/client.py (server split phase 3): the server runs without the app's code.)
"""
import collections, logging, os, queue, signal, subprocess, sys, threading, time
from pathlib import Path

from ..identity import NAME, VERSION
from . import protocol

LOAD_TIMEOUT_S = 600    # loading a model from disk
QUIET_TIMEOUT_S = 120   # a call with no word from the worker for this long: it hangs, and is killed
                        # ("alive" doesn't count: a hung model still sends it)
LINK_TIMEOUT_S = 2.0    # a far link with nothing at all for this long, not even "alive": lost (4 heartbeats)
START_LINK_TIMEOUT_S = 30.0  # the same while a far worker starts: connecting, a cold Python, a model load and its
                        # warm-up, which may hold Python's lock long enough to keep the heartbeat back. Mid-call a
                        # step holding it longer than LINK_TIMEOUT_S would be taken for a lost link: a far worker's
                        # handler warms up while it starts (worker/__main__.py)
ENGINE_WATCH_S = 10.0   # a far worker that hears nothing from its engine for this long ends itself (its model's
                        # memory freed): the engine says "alive" every HEARTBEAT_S over a far link
POLL_S = 0.02           # how often a call asks should_cancel while it waits
CANCEL_WAIT_S = 10.0    # a call told to stop that hasn't answered within this long (a model that ignores it): ended
CLOSE_WAIT_S = 3        # after quit, before it is killed
BACKEND = Path(__file__).resolve().parents[__package__.count(".") + 1]  # the folder holding the top package, however deep this is
CRASH_DIR = None        # where a worker's crash trace goes (worker-<kind>.crash.log): set by the app to
                        # its logs folder (app.setup_logging); None (tests, tools): no trace file
TRACE_LINES = 12        # of it, at most, in the error
TRACE_WIDTH = 160       # characters of each of those lines (its end: the file and the function)

log = logging.getLogger("waudio")


class WorkerDied(RuntimeError):
    """The model worker exited, crashed or stopped answering."""


class WorkerError(RuntimeError):
    """The model raised an error. Each one is a subclass named after the worker's own exception."""


class WorkerMismatch(RuntimeError):
    """The worker speaks another protocol (another version of the app on the other side): refused at the
    start, before its model loads."""


def command():
    """(argv, extra env) that start a worker. In the app: "<NAME> Models" (packaging/macos/build_app.sh),
    Python under that name beside "<NAME> Engine", so Activity Monitor tells the two apart; it runs
    this venv as the engine's host does (__PYVENV_LAUNCHER__). Anywhere else: this Python."""
    launched = Path(sys.orig_argv[0]) if sys.orig_argv else Path()
    if launched.name == f"{NAME} Engine":
        exe = launched.parents[3] / f"{NAME} Models.app" / "Contents" / "MacOS" / f"{NAME} Models"
        if os.access(exe, os.X_OK):
            return [str(exe), "-m", __package__], {"__PYVENV_LAUNCHER__": sys.executable}
    return [sys.executable, "-m", __package__], {}  # this package's own worker (the server's)


def crash_log(kind):
    """The file a worker of this kind writes its crash trace to, emptied now (an old crash's trace is
    never taken for a new one's), or None if there is no CRASH_DIR."""
    if CRASH_DIR is None:
        return None
    path = Path(CRASH_DIR) / f"worker-{kind}.crash.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    except OSError:
        return None
    return path


class Worker:
    def __init__(self, start, cmd=None, timeout=LOAD_TIMEOUT_S, over_network=False):
        """start: the start message ({"kind": "asr" | "tts" | "ocr", …}). Returns once the model is loaded.
        over_network: cmd reaches the worker through a link far away (packing, the link deadline)."""
        argv, env = cmd or command()
        self.crash_log = crash_log(start.get("kind") or "model")
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=BACKEND, start_new_session=True,
                                     env={**os.environ, **env, **({"WAUDIO_CRASH_LOG": str(self.crash_log)} if self.crash_log else {})})
        self.writer = protocol.Writer(self.proc.stdin, pack=over_network)
        self.link_timeout = LINK_TIMEOUT_S if over_network else None
        self.over_network = over_network
        self.inbox = queue.Queue()
        self.heard = time.monotonic()  # when the last word of any kind came (the reading thread stamps it)
        self.lock = threading.Lock()  # one call at a time
        self.calls = 0  # call ids: a cancel names the call it stops
        self.sent = collections.Counter()  # messages sent to the worker, by op (heartbeats aside): a call is one, its stop another
        self.got = collections.Counter()  # events received from the worker, by name (handled or not)
        threading.Thread(target=self._read, daemon=True).start()
        if over_network:
            threading.Thread(target=self._beat, daemon=True).start()
            threading.Thread(target=self._watch_sending, daemon=True).start()
        try:
            self._send({"op": "start", **({"watch": ENGINE_WATCH_S} if over_network else {}), **start,
                        "protocol": protocol.PROTOCOL, "version": VERSION, "pack": over_network})
            header, _ = self._next(timeout, link_timeout=START_LINK_TIMEOUT_S if over_network else None)
            if header["op"] == "error":
                if header.get("type") == "WorkerMismatch":
                    raise WorkerMismatch(header.get("message", ""))
                raise worker_error(header)
            if header.get("protocol") != protocol.PROTOCOL:
                raise WorkerMismatch(f"the model worker speaks protocol {header.get('protocol')} ({NAME} {header.get('version', 'before 0.5')}); "
                                     f"this engine speaks protocol {protocol.PROTOCOL} ({NAME} {VERSION})")
        except BaseException:
            self.close()
            raise
        self.info = header.get("info") or {}
        self.peer = {"protocol": header.get("protocol"), "version": header.get("version"), "kinds": header.get("kinds")}
        if self.peer["version"] != VERSION:  # the same protocol, so they work together; worth knowing when they don't
            log.info(f"model worker {self.proc.pid} runs {NAME} {self.peer['version']}; this engine {VERSION}")
        log.info(f"model worker {self.proc.pid} started ({start.get('kind')}{', over the network' if over_network else ''})")

    @property
    def alive(self):
        return self.proc.poll() is None

    @property
    def pid(self):
        return self.proc.pid

    def call(self, method, args=None, arrays=(), events=None, should_cancel=None, timeout=QUIET_TIMEOUT_S):
        """-> (value, arrays). events: {name: fn(args, arrays)}, run here as the worker's events come in (it
        never waits for them; one it has no fn for is skipped). should_cancel(): checked every POLL_S and
        after each event; once true the worker is told to stop, and events still on their way are dropped
        (nothing plays after a stop). An error in an event's fn or in should_cancel stops the call the
        same way and is raised here once the worker has answered. Given up here some other way (Ctrl-C),
        the worker is told to stop too, so the next call isn't kept waiting behind this one. A stop asked for
        while the call itself is still going up (a big page on a slow link) is sent right after it: a message
        is never abandoned midway, which would end the worker."""
        events = events or {}
        with self.lock:
            self.calls += 1
            cid = self.calls
            began = time.monotonic()
            sent, answered = 0, False
            failed, cancelled = None, False

            stop_by = None  # once told to stop, the answer is due by then

            def cancel():
                nonlocal cancelled, stop_by
                if not cancelled:
                    self._send({"op": "cancel", "id": cid})  # sent first: an interrupt before it leaves it still to send
                    cancelled = True
                    stop_by = time.monotonic() + CANCEL_WAIT_S

            def poll():
                nonlocal failed
                if cancelled or not should_cancel:
                    return
                try:
                    stop = should_cancel()
                except Exception as e:
                    failed, stop = e, True
                if stop:
                    cancel()

            quiet_by = time.monotonic() + timeout  # this call's answer or next event is due by then
            try:
                sent = self._send({"op": "call", "id": cid, "method": method, "args": args or {}}, arrays)  # Ctrl-C mid-write: below
                while True:
                    # nothing of this call's in time (another call's chatter doesn't count), or told to stop and still going
                    stopping = stop_by is not None and stop_by <= quiet_by
                    header, got = self._next(
                        (stop_by if stopping else quiet_by) - time.monotonic(), poll if should_cancel else None, self.link_timeout,
                        said=f"the model worker didn't stop within {CANCEL_WAIT_S:g} s of being told and was stopped" if stopping
                        else f"the model worker stopped answering for {timeout:g} s and was stopped")
                    if header.get("id") != cid:
                        continue  # not this call's: from one given up on earlier, or a stray message
                    quiet_by = time.monotonic() + timeout
                    if header["op"] in ("result", "error") and failed:
                        raise failed
                    if header["op"] == "result":
                        answered = True
                        return header.get("value"), got
                    if header["op"] == "error":
                        raise worker_error(header)
                    if header["op"] == "event":
                        self.got[header.get("name")] += 1
                    if header["op"] == "event" and not cancelled:
                        fn = events.get(header.get("name"))
                        try:
                            if fn:
                                fn(header.get("args") or {}, got)
                        except Exception as e:
                            failed = e
                            cancel()
                            continue
                        poll()
            except BaseException as e:
                if not isinstance(e, Exception) and self.alive:  # Ctrl-C and the like: the worker stops this call
                    if self.writer.broken:  # it came mid-write: half a message is on the stream, so the worker can't go on
                        self._end()
                    else:
                        try:
                            cancel()
                        except BaseException:
                            pass
                raise
            finally:
                if self.over_network:  # what crossed the link and how long it took, however the call ended (Plan 5's targets)
                    log.info(f"model worker {self.proc.pid} {method}: sent {sent / 1e6:.2f} MB, "
                             f"{'answered' if answered else 'ended'} in {time.monotonic() - began:.2f} s")

    def kill_group(self):
        """SIGKILL to the worker and every process it started (its own process group)."""
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self.proc.kill()

    def close(self):
        """Quit (killed if it doesn't within CLOSE_WAIT_S) and reap the process. Safe to call twice."""
        self.closing = True  # the reading thread may meet the closed pipe: no news
        if self.alive:
            if self.lock.acquire(blocking=False):  # a call in progress on another thread: just kill it
                try:
                    self._send({"op": "quit"})
                    self.proc.wait(CLOSE_WAIT_S)
                except (WorkerDied, subprocess.TimeoutExpired):
                    pass
                finally:
                    self.lock.release()
            if self.alive:
                self.kill_group()
        self.proc.wait()
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except OSError:
                pass

    def _send(self, header, arrays=()):
        """-> the bytes sent. A value that can't be sent (JSON can't carry it) is the caller's error, raised as it
        is; the stream and the worker are untouched."""
        try:
            size = self.writer.send(header, arrays)
            self.sent[header["op"]] += 1
            return size
        except protocol.LinkClosed:
            if getattr(self, "stalled", False):
                raise WorkerDied(f"the link to the model worker stalled while sending for {LINK_TIMEOUT_S:g} s and was closed") from None
            raise self._died() from None

    def _next(self, timeout, poll=None, link_timeout=None, said=None):
        """The worker's next message ("alive" never gets this far). WorkerDied after timeout seconds with
        none (a hung model), or after link_timeout with nothing at all (a lost link: the reading thread
        stamps self.heard at every word, so a link that died while idle is seen at once). poll(): called
        at least every POLL_S while waiting. said: the error's words when timeout runs out."""
        deadline = time.monotonic() + timeout
        while True:
            now = time.monotonic()
            wait = deadline - now
            if link_timeout:
                wait = min(wait, self.heard + link_timeout - now)
            if poll:
                wait = min(wait, POLL_S)
            try:
                msg = self.inbox.get(timeout=max(wait, 0))
            except queue.Empty:
                now = time.monotonic()
                if now >= deadline:
                    self._end()
                    raise WorkerDied(said or f"the model worker stopped answering for {timeout:g} s and was stopped") from None
                if link_timeout and now - self.heard >= link_timeout:
                    self._end()
                    raise WorkerDied(f"the link to the model worker went silent for {link_timeout:g} s and was closed") from None
                if poll:
                    poll()
                continue
            if msg is None:  # its output ended, or made no sense: a worker still running then is no use
                raise self._died()
            return msg

    def _died(self):
        """WorkerDied for a worker whose output ended: its exit code and, if it crashed in C (a
        segfault in a model library), the trace faulthandler left."""
        code = self._end()
        trace = ""
        try:
            lines = crashed_first([l.rstrip() for l in self.crash_log.read_text(errors="replace").splitlines() if l.strip()])
            if lines:
                cut = lambda l: l if len(l) <= TRACE_WIDTH else "…" + l[-(TRACE_WIDTH - 1):]  # a frame's end names it
                trace = "\n" + "\n".join(cut(l) for l in lines[:TRACE_LINES]) + f"\n(all of it: {self.crash_log})"
        except (AttributeError, OSError):
            pass
        if trace:
            log.error(f"model worker {self.proc.pid} crashed (code {code}):{trace}")
        return WorkerDied(f"the model worker has exited (code {code}){trace}")

    def _end(self):
        """Kill it if it still runs, reap it -> its exit code."""
        if self.alive:
            self.proc.kill()
        return self.proc.wait()

    def _stamp(self):
        self.heard = time.monotonic()

    def _watch_sending(self):
        """Over a far link: a message whose writing has made no progress for LINK_TIMEOUT_S (the link stalled with
        its buffers full: a cut cable while a page goes up) ends the worker, so the blocked write fails and the
        call raises instead of hanging."""
        while self.alive:
            time.sleep(0.25)
            since = self.writer.sending
            if since is not None and time.monotonic() - since > LINK_TIMEOUT_S:
                log.warning(f"model worker {self.proc.pid}: sending stalled for {LINK_TIMEOUT_S:g} s; the link is gone")
                self.stalled = True
                self._end()
                return

    def _beat(self):
        """Over a far link: "alive" every HEARTBEAT_S, so the far worker knows its engine is there (worker/__main__.py
        watch); ends with the worker."""
        while self.alive:
            time.sleep(protocol.HEARTBEAT_S)
            try:
                self.writer.send({"op": "alive"})
            except (OSError, ValueError):
                return

    def _read(self):
        # unbuffered (the pipe's raw file), stamped at every piece: a big message crossing a slow link is no silence
        stream = protocol.Stamped(self.proc.stdout.raw, self._stamp)
        try:
            while (msg := protocol.recv(stream)) is not None:
                if msg[0].get("op") != "alive":  # a heartbeat only stamps the time: none pile up while idle
                    self.inbox.put(msg)
        except Exception as e:  # the stream ended, or brought what isn't a message: either way this worker is no use
            if not isinstance(e, (OSError, EOFError)) and not getattr(self, "closing", False):
                log.warning(f"model worker {self.proc.pid} sent what isn't a message ({type(e).__name__}: {e})")
        self.inbox.put(None)


def crashed_first(lines):
    """A crash trace's lines with the crashing thread's stack ("Current thread …") right after the error
    line, ahead of the worker's other threads (the reader and the heartbeat, which only wait): the error
    shows TRACE_LINES of it, and those should say where it crashed."""
    blocks, head = [], []
    for line in lines:
        if line.startswith(("Thread 0x", "Current thread 0x")):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
        else:
            head.append(line)
    blocks.sort(key=lambda b: not b[0].startswith("Current thread"))  # stable: the others keep their order
    return head + [l for b in blocks for l in b]


def worker_error(header):
    return type(str(header.get("type") or "Error"), (WorkerError,), {})(header.get("message", ""))
