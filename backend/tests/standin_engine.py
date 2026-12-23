#!/usr/bin/env python3
"""A stand-in model engine for the model server's checks (test_modelserver_*.py): a tiny HTTP server with the shape of
the real ones on the model server — llama-server (`/health` answers 503 while loading, 200 when ready) and breeze-server
(`/v1/unload`, `/v1/load`, `/health` saying `loaded`, `busy`, `idle_seconds`). Its misbehaviours are chosen with flags:

  --start-s S          take S seconds before /health says ready (a model load)
  --hang               never become ready (a hung start)
  --crash-after S      exit with code 3 S seconds after becoming ready (a crash mid-run)
  --die-starting S     exit with code 3 S seconds after launch, before ever being ready (a start that exits)
  --die-starting-once PATH  as --die-starting 0.2 the first time (PATH is made then); every later start is fine
  --die-starting-later PATH  the first start is fine (PATH is made then); every later one dies as --die-starting 0.2
  --deaf-after S       stop answering /health S seconds after becoming ready (process alive, server wedged)
  --ignore-unload      accept /v1/unload but never unload (and keep the memory)
  --crash-in-request   exit with code 3 while answering POST /slow (a crash mid-request)
  --garble-after S     S seconds after becoming ready, /health answers with a cut-off body (a broken reply, not a
                       socket error)
  --bad-status         /health always answers with a status line that isn't HTTP (never ready)
  --trickle-after S    S seconds after becoming ready, /health answers one byte every 0.2 s (a reply that never ends)
  --unload-s S         /v1/unload answers at once but the model is unloaded only S seconds later (a slow unload)
  --load-s S           /v1/load answers at once but the model is loaded only S seconds later (a slow load)
  --crash-in-load      exit with code 3 0.3 s after answering /v1/load (a crash while loading)
  --crash-in-unload    exit with code 3 0.3 s after answering /v1/unload (a crash while unloading)
  --die-on-unload      exit with code 3 on /v1/unload, before answering it (a crash during the request)
  --hang-models        GET /v1/models never answers (a wedged engine whose health still says ready)
  --drop-models        GET /v1/models closes the connection without an answer
  POST /v1/slow-close  always there: an answer that ends with the connection (no length, not chunked): one byte, then
                       silence for 5 s (a long think), then one byte every 0.1 s; a caller that hangs up meanwhile is
                       recorded ("caller gone"), during the silence too
  --also-listen-all    also listen on 0.0.0.0 (a port of its own), as an engine that ignores its --host would
  --child              start two children in the engine's process group (to prove the whole group is stopped): one
                       that leaves a mark and exits on SIGTERM (a polite stop reached it), one that ignores SIGTERM
                       (only SIGKILL to the group ends it)
  --mark PATH          where the polite child leaves its mark
  --pidfile PATH       write "pid [child_pid]" here once listening
  --record PATH        append one JSON line per call (method, path with query, body, X-Test header) and one when a
                       caller hangs up before its answer is complete ("caller gone")
  --answer-s S         a non-streamed chat answer takes S seconds (a long generation; a caller that hangs up meanwhile
                       is noticed, as llama-server does)
  --answer-when PATH   a non-streamed chat answer is held until PATH exists (the check says when: no race with a slow
                       machine), for as long as that takes; a caller that hangs up meanwhile is noticed too
  --stream-n N         a streamed chat answer has N pieces (default 5), --stream-gap S apart (default 0.05)
  --cut-body           a non-streamed chat answer promises 1000 bytes, sends 100 and hangs up (an engine dying
                       mid-answer)
  --asr-say TEXT       POST /completion with "stream" answers TEXT a word at a time as llama-server's events (one token
                       each, --asr-gap S apart, default 0.01), stopping at n_predict ("limit") or the end ("eos")
  --voices-dir DIR     breeze-server's calls: POST /v1/voices saves <name>.breeze there; POST /v1/audio/speech (form
                       data; a voice_id must be saved) streams --speech-chunks N pieces (default 4) of 0.2 s of 16-bit
                       24 kHz sound, --speech-gap S apart (default 0.02)
  --asr-fail           POST /completion answers 400 (an audio the engine refuses)
  --asr-cut N          POST /completion sends N tokens and hangs up without its stop event
  --bake-chunks N      a speech call with ref_audio (a bake) streams N pieces (default: --speech-chunks)
  --odd-chunks         speech pieces of odd lengths (a 16-bit sample split between two of them)
  --bake-close         a bake's sound comes as a body that ends when the connection closes (not chunked)
  --asr-fail-status N  --asr-fail answers with this status (default 400)
  --short-bakes-from N from the Nth bake on (counted across restarts, in the voices folder) a bake is one piece
  --sleepy            llama-server's context sleep: POST /sleep puts it to sleep, GET /props says is_sleeping,
                       POST /tokenize wakes it (after --wake-s S)
  --speech-cut         a reading (not a bake) sends two pieces and drops the connection (an engine dying mid-read)
  --props-fail         asleep (--sleepy), GET /props says so once, then answers 500 (its sleep state can't be read)
  --stream-cut         a streamed chat answer sends two pieces and drops the connection (an engine dying mid-answer)
  --speech-loud        read-aloud's sound is a clear tone (0.3) instead of a near-silent one
  --slot-files         POST /slots/N?action=save|restore (llama-server's --slot-save-path): slot 0 holds a prompt
  --bake-busy          a bake is answered 409 (busy, as breeze-server says when its one slot is taken)
  --forget-saved       saved voices are known only to this run (a restart forgets them; their files stay)
LLM calls with llama-server's shapes: GET /v1/models, /models, /props; POST /v1/chat/completions (streamed as SSE
with "timings" and "usage" in the last piece, or one JSON answer with both), /completion, /tokenize. Answers are
made from the request, so the same request always gets the same answer.

  python backend/tests/standin_engine.py --host 127.0.0.1 --port 18090 [flags]
"""
import argparse, json, os, select, socket, subprocess, sys, threading, time
MODEL_FILE = "/models/LLM/standin-model.gguf"  # where its model is, as llama-server names it (a path)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

