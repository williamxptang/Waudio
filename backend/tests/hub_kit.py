"""Shared setup for the hub's checks (test_hub_*.py): a running hub on a free port with every backend it can use, all
stand-ins with the real shapes:

    The model server       a real model server (backend/waudio/modelserver) with stand-in engines (an LLM, dictation, read-aloud,
                OCR), reached through a recording relay: every byte the hub sends to the model server is kept (`wire`)
    mac         a stand-in for the app's adapter (dictation, read-aloud, OCR on "this Mac")

Every hub and server made here is stopped by stop_all().
"""
import base64, http.client, io, json, os, socket, sys, tempfile, threading, time, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from modelserver_kit import HERE, SCRATCH, certificate, free_port, http_engine, made, wait_for, MARKER
from speech_kit import voices_folder
from waudio import NAME
from waudio.modelserver import config
from waudio.modelserver.ledger import Ledger
from waudio.modelserver.supervisor import Supervisor
from waudio.hub.server import Hub

stops = []
# The stand-in model server's machine name, never this machine's own: a rented Mac's is longer than the 40 characters the
# pages show (they then say "Model server"), so a check of the name would depend on where it runs.
SERVER_HOST, SERVER_SHOWN = "standin-box.local", "standin-box"
socket.gethostname = lambda: SERVER_HOST


# --- the model server: a real model server with stand-in engines, behind a recording relay ---

class Relay:
    """A TCP relay to a port that keeps every byte sent through it (both ways), and counts the connections made through
    it (accepted); cut() ends every connection open now, as a server or a network does to an idle one."""

    def __init__(self, target, slow=0.0):
        self.target, self.slow = target, slow  # slow: seconds before a new connection passes anything (a cold relay)
        self.sent = bytearray()
        self.accepted = 0
        self.open = []
        self.lock = threading.Lock()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                near, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._join, args=(near,), daemon=True).start()

    def _join(self, near):
        time.sleep(self.slow)
        far = socket.create_connection(("127.0.0.1", self.target))
        with self.lock:
            self.accepted += 1
            self.open += [near, far]
        for a, b in ((near, far), (far, near)):
            threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    def _pipe(self, a, b):
        while True:
            try:
                data = a.recv(65536)
            except OSError:
                data = b""
            if not data:
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                return
            with self.lock:
                self.sent += data
            try:
                b.sendall(data)
            except OSError:
                return

    def cut(self):
        with self.lock:
            cut, self.open = self.open, []
        for s in cut:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self.listener.close()


STANDIN_LLM, STANDIN_VOICE = "Stand-in LLM 1B", "Stand-in Voice"  # the stand-in model server's models, by their names