a = argparse.ArgumentParser()
a.add_argument("--hang-models", action="store_true")
a.add_argument("--drop-models", action="store_true")
a.add_argument("--die-on-unload", action="store_true")
a.add_argument("--also-listen-all", action="store_true")
a.add_argument("--port", type=int, required=True)
a.add_argument("--host", default="127.0.0.1")
a.add_argument("--start-s", type=float, default=0.0)
a.add_argument("--hang", action="store_true")
a.add_argument("--crash-after", type=float)
a.add_argument("--die-starting", type=float)
a.add_argument("--die-starting-once")
a.add_argument("--die-starting-later")
a.add_argument("--deaf-after", type=float)
a.add_argument("--ignore-unload", action="store_true")
a.add_argument("--crash-in-request", action="store_true")
a.add_argument("--garble-after", type=float)
a.add_argument("--bad-status", action="store_true")
a.add_argument("--trickle-after", type=float)
a.add_argument("--unload-s", type=float, default=0.0)
a.add_argument("--load-s", type=float, default=0.0)
a.add_argument("--crash-in-load", action="store_true")
a.add_argument("--crash-in-unload", action="store_true")
a.add_argument("--child", action="store_true")
a.add_argument("--pidfile")
a.add_argument("-m", "--model")  # a model file, as llama-server takes it (only its name is read: the modes' names)
a.add_argument("--record")
a.add_argument("--answer-s", type=float, default=0.0)
a.add_argument("--answer-when")
a.add_argument("--stream-n", type=int, default=5)
a.add_argument("--stream-gap", type=float, default=0.05)
a.add_argument("--cut-body", action="store_true")
a.add_argument("--asr-say")
a.add_argument("--asr-gap", type=float, default=0.01)
a.add_argument("--voices-dir")
a.add_argument("--speech-chunks", type=int, default=4)
a.add_argument("--speech-gap", type=float, default=0.02)
a.add_argument("--asr-fail", action="store_true")
a.add_argument("--asr-cut", type=int)
a.add_argument("--bake-chunks", type=int)
a.add_argument("--odd-chunks", action="store_true")
a.add_argument("--bake-close", action="store_true")
a.add_argument("--asr-fail-status", type=int, default=400)
a.add_argument("--bake-busy", action="store_true")
a.add_argument("--short-bakes-from", type=int, default=0)
a.add_argument("--forget-saved", action="store_true")
a.add_argument("--sleepy", action="store_true")
a.add_argument("--wake-s", type=float, default=0.0)
a.add_argument("--slot-files", action="store_true")
a.add_argument("--props-fail", action="store_true")
CONTEXT = 32768  # its context per call, as /props says it (default_generation_settings.n_ctx)
a.add_argument("--alias", default="")  # as llama-server: the name its answers give the model, else its path
a.add_argument("--speech-cut", action="store_true")
a.add_argument("--speech-loud", action="store_true")
a.add_argument("--stream-cut", action="store_true")
a.add_argument("--mark", default="")
args = a.parse_args()
if args.die_starting_later:
    if os.path.exists(args.die_starting_later):
        args.die_starting = 0.2
    else:
        open(args.die_starting_later, "w").close()
if args.die_starting_once:
    if not os.path.exists(args.die_starting_once):
        open(args.die_starting_once, "w").close()
        args.die_starting = 0.2

born = time.monotonic()
state = {"loaded": True, "ready_at": None, "deaf": False, "garbled": False, "trickle": False}


def ready():
    if args.hang or args.die_starting is not None:
        return False
    if state["ready_at"] is None and time.monotonic() - born >= args.start_s:
        state["ready_at"] = time.monotonic()
    return state["ready_at"] is not None


record_lock = threading.Lock()
saved_here = set()  # the saved voices this run knows (--forget-saved)


def record(**line):
    if args.record:
        line.setdefault("at", time.time())  # when (the checks time a cancel by it)
        with record_lock, open(args.record, "a") as f:
            f.write(json.dumps(line) + "\n")


def answer_text(body):
    """The answer to a chat request: made from its last message, the same every time."""
    try:
        messages = json.loads(body or b"{}").get("messages") or [{}]
        said = str(messages[-1].get("content", ""))
    except (ValueError, AttributeError):
        said = ""
    return f"stand-in answer to: {said}"


def figures(prompt, answer):
    p, c = len(prompt.split()), len(answer.split())
    return ({"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c},
            {"prompt_n": p, "prompt_ms": 1.5, "predicted_n": c, "predicted_ms": 2.5, "predicted_per_second": 400.0,
             "cache_n": 0})


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def caller_gone(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n > 0 else b""
        record(method=self.command, path=self.path, body=data.decode("utf-8", "replace"),
               x_test=self.headers.get("X-Test"))
        return data

    def llm_get(self):
        if self.path.split("?")[0] in ("/v1/models", "/models") and args.hang_models:
            time.sleep(3600)
        if self.path.split("?")[0] in ("/v1/models", "/models") and args.drop_models:
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if self.path.split("?")[0] in ("/v1/models", "/models"):
            self.body()
            return self.send(200, {"object": "list", "data": [{"id": args.alias or MODEL_FILE, "object": "model",  # as llama-server:
                                                               "owned_by": "llamacpp"}]})  # its model file's path
        if self.path.split("?")[0] == "/props":
            self.body()
            if args.props_fail and state.get("sleeping"):
                if state.get("props_told"):
                    return self.send(500, {"error": {"message": "props failed"}})
                state["props_told"] = True
            return self.send(200, {"total_slots": 4, "model_path": MODEL_FILE, "model_alias": args.alias or MODEL_FILE,
                                   "is_sleeping": bool(state.get("sleeping")),
                                   # as llama-server: what its chat template takes, and its own sampling
                                   "chat_template_caps": {"supports_reasoning_effort": True,
                                                          "reasoning_effort_levels": ["low", "medium", "high"]},
                                   "default_generation_settings": {"params": {"temperature": 0.8, "top_p": 0.95,
                                                                              "top_k": 40, "n_predict": -1},
                                                                   "n_ctx": CONTEXT}})
        return None

    def chat(self, data):
        text = answer_text(data)
        try:
            req = json.loads(data or b"{}")
        except ValueError:
            req = {}
        usage, timings = figures(str(req.get("messages", "")), text)
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            words = text.split()
            n = max(1, args.stream_n)
            pieces = [" ".join(words[i * len(words) // n:(i + 1) * len(words) // n]) for i in range(n)]
            try:
                for i, piece in enumerate(pieces):
                    if args.stream_cut and i == 2:
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                    last = i == n - 1
                    d = {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"content": piece + " "},
                                                                         "finish_reason": "stop" if last else None}]}
                    if last:
                        d["usage"], d["timings"] = usage, timings
                    out = f"data: {json.dumps(d)}\n\n".encode()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(out), out))
                    self.wfile.flush()
                    if not last:
                        time.sleep(args.stream_gap)
                done = b"data: [DONE]\n\n"
                self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(done), done))
                self.wfile.flush()
            except OSError:
                record(event="caller gone", path=self.path)
                self.close_connection = True
            return
        if args.cut_body:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"{" + b" " * 99)
            self.wfile.flush()
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        end = time.monotonic() + args.answer_s
        while time.monotonic() < end or (args.answer_when and not os.path.exists(args.answer_when)):
            if self.caller_gone():
                record(event="caller gone", path=self.path)
                self.close_connection = True
                return
            time.sleep(0.02)
        self.send(200, {"object": "chat.completion", "model": "standin-model.gguf",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                     "finish_reason": "stop"}],
                        "usage": usage, "timings": timings,
                        "echo": {"path": self.path, "body": data.decode("utf-8", "replace"),
                                 "headers": sorted(k.lower() for k in self.headers)}})

    def send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_HEAD(self):  # /props' headers only, with the length its body would have
        data = json.dumps({"total_slots": 4, "model_path": MODEL_FILE, "model_alias": args.alias or MODEL_FILE}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()

    def do_GET(self):
        if self.path.split("?")[0] in ("/v1/models", "/models", "/props"):
            return self.llm_get()
        if self.path not in ("/health", "/v1/health"):
            return self.send(404, {"error": "not found"})
        if state["deaf"]:
            time.sleep(3600)  # wedged: the connection is accepted, nothing comes back
        if args.bad_status:
            self.wfile.write(b"NOT-HTTP at all\r\n\r\n")
            self.close_connection = True
            return
        if state["trickle"]:  # a 200 that promises 1000 bytes and sends one every 0.2 s
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n")
            try:
                for _ in range(1000):
                    self.wfile.write(b" "); self.wfile.flush(); time.sleep(0.2)
            except OSError:
                pass
            self.close_connection = True
            return
        if state["garbled"]:  # promises 100 bytes, sends 3, hangs up
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{\"s")
            self.close_connection = True
            return
        if not ready():
            return self.send(503, {"error": {"message": "Loading model", "code": 503}})
        self.send(200, {"status": "ok", "loaded": state["loaded"], "busy": False, "idle_seconds": 1})

    def form(self):
        """A form-data body -> ({field: text}, {field: bytes length}), recorded like any call."""
        from email.parser import BytesParser
        from email.policy import default
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else b""
        msg = BytesParser(policy=default).parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode()
                                                     + b"\r\n\r\n" + data)
        fields, files, names = {}, {}, {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                files[name] = len(part.get_payload(decode=True))
                names[name] = part.get_filename()
            else:
                fields[name] = part.get_content().strip()
        record(method=self.command, path=self.path, fields=fields, files=files, filenames=names)
        return fields, files

    def chunked(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def asr(self, data):
        req = json.loads(data or b"{}")
        if args.asr_fail:
            return self.send(args.asr_fail_status, {"error": {"message": "the audio is too long for the context"}})
        words = [w + " " for w in (args.asr_say or "").split(" ")]
        words[-1] = words[-1].rstrip()
        cap = int(req.get("n_predict") or 10 ** 6)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for i, w in enumerate(words[:cap]):
                if args.asr_cut is not None and i >= args.asr_cut:  # hangs up mid-answer, no stop event
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if self.caller_gone():  # as llama-server checks its connection before each piece
                    raise BrokenPipeError
                self.chunked(f"data: {json.dumps({'content': w, 'stop': False})}\n\n".encode())
                time.sleep(args.asr_gap)
            end = "limit" if len(words) > cap else "eos"
            self.chunked(f"data: {json.dumps({'content': '', 'stop': True, 'stop_type': end})}\n\n".encode())
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except OSError:
            record(event="caller gone", path=self.path)
            self.close_connection = True

    def breeze_speech(self):
        fields, files = self.form()
        vid = fields.get("voice_id")
        known = os.path.exists(os.path.join(args.voices_dir, vid + ".breeze")) if vid else True
        if vid and args.forget_saved:
            known = vid in saved_here
        if not known:
            return self.send(404, {"error": {"message": f"unknown voice {vid}"}})
        if files.get("ref_audio") and args.bake_busy:
            return self.send(409, {"error": {"message": "busy"}})
        baking = bool(files.get("ref_audio"))
        plain = baking and args.bake_close  # a body that ends with the connection
        self.send_response(200)
        self.send_header("Content-Type", "audio/pcm")
        self.send_header("X-Sample-Rate", "24000")
        self.send_header("Connection" if plain else "Transfer-Encoding", "close" if plain else "chunked")
        self.end_headers()
        if plain:
            self.close_connection = True
            self.chunked = lambda data: (self.wfile.write(data), self.wfile.flush())
        piece = (b"\x66\x26" if args.speech_loud else b"\x10\x00") * 4800  # 0.2 s (0x2666: 0.3 of full scale)
        # a sentence that starts softly ("softly" in its text): its first 0.2 s at 0.02 of full scale (-34 dBFS: clear
        # speech, quieter than the rest), as a voice that eases in
        soft = "softly" in (fields.get("text") or "") and args.speech_loud
        n = args.bake_chunks if baking and args.bake_chunks else args.speech_chunks
        if baking and args.short_bakes_from:
            counter = os.path.join(args.voices_dir, ".standin-bakes")
            with record_lock:
                done = int(open(counter).read()) if os.path.exists(counter) else 0
                with open(counter, "w") as f:
                    f.write(str(done + 1))
            n = 1 if done + 1 >= args.short_bakes_from else n
        try:
            for i in range(n):
                if args.speech_cut and not baking and i == 2:
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if self.caller_gone():  # as its server checks the connection before each piece
                    raise BrokenPipeError
                if args.odd_chunks:  # the same sound, cut at odd places
                    self.chunked(piece[:4801] if i % 2 == 0 else piece[4801:] + piece[:4801])
                else:
                    self.chunked(b"\x8f\x02" * 4800 if soft and i == 0 else piece)
                time.sleep(args.speech_gap)
            if not plain:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except OSError:
            record(event="caller gone", path=self.path)
            self.close_connection = True

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/v1/slow-close":
            self.body()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                self.wfile.write(b"x")
                self.wfile.flush()
                for _ in range(50):  # silent: only the connection itself can say the caller left
                    if self.caller_gone():
                        raise BrokenPipeError
                    time.sleep(0.1)
                for _ in range(300):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                record(event="caller gone", path=self.path)
            return
        if p == "/completion" and args.asr_say is not None:
            return self.asr(self.body())
        if p == "/v1/audio/speech" and args.voices_dir:
            return self.breeze_speech()
        if p == "/v1/voices" and args.voices_dir:
            fields, files = self.form()
            with open(os.path.join(args.voices_dir, fields["name"] + ".breeze"), "wb") as f:
                f.write(b"saved")
            saved_here.add(fields["name"])
            return self.send(201, {"id": fields["name"]})
        if p == "/v1/chat/completions":
            return self.chat(self.body())
        if p == "/sleep" and args.sleepy:
            self.body()
            state["sleeping"] = True
            return self.send(200, {"is_sleeping": True})
        if p.startswith("/slots/") and args.slot_files:
            self.body()
            slot = int(p.rsplit("/", 1)[1])
            action = self.path.split("action=", 1)[-1]
            n = 100 if slot == 0 else 0
            return self.send(200, {"id_slot": slot, "n_saved" if action == "save" else "n_restored": n})
        if p == "/tokenize":
            if state.get("sleeping"):  # a real request wakes it
                time.sleep(args.wake_s)
                state["sleeping"] = False
            data = self.body()
            try:
                content = str(json.loads(data or b"{}").get("content", ""))
            except ValueError:
                content = ""
            return self.send(200, {"tokens": [len(w) for w in content.split()]})
        if p == "/completion":
            data = self.body()
            return self.send(200, {"content": "stand-in completion", "tokens_predicted": 3,
                                   "timings": figures(data.decode("utf-8", "replace"), "stand-in completion")[1],
                                   "echo": {"path": self.path, "body": data.decode("utf-8", "replace")}})
        n = int(self.headers.get("Content-Length") or 0)  # the other calls' bodies are read and not used
        if n > 0:
            self.rfile.read(n)
        if self.path == "/v1/unload" and args.die_on_unload:
            os._exit(3)
        if self.path == "/v1/unload" and args.crash_in_unload:
            threading.Timer(0.3, lambda: os._exit(3)).start()
            return self.send(200, {"ok": True})
        if self.path == "/v1/load" and args.crash_in_load:
            threading.Timer(0.3, lambda: os._exit(3)).start()
            return self.send(200, {"ok": True})
        if self.path == "/v1/unload":
            if args.unload_s:
                threading.Timer(args.unload_s, lambda: state.update(loaded=False)).start()
            elif not args.ignore_unload:
                state["loaded"] = False
            return self.send(200, {"ok": True})
        if self.path == "/v1/load":
            if args.load_s:
                threading.Timer(args.load_s, lambda: state.update(loaded=True)).start()
            else:
                state["loaded"] = True
            return self.send(200, {"ok": True})
        if self.path == "/slow":  # a request that takes a while, like a long generation
            time.sleep(0.3)
            if args.crash_in_request:
                os._exit(3)
            time.sleep(2.7)
            return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})