def server(tts_flags=(), llm_flags=(), asr_flags=(), llm_modes=None, https=False, named=True, own_cert=False, tts_gpu=False):
    """A stand-in model server. llm_modes ({mode: extra flags}): its LLM on the GPU, with those modes (the first it starts
    in). named: its engines named as the owner names them (else no name: the pages show each by its engine). https: its
    front door with its own certificate (modelserver_kit.certificate(): needs openssl), every call
    through it in its call log ("calls"); its SHA-256 as "sha"."""
    voices = voices_folder()
    record = SCRATCH / f"hub-server-{time.time_ns()}.jsonl"
    record.write_text("")
    engines = {
        "llm": http_engine("--record", str(record), "--stream-n", "5", "--stream-gap", "0.1", *llm_flags, role="llm",
                           **({"model": STANDIN_LLM} if named else {})),  # named as an owner names it in the server's settings
        "dictation": http_engine("--record", str(record), "--asr-say", "language English<asr_text>hello from box two",
                                 "--asr-gap", "0.15", *asr_flags, role="asr", env=MARKER),  # a word every 0.15 s: partials
        "read-aloud": http_engine("--record", str(record), "--voices-dir", str(voices), *tts_flags, role="tts", **({"model": STANDIN_VOICE} if named else {}),
                                  autostart=False),
        "ocr": {"kind": "worker", "worker": {"kind": "ocr"}, "device": "cpu", "ram_mib": 10, "start_timeout_s": 20,
                "cmd": [sys.executable, str(HERE / "standin_worker.py")], "role": "ocr", "autostart": True},
    }
    if tts_gpu:
        engines["read-aloud"] = http_engine("--record", str(record), "--voices-dir", str(voices), *tts_flags, role="tts",
                                            device="gpu", gpu_mib=1000, start_timeout_s=10, ready_s=0.5,
                                            **({"model": STANDIN_VOICE} if named else {}))
    if llm_modes:
        engines["llm"] = http_engine("--record", str(record), "--stream-n", "5", "--stream-gap", "0.1", *llm_flags,
                                     role="llm", device="gpu", gpu_mib=3000, start_timeout_s=10, ready_s=0.5, model=STANDIN_LLM)
        engines["llm"]["modes"] = {m: {"cmd": engines["llm"]["cmd"] + list(f), "about": f"The {m} way."}
                                   for m, f in llm_modes.items()}
    port = free_port()
    tls, sha = {}, None
    calls = SCRATCH / f"hub-server-calls-{time.time_ns()}.jsonl"
    if https:
        crt, key, sha = certificate(fresh=own_cert)  # own_cert: a certificate no other stand-in shows
        tls = {"tls_cert": crt, "tls_key": key, "call_log": str(calls)}
    cfg = config.parse({"server": {"status_file": str(SCRATCH / f"hp-{time.time_ns()}" / "status.json"),
                                   "check_every_s": 0.2, "listen": f"127.0.0.1:{port}", "voices_dir": str(voices), **tls},
                        "engines": engines})
    sup = Supervisor(cfg, ledger=Ledger(cfg, gpu_free=lambda card=0: 8000, ram_free=lambda: 30000))
    made.append(sup)
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,), daemon=True)
    t.start()
    stops.append(lambda: (stop.set(), t.join(15)))
    assert wait_for(lambda: sup.front is not None and all(sup.engines[n].state == "ready" for n in ("llm", "dictation", "ocr") + (("read-aloud",) if tts_gpu else ())),
                    within=25), {n: e.state for n, e in sup.engines.items()}
    relay = Relay(port)
    stops.append(relay.close)
    return {"sup": sup, "port": port, "relay": relay, "record": record, "sha": sha, "calls": calls}


def server_dictation_cut():
    """The model server whose dictation ends without its last event and before any word (the engine dying at once)."""
    return server(asr_flags=("--asr-cut", "0"))


# --- backends that misbehave: one that never answers, one that answers garbage ---

class Odd:
    """An HTTP server on a free port: "silent" accepts and never answers; "garbage" answers 200 with a JSON list;
    "bad-event" answers 200 as an event stream whose first event isn't JSON; "number-delta" one whose first partial
    isn't text; "busy" answers 503 with Retry-After (retry_after, "7"); "headers-only" a 200 whose body never comes
    (the connection just ends). posts: how many POSTs it took."""

    def __init__(self, how, retry_after="7"):
        self.how, self.retry_after, self.posts = how, retry_after, 0
        odd = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.do_POST()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                odd.posts += self.command == "POST"
                if odd.how == "silent":
                    time.sleep(30)
                    return
                if odd.how == "busy":
                    data = b'{"error": {"message": "busy"}}'
                    self.send_response(503)
                    self.send_header("Retry-After", odd.retry_after)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if odd.how == "headers-only":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                data = {"garbage": b'[1, 2, 3]', "bad-event": b"data: {not json\n\n",
                        "number-delta": b'data: {"type": "transcript.text.delta", "delta": 5}\n\n'}[odd.how]
                self.send_response(200)
                self.send_header("Content-Type", "application/json" if odd.how == "garbage" else "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_error(self, *a):
                pass

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self.httpd = Quiet(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        stops.append(lambda: (self.httpd.shutdown(), self.httpd.server_close()))


# --- this Mac: a stand-in for the app's adapter ---

class MacStandin:
    def __init__(self, fail=None):
        """fail: {"asr" | "tts" | "ocr": an exception to raise there} (this Mac's model failing)."""
        self.calls = []
        self.fail = fail or {}

    def transcribe(self, audio, language, context, prefix, strict, on_partial):
        self.calls.append(("transcribe", round(len(audio) / 16000, 2), language))
        if "asr" in self.fail:
            raise self.fail["asr"]
        words = ["hello", "from", "this", "mac"]
        for i in range(1, len(words) + 1):
            if on_partial:
                on_partial(" ".join(words[:i]))
        return {"text": "hello from this mac", "language": language or "English", "raw": "", "capped": False,
                "looped": False}

    def speak(self, text, voice, persona, mood, on_chunk, gone, on_rate, sampling=None):
        self.calls.append(("speak", text, voice, persona))
        self.sampling = sampling  # a program's own for this reading, as the hub passed it on
        if "tts" in self.fail:
            raise self.fail["tts"]
        on_rate(24000)
        for _ in range(4):
            if gone.is_set():
                return
            on_chunk(np.full(4800, 0.1, np.float32))
            time.sleep(0.05)

    def ocr(self, image):
        self.calls.append(("ocr", image.shape))
        if "ocr" in self.fail:
            raise self.fail["ocr"]
        return {"blocks": [{"label": "text", "kind": "text", "text": "read on this mac"}]}

    def voices(self):
        return ["rose", "tom"]

    def state(self):
        return {"asr": "loaded", "tts": "loaded", "ocr": "not loaded"}


# --- the hub ---

def hub(table=None, server_port=None, mac=None, played=None, keys=None, server_https=False, llm=False):
    """keys: the stand-in keychain, name -> key (default: none). Nothing else is set up unless table says so; the LLM is
    Wbridge's alone: llm=True starts a stand-in Wbridge (wbridge_kit.py: it answers "from wbridge") with its key in the
    keychain, kept as the hub's `wbridge` (else the address is table's wbridge_url)."""
    keys = {} if keys is None else keys
    standin = None
    if llm:
        from wbridge_kit import KEY, Standin  # (wbridge_kit imports this file)
        standin = Standin()
        standin.start()
        table = {"wbridge_url": standin.route, **(table or {})}
        keys = {"wbridge": KEY, **keys}
    folder = Path(tempfile.mkdtemp(prefix="hub-", dir=SCRATCH))
    t = {"port": free_port(), "tokens": "required", "cooldown_s": 2.0,
         **({"server_url": f"{'https' if server_https else 'http'}://127.0.0.1:{server_port}"} if server_port else {}),
         **(table or {})}
    h = Hub(t, folder, log_path=folder / "calls.jsonl", adapter=mac, secret=keys.get,
            play=(lambda text, voice, persona: played.append((text, voice, persona))) if played is not None else None)
    h.start()
    h.wbridge = standin
    stops.append(h.close)
    return h


def ask(h, method, path, body=None, token=None, headers=None, raw=False, timeout=30):
    """-> {status, headers, body, s}. body: a dict (JSON) or bytes."""
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=timeout)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    hs = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
    t = time.monotonic()
    c.request(method, path, body=data, headers=hs)
    r = c.getresponse()
    out = {"status": r.status, "headers": {k.lower(): v for k, v in r.getheaders()}, "body": r.read(),
           "s": time.monotonic() - t}
    c.close()
    return out


def log_lines(h):
    p = h.usage.log_path
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def wav_clip(seconds, rate=16000):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.sin(np.arange(int(seconds * rate)) / 8) * 3000).astype("<i2").tobytes())
    return out.getvalue()


def png(w=8, h=4):
    """A small picture (a white PNG, 8 x 4 unless asked; the stand-in OCR worker can't read a 1 x 1 one)."""
    import zlib
    raw = b"".join(b"\x00" + b"\xff" * (3 * w) for _ in range(h))
    def chunk(kind, data):
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00")
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def stop_all():
    for s in reversed(stops):
        try:
            s()
        except Exception:
            pass
    stops.clear()