def timers():
    while not ready():
        if args.die_starting is not None and time.monotonic() - born >= args.die_starting:
            os._exit(3)
        time.sleep(0.05)
    t0 = time.monotonic()
    while True:
        up = time.monotonic() - t0
        if args.crash_after is not None and up >= args.crash_after:
            os._exit(3)
        if args.deaf_after is not None and up >= args.deaf_after:
            state["deaf"] = True
        if args.garble_after is not None and up >= args.garble_after:
            state["garbled"] = True
        if args.trickle_after is not None and up >= args.trickle_after:
            state["trickle"] = True
        time.sleep(0.05)


children = []
if args.child:  # they stay in this process's group: a stop must take them down too. Started, their signal handlers
    # set (each says so), before the port is taken: an engine that listens has them, however busy the machine
    polite = ("import signal, sys, time\n"
              "def bye(*_):\n    open(sys.argv[1], 'w').write('term'); sys.exit(0)\n"
              "signal.signal(signal.SIGTERM, bye)\nprint('set', flush=True)\ntime.sleep(3600)")
    stubborn = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('set', flush=True); time.sleep(3600)"
    children = [subprocess.Popen([sys.executable, "-c", polite, args.mark or os.devnull], stdout=subprocess.PIPE, text=True),
                subprocess.Popen([sys.executable, "-c", stubborn], stdout=subprocess.PIPE, text=True)]
    for c in children:
        c.stdout.readline()
srv = ThreadingHTTPServer((args.host, args.port), H)
if args.also_listen_all:
    extra = socket.socket()
    extra.bind(("0.0.0.0", 0))
    extra.listen()
if args.pidfile:
    with open(args.pidfile, "w") as f:
        f.write(" ".join(str(p) for p in [os.getpid()] + [c.pid for c in children]))
threading.Thread(target=timers, daemon=True).start()
srv.serve_forever()
