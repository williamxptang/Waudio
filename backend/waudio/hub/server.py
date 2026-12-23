"""The hub's HTTP API on this Mac (127.0.0.1 only), and the Hub that holds its parts.

    GET  /v1/models                      Wbridge's list of its profiles (OpenAI's list) and, under the app's name, the catalog
                                         of all four services: each backend, its models and voices, its health
    POST /v1/chat/completions, /v1/completions   the LLM: to Wbridge as it came; "model" names a Wbridge profile
                                         ("default" if none)
    POST /v1/audio/transcriptions        dictation (OpenAI's form upload, or JSON with base64 "audio"; "stream": true
                                         for partial text as server-sent events)
    POST /v1/audio/speech                read-aloud: 16-bit 24 kHz mono, streamed ("response_format": "wav" for WAV)
    GET  /v1/audio/voices                the voices of read-aloud's first backend
    POST /v1/<app>/ocr                   read a page: {"image": base64 PNG/JPEG} -> {text, blocks}
    POST /v1/<app>/speak                 read aloud on this Mac's speakers: {input, voice?, persona?}
    GET  /v1/<app>/status                the backends' health, what needs the owner's attention, the caller's usage
    POST /v1/<app>/grants                ask the owner for a session grant: {caller, plugin, code}, no token -> {ask}
    GET  /v1/<app>/grants/<ask>          its answer: pending, denied, or allowed with its wg_ token (given once)
    POST /v1/<app>/plugins/<id>/actions/<action>   run a plugin's action: {params} -> its answer (an action) or
                                         {job} (a job); needs a grant to that plugin, or a caller with plugin:<id>;
                                         an action that changes something waits for the owner's Allow
    GET  /v1/<app>/plugins/jobs/<job>    a job's progress and, once done, its answer
    GET  /v1/vector_stores, POST /v1/search, /v1/vector_stores/<collection>/search, /mcp   the model server's search
                                         (its collections), passed on as they are with the hub's own search key, which
                                         no caller ever sees; only for a caller granted "search" by name

Every call needs its caller's token (Authorization: Bearer wh_… or a session grant's wg_…) unless [hub] tokens = "local"
(an ask for a grant needs none; plugins never run without a grant or plugin:<id>); the Host must be this
address and a web page's call (an Origin header) is refused, so a page open in a browser can't use the hub. Each
call is one line in the hub's call log and counts toward its caller's day. Each answer a backend gave names it
(X-<app>-Backend) and the backends tried (X-<app>-Tried). For programs calling the LLM: docs/hub.md.
"""
import base64, http.client, json, logging, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import NAME, VERSION
from . import speechcall as speech  # a speech call's request and the WAV helpers (the hub's own copy)
from .callwatch import Watch  # a caller's connection watched while its call is away
from . import backends as B
from .callers import APP, CALL_CLASS, LOCAL, Caller, Callers
from .errors import HubError
from .grants import ASK_S, Grants, PREFIX as GRANT_PREFIX
from .router import Attention, Router
import re
from .settings import SEARCH_KEY, WBRIDGE, parse as parse_settings
from .usage import Usage

log = logging.getLogger("waudio")
OWN = f"/v1/{NAME.lower()}"
ASKING = Caller("asking", kind="app", services=[], profiles=[])  # a call about a session grant: no token, no services
# a plugin's refusal or failure (plugins/process.py PluginError) as the hub's kind of answer
PLUGIN_KINDS = {"denied": "denied", "user": "user", "auth": "denied", "not_ready": "busy", "timeout": "down",
                "cancelled": "down", "fatal": "fatal"}
MAX_BODY = 64 * 1024 * 1024
ASK_BODY = 4096  # an ask for a session grant (no token): a few names
PLUGIN_BODY = 1024 * 1024  # a plugin action's params
SEARCH_PATHS = ("/v1/search", "/v1/vector_stores", "/mcp")  # and /v1/vector_stores/<collection>/search
SEARCH_ANSWER = 16 * 1024 * 1024  # the most of a search answer passed on
COLLECTION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # a collection's name in a path: no other path is made
QUERY = re.compile(r"[A-Za-z0-9_.~%=&+-]{0,512}")  # the collection list's query (limit, after, …): plain characters only
MCP_HEADERS = ("Mcp-Session-Id", "MCP-Protocol-Version")  # passed both ways on /mcp
MAX_SPEAK = 200_000  # characters read on this Mac in one call (the app's own read-aloud cap)
IDLE_S = 300
BACKEND_HEADER = f"X-{NAME}-Backend"  # on every answer a backend gave: which one answered
TRIED_HEADER = f"X-{NAME}-Tried"  # and the backends tried for it, in order (comma-separated)


def owner_of_jobs(caller):
    """Whose a job is: its caller's own token (a grant's, or a long-lived caller's), never a name another could take."""
    return f"{caller.name}:{caller.token_sha256[:16]}"


def build_backends(s, adapter=None, secret=None):
    """The backends the settings can use."""
    out = {}
    if adapter is not None:
        out["mac"] = B.Mac(adapter)
    if s.server_url:
        out["server"] = B.ModelServer(s.server_url, s.timeout_s, s.wait_s, pin=s.server_cert_sha256,
                                      also=[s.server_away] if s.server_away else ())
    out[WBRIDGE] = B.Wbridge(s.wbridge_url, s.timeout_s, secret=secret)  # every LLM call goes there (its key: the keychain's "wbridge")
    return out


class Hub:
    def __init__(self, table, folder, log_path=None, adapter=None, secret=None, play=None):
        """table: config.toml's [hub]. folder: the hub's own (callers.json, usage.json). play(text, voice, persona):
        reads aloud on this Mac's speakers (the app's reader)."""
        self.settings = parse_settings(table)
        self.callers = Callers(Path(folder) / "callers.json")
        self.usage = Usage(folder, log_path)
        self.adapter = adapter  # this Mac's own models (the app's, or a test's stand-in)
        self.attention = Attention()
        self.lock = threading.Lock()
        self.running = {}  # caller -> its calls in flight (a day's cap counts them)
        self.router = Router(self.settings, build_backends(self.settings, adapter, secret), self.attention)
        self.play = play
        self.quiet = None  # () -> True in the owner's quiet hours: plugins may not play sound then (set by the plugins)
        self.grants = Grants()  # session grants; their owner's dialog is set by the plugins (grants.prompt.fn)
        self.plugins = None  # the plugin host, when there are plugins (set by the plugins): their actions from outside
        self.httpd = None
        self.secret = secret or (lambda n: getattr(B.osd, "secret", lambda n: None)(n))
        self._search_key = (None, None)  # (when it was read, the key): read from the keychain at most once a minute

    def _search_saved(self):
        """(the certificate it was saved for, the key) as the keychain holds them ("<sha256> <key>"), or None."""
        at, raw = self._search_key
        if at is None or time.monotonic() - at > 60:
            raw = self.secret(SEARCH_KEY)
            self._search_key = (time.monotonic(), raw)
        if not isinstance(raw, str) or " " not in raw:
            return None
        pin, _, key = raw.partition(" ")
        return (pin, key) if key else None

    def search_key(self):
        """The model server's search key (the hub's own, from this Mac's keychain), or None: only for the server it was
        saved for (its certificate then), so a server trusted since never gets it."""
        saved = self._search_saved()
        return saved[1] if saved and saved[0] == self.settings.server_cert_sha256 else None

    def search_key_state(self):
        """"saved", "elsewhere" (saved for a server trusted before this one: not sent), or None."""
        saved = self._search_saved()
        return None if saved is None else "saved" if saved[0] == self.settings.server_cert_sha256 else "elsewhere"

    def forget_search_key(self):
        """Read it again on the next search (saved, removed)."""
        self._search_key = (None, None)

    def start(self):
        if not self.settings.on:
            return
        hub = self

        class Handler(_Handler):
            pass

        Handler.hub = hub
        self.httpd = _Server(("127.0.0.1", self.settings.port), Handler)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True,
                         name="hub").start()
        self.router.watch()

    @property
    def port(self):
        return self.httpd.server_address[1] if self.httpd else None

    def close(self):
        self.router.close()
        mac = self.router.backends.get("mac")
        if mac is not None and hasattr(mac.adapter, "close"):
            mac.adapter.close()  # its OCR reader's worker
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()

    @staticmethod
    def server_model(backend, service):
        """The model the model server runs now for a service, as its ⚙︎ card names it: its name, else its engine's."""
        m = (getattr(backend, "models", None) or {}).get(service) or {}
        return m.get("model") or m.get("engine") or ""

    def with_tts_options(self, backend, ask, model=None):
        """A read-aloud call with the owner's options for the model server's voice model (its ⚙︎), where the call
        doesn't set them (model: the route's, until the hub has heard which the server runs; a route that names none,
        as the voice page saves it: the one server voice model the owner set options for). This Mac's reader adds its
        own (app.py: the local model's options)."""
        if backend.name != "server":
            model = None
        else:  # (before the hub has heard from it, and the route names none: the one voice model with options, if one)
            kept = [k.split(":", 1)[1] for k in (self.settings.model_options.get("tts") or {}) if k.startswith("server:")]
            model = self.server_model(backend, "tts") or model or (kept[0] if len(kept) == 1 else None)
        opts = self.settings.options("tts", "server", model) if model else {}
        sampling = {**opts, **(ask.get("sampling") or {})}  # a program's own sampling wins over the owner's
        out = {k: v for k, v in ask.items() if v not in (None, "") and k != "sampling"}
        return {**out, **sampling, "sampling": sampling}

    def forward_llm(self, path, raw, sink, gone, line):
        """A call's own bytes to Wbridge (no route, no fallback, no cool-down: Wbridge does its own), its answer into sink. -> {tokens_in, tokens_out}; line gets the backend. Wbridge not answering
        is a 503, "Wbridge isn't running"."""
        b = self.router.backends[WBRIDGE]
        line.update(backend=WBRIDGE, tried=[WBRIDGE])
        out = b.forward(path, raw, sink, gone, line)
        if line.get("status") == 401:  # Wbridge refused the hub's key: on the owner's list, as the probe would put it
            self.attention.set(f"{WBRIDGE}-refused", "Wbridge refused the hub's key", self.router.fix(WBRIDGE))
        elif line.get("status") == 200:
            self.attention.clear(f"{WBRIDGE}-refused")
        return out

    def ask_llm(self, profile, prompt, max_tokens=200):
        """The owner's test question (LLM → Overview's "Ask"): one short answer through Wbridge's profile, logged as the app's own
        call. -> {text, backend, tried, ms}; ValueError in plain words when no backend answered."""
        class Collect:
            started = False

            def __init__(s):
                s.data = bytearray()

            def start(s, status, ctype):
                s.started = True

            def write(s, data):
                s.data += data

            def end(s):
                pass

        sink = Collect()
        ask = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens}
        line = {"caller": APP.name, "service": "llm", "profile": profile, "backend": None, "tried": [], "status": None}
        t0 = time.monotonic()
        held = CALL_CLASS.set(APP.call_class())  # the owner's own question: someone is waiting
        try:
            out = self.forward_llm("/v1/chat/completions", json.dumps({**ask, "model": profile}).encode(), sink,
                                   threading.Event(), line)  # a Wbridge profile by that name
            if line["status"] != 200:
                raise ValueError(f"Wbridge answered {line['status']}: " + bytes(sink.data)[:300].decode("utf-8", "replace"))
            line.update(status=200, **out)
        except HubError as e:
            line["status"] = e.status
            raise ValueError(str(e)) from None
        finally:
            CALL_CLASS.reset(held)
            line["ms"] = round((time.monotonic() - t0) * 1000)
            self.usage.record(line)
        try:
            text = json.loads(bytes(sink.data))["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            text = bytes(sink.data).decode("utf-8", "replace")[:2000]
        return {"text": text, "backend": line["backend"], "tried": line["tried"], "ms": line["ms"]}

    def read_page(self, image, gone=None):
        """A picture's text, read for the app's own (the browser's "Read this picture aloud", "Read what's on screen", a
        PDF page that is only a picture): image is PNG or JPEG bytes. Logged as the app's own call, Live (someone is
        waiting), through the OCR route with its fallback; the hub switched off: this Mac's own page reader only (no call
        leaves it). -> {text, blocks, backend}; HubError when nothing read it."""
        line = {"caller": APP.name, "service": "ocr", "profile": None, "backend": None, "tried": [], "status": None,
                "pages": 1}
        t0 = time.monotonic()
        held = CALL_CLASS.set(APP.call_class())
        try:
            if self.settings.on:
                out = self.router.call("ocr", lambda b, _: b.ocr({"image": image}, gone), trip=line, gone=gone)
            else:
                mac = self.router.backends.get("mac")
                if mac is None:
                    raise HubError("missing", "the hub is off, and this Mac has no page reader")
                line["backend"] = "mac"
                out = mac.ocr({"image": image}, gone)
            line["status"] = 200
            return {"text": out.get("text", ""), "blocks": out.get("blocks", []), "backend": line["backend"]}
        except HubError as e:
            line["status"] = e.status
            raise
        except Exception:
            line["status"] = 500
            raise
        finally:
            CALL_CLASS.reset(held)
            line["ms"] = round((time.monotonic() - t0) * 1000)
            try:
                self.usage.record(line)
            except Exception as e:  # the record is never a reason a page isn't read
                log.error(f"hub: the usage record failed ({type(e).__name__}: {e})")

    @staticmethod
    def _seen(h):
        """A backend's health as callers see it: its state, never its detail (that may name an address)."""
        return {k: v for k, v in h.items() if k != "detail"}

    def catalog(self):
        health = self.router.status()
        services = {}
        for service in ("asr", "tts", "ocr"):
            try:
                plan = self.router.plan(service)
            except HubError:
                plan = []
            services[service] = [{**self.router.backends[b].describe(), **self._seen(health.get(b, {}))}
                                 for b, _ in plan]
        w = self.router.backends[WBRIDGE]  # the LLM: Wbridge, under the one "default" profile (its own profiles: /v1/models)
        services["llm"] = {"default": [{**w.describe(), "backend": WBRIDGE, "model": None, **self._seen(health.get(WBRIDGE, {}))}]}
        return services


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # callers waiting to be taken while the hub is busy (Python's 5 has the rest reset)

    def handle_error(self, request, client_address):
        """A caller that hangs up is routine (never a traceback); anything else is logged as the error it is."""
        import sys
        err = sys.exc_info()[1]
        if not isinstance(err, OSError):
            log.error(f"hub: a call from {client_address[0]} failed: {type(err).__name__}: {err}")


class _Sink:
    """An answer streamed to the caller: chunked to an HTTP/1.1 caller, a body that ends with the connection to 1.0."""

    def __init__(self, handler, gone=None, line=None):
        self.h = handler
        self.gone = gone  # set when a write finds the caller gone (before the watcher may have noticed)
        self.line = line  # the call's log line: its "tried" names the backend answering (the answer's headers)
        self.started = False
        self.bytes = 0
        self.ctype = ""
        handler._sink = self

    def _caller_gone(self):
        if self.gone is not None:
            self.gone.set()

    def start(self, status, ctype):
        if self.started:
            return
        self.started = True
        try:
            self._start(status, ctype)
        except (OSError, http.client.HTTPException):
            self._caller_gone()
            raise

    def _start(self, status, ctype):
        self.ctype = ctype
        self.chunked = self.h.request_version == "HTTP/1.1"
        self.h.send_response(status)
        self.h.send_header("Content-Type", ctype)
        _which(self.h, self.line)
        if self.chunked:
            self.h.send_header("Transfer-Encoding", "chunked")
        else:
            self.h.close_connection = True
        self.h.end_headers()

    def write(self, data):
        if not data:
            return
        self.bytes += len(data)
        try:
            self.h.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if self.chunked else data)
            self.h.wfile.flush()
        except (OSError, http.client.HTTPException):
            self._caller_gone()
            raise

    def end(self):
        if self.started and self.chunked:
            try:
                self.h.wfile.write(b"0\r\n\r\n")
                self.h.wfile.flush()
            except (OSError, http.client.HTTPException):
                self._caller_gone()
                raise


def _which(handler, line):
    """An answer's headers naming the backend that gave it and those tried (none for the hub's own answers)."""
    tried = (line or {}).get("tried") or []
    if tried:
        handler.send_header(BACKEND_HEADER, (line.get("backend") or tried[-1]))
        handler.send_header(TRIED_HEADER, ",".join(tried))


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"{NAME}-hub/{VERSION}"
    timeout = IDLE_S
    hub = None

    _sink = None  # this call's streamed answer, once one has started

    def log_message(self, *a):
        pass

    def do_GET(self):
        self._sink = None
        self.serve()

    do_POST = do_GET

    # --- one call ---

    def serve(self):
        t0 = time.monotonic()
        path = self.path.split("?", 1)[0]
        line = {"caller": None, "service": None, "profile": None, "backend": None, "tried": [], "status": None}
        gone = threading.Event()
        watch = None
        body_read = False
        held = None
        try:
            caller = self._caller(asking=path == f"{OWN}/grants" or path.startswith(f"{OWN}/grants/"))
            line["caller"] = caller.name
            held = CALL_CLASS.set(caller.call_class())  # its class goes with its calls to the model server
            body = self._body(ASK_BODY if caller is ASKING else PLUGIN_BODY if path.startswith(f"{OWN}/plugins/")
                              else MAX_BODY)
            body_read = True
            watch = Watch(self.connection)  # a caller who hangs up while the backend is still silent: heard at once
            gone = watch.gone
            self._route(path, body, caller, line, gone)
        except HubError as e:
            if not body_read:
                self.close_connection = True  # its body was never read: the connection can't carry another call
            if gone.is_set():  # the caller left: nobody to answer, and no error of anyone's
                line["status"] = 499
                self.close_connection = True
            else:
                line["status"] = self._error(e)
        except (OSError, http.client.HTTPException):  # the caller hung up mid-answer
            gone.set()
            line["status"] = line["status"] if line["status"] not in (None, 200) else 499
            self.close_connection = True
        except Exception as e:  # a surprise is a plain 500, never a dropped call
            log.error(f"hub: {path}: {type(e).__name__}: {e}")
            line["status"] = self._error(HubError("fatal", f"the hub failed on this call ({type(e).__name__})"), 500)
        finally:
            if held is not None:
                CALL_CLASS.reset(held)
            if watch is not None:
                watch.finish()
            if line["caller"] is not None and line["service"] is not None:
                line["ms"] = round((time.monotonic() - t0) * 1000)
                held = line.pop("_held", False)
                with self.hub.lock:  # counted and its place given back in one step (a cap check sees one or the other)
                    try:
                        self.hub.usage.record(line)
                    finally:
                        if held:
                            self.hub.running[line["caller"]] -= 1

    def _caller(self, asking=False):
        """asking: a call about a session grant (ask, poll), which needs no token: its caller is ASKING."""
        host = self.headers.get("Host") or ""
        port = self.hub.port
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise HubError("denied", "the hub answers only at its own address (127.0.0.1)")
        if self.headers.get("Origin"):
            raise HubError("denied", "the hub doesn't answer web pages")
        if asking:
            return ASKING
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if token.startswith(GRANT_PREFIX):
            granted = self.hub.grants.who(token)
            if granted is None:
                raise HubError("auth", "that session grant has ended or was revoked: ask the owner for a new one")
            return granted
        caller = self.hub.callers.who(token)
        if caller is not None:
            return caller
        if token:
            raise HubError("auth", "that token isn't one of this hub's callers")
        if self.hub.settings.tokens == "local":
            return LOCAL
        raise HubError("auth", "send your caller's token: Authorization: Bearer wh_… (Settings → Hub → Who can use it)")

    def _body(self, limit=MAX_BODY):
        if self.command != "POST":
            return b""
        n = self.headers.get("Content-Length")
        if n is None or not (n.isascii() and n.isdigit()):
            raise HubError("user", "a POST needs its Content-Length")
        if int(n) > limit:
            raise HubError("user", f"the body is over {limit // 2 ** 20} MB" if limit >= 2 ** 20
                           else f"the body is over {limit} bytes")
        return self.rfile.read(int(n))

    def _route(self, path, body, caller, line, gone):
        hub = self.hub
        if caller is ASKING:
            return self._grant_call(path, body, line)
        if path.startswith(f"{OWN}/plugins/"):
            return self._plugin_call(path, body, caller, line)
        if caller.kind == "grant":  # a session grant reaches its plugin's actions only, not the hub's lists
            raise HubError("denied", "a session grant reaches only its plugin's actions")
        if path in ("/v1/models", "/models") and self.command == "GET":
            line["service"] = "catalog"
            return self._wbridge_models(caller, line, gone)  # Wbridge's own list of its profiles
        if path == f"{OWN}/status" and self.command == "GET":
            line["service"] = "status"
            return self._json(200, {"version": VERSION, "backends": {n: hub._seen(h) for n, h in hub.router.status().items()},
                                    "attention": [{"key": i["key"], "since": i["since"]} for i in hub.attention.list()],
                                    "usage": {d: v.get(caller.name, {}) for d, v in hub.usage.summary().items()}}, line)
        if path in SEARCH_PATHS or path.startswith("/v1/vector_stores/"):
            return self._search(path, body, caller, line, gone)
        if (self.command != "POST") != (path == "/v1/audio/voices"):  # the voice list is a GET; every call a POST
            raise HubError("missing", f"{self.command} {path}: not a call this hub answers")
        service = {"/v1/chat/completions": "llm", "/v1/completions": "llm", "/v1/audio/transcriptions": "asr",
                   "/v1/audio/speech": "tts", "/v1/audio/voices": "tts", f"{OWN}/ocr": "ocr",
                   f"{OWN}/speak": "speak"}.get(path)
        if service is None:
            raise HubError("missing", f"{path}: not a call this hub answers")
        line["service"] = service
        if service == "llm":
            return self._llm(path, body, caller, line, gone)
        denied = caller.may(service)
        if denied:
            raise denied
        self._quota(caller, line)
        if path == "/v1/audio/voices":
            return self._voices(line)
        if service == "ocr":
            return self._ocr(body, line, gone)
        if service == "speak":
            if caller.kind == "plugin" and self.hub.quiet is not None and self.hub.quiet():
                raise HubError("denied", "it is the owner's quiet hours: no plugin plays sound now")
            return self._play(body, line)
        try:
            ask = speech.parse_request("/v1/audio/transcriptions" if service == "asr" else "/v1/audio/speech", body,
                                       self.headers.get("Content-Type") or "")
        except (ValueError, TypeError) as e:
            raise HubError("user", str(e)) from None
        except Exception as e:  # a request that can't even be read
            raise HubError("user", f"the request can't be read ({type(e).__name__})") from None
        if service == "asr":
            return self._transcribe(ask, line, gone)
        return self._speak(ask, line, gone)

    # --- session grants and plugins from outside ---

    def _ask_body(self, body):
        try:
            ask = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            raise HubError("user", "the body isn't JSON") from None
        if not isinstance(ask, dict):
            raise HubError("user", "the body must be a JSON object")
        return ask

    def _grant_call(self, path, body, line):
        """An ask for a session grant, or its answer (grants.py); no token, the hub's address and no web page only."""
        line["service"] = "grant"
        if path == f"{OWN}/grants" and self.command == "POST":
            ask = self._ask_body(body)
            aid = self.hub.grants.ask(ask.get("caller"), ask.get("plugin"), ask.get("code"))
            return self._json(200, {"ask": aid, "poll": f"{OWN}/grants/{aid}", "wait_s": ASK_S}, line)
        rest = path[len(f"{OWN}/grants/"):]
        if self.command == "GET" and rest and "/" not in rest:
            line["service"] = None  # a poll isn't logged (one every few seconds): its ask was
            return self._json(200, self.hub.grants.poll(rest), line)
        raise HubError("missing", f"{self.command} {path}: not a call this hub answers")

    def _plugin_call(self, path, body, caller, line):
        """A plugin's action from outside, or a job's progress: only with a grant to that plugin or plugin:<id>."""
        from ..plugins.process import PluginError
        host = self.hub.plugins
        parts = path[len(f"{OWN}/plugins/"):].split("/")
        line["service"] = "plugin"
        if self.command == "GET" and len(parts) == 2 and parts[0] == "jobs":
            line["service"] = "plugin-job"  # a look at a job's progress: never toward the day's cap
            job = host.job(parts[1]) if host is not None else None
            if job is None or job.get("by") != owner_of_jobs(caller):  # a job is its own caller's: no other's
                raise HubError("missing", "no such job")
            return self._json(200, {k: v for k, v in job.items() if k != "by"}, line)  # (whose it is stays here)
        if self.command != "POST" or len(parts) != 3 or parts[1] != "actions":
            raise HubError("missing", f"{self.command} {path}: not a call this hub answers")
        pid, aid = parts[0], parts[2]
        denied = caller.may(f"plugin:{pid}")
        if denied:
            raise denied
        if host is None or pid not in host.plugins:
            raise HubError("missing", f"no plugin {pid}")
        ask = self._ask_body(body)
        params = ask.get("params", {})
        if not isinstance(params, dict):
            raise HubError("user", "params must be a JSON object")
        self._quota(caller, line)
        try:
            still = ((lambda: self.hub.grants.alive(caller)) if caller.kind == "grant"
                     else (lambda: self.hub.callers.still(caller, f"plugin:{pid}")))  # removed meanwhile: nothing runs
            may_ask = (lambda: None) if caller.kind == "grant" else (lambda: self.hub.grants.may_ask(caller))
            out = host.run_for(pid, aid, params, caller.name, self.hub.grants.prompt, still, may_ask,
                               by=owner_of_jobs(caller))
        except PluginError as e:
            if getattr(e, "owner_no", False):
                self.hub.grants.owner_said_no(caller)
            raise HubError(PLUGIN_KINDS.get(e.kind, "fatal"), str(e)) from None
        return self._json(200, out, line)

    def _quota(self, caller, line):
        """Refuse a caller over its day's cap, counting its calls still running; else hold this call's place."""
        if not caller.daily_calls:
            return
        with self.hub.lock:
            running = self.hub.running.get(caller.name, 0)
            if self.hub.usage.calls_today(caller.name) + running >= caller.daily_calls:
                now = time.localtime()
                left = 86400 - (now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec)  # until its day starts again
                raise HubError("quota", f"{caller.name} has made its {caller.daily_calls} calls today", left)
            self.hub.running[caller.name] = running + 1
        line["_held"] = True

    # --- the services ---

    def _wbridge_models(self, caller, line, gone):
        """/v1/models: the catalog of dictation, read-aloud and page reading as ever, and, for a caller allowed the LLM,
        Wbridge's /route/v1/models (the profiles it may use). Wbridge not answering never fails the catalog: the list is
        empty and a short note says Wbridge's state."""
        data, note = [], None
        if "llm" in caller.services:
            try:
                listed = json.loads(self.hub.router.backends[WBRIDGE].list_models(gone))
                data = [m for m in listed.get("data") or [] if isinstance(m, dict)
                        and ("*" in caller.profiles or m.get("id") in caller.profiles)]
            except HubError as e:
                note = {"state": e.kind}
            except (ValueError, AttributeError):
                note = {"state": "broken"}
            line.update(backend=WBRIDGE, tried=[WBRIDGE])
        out = {"object": "list", "data": data, NAME.lower(): self.hub.catalog()}
        if note:
            out["wbridge"] = note
        return self._json(200, out, line)

    def _llm(self, path, body, caller, line, gone):
        try:
            ask = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            raise HubError("user", "the body isn't JSON") from None
        if not isinstance(ask, dict):
            raise HubError("user", "the body must be a JSON object")
        if "models" in ask:  # another selector some servers honour: the profile checked below is the only one
            raise HubError("user", "\"models\" isn't a field this hub passes on: name one Wbridge profile in \"model\"")
        if "model" in ask and not (isinstance(ask["model"], str) and ask["model"].strip()):
            raise HubError("user", "model must be a Wbridge profile's name (a non-empty string), or left out")
        profile = ask.get("model") or "default"
        if not isinstance(profile, str):
            raise HubError("user", "model must be a profile's name")
        line["profile"] = profile
        denied = caller.may("llm", profile)
        if denied:
            raise denied
        self._quota(caller, line)
        sink = _Sink(self, gone, line)
        # what Wbridge reads is what was checked: the parsed copy (a repeated "model" key can't mean another profile there),
        # with "default" written in when the caller named none
        body = json.dumps({**ask, "model": profile}, ensure_ascii=False).encode()
        out = self.hub.forward_llm(path, body, sink, gone, line)
        sink.end()
        line.update(bytes=sink.bytes, **out)

    def _transcribe(self, ask, line, gone):
        seconds = speech.wav_seconds(ask["file"])
        line["audio_s"] = round(seconds or 0, 2)
        if not ask["stream"]:
            out = self.hub.router.call("asr", lambda b, _: b.transcribe(ask, None, gone), trip=line, gone=gone)
            text = out.get("text", "")
            if ask["response_format"] == "text":
                return self._send(200, text.encode(), "text/plain; charset=utf-8", line)
            return self._json(200, out, line)
        sink = _Sink(self, gone, line)
        said = {"text": ""}

        def partial(delta):  # the model server sends deltas; this Mac sends the text so far: both become OpenAI's deltas
            if not isinstance(delta, str):
                raise HubError("broken" if sink.started else "fatal", "a partial that isn't text")
            if not sink.started:
                sink.start(200, "text/event-stream")
            if said.get("mac") is None:  # this Mac sends the text so far; the model server what is new
                said["mac"] = b.name == "mac" if (b := backend_of.get("b")) else False
            if said["mac"]:
                if said.get("again") or not delta.startswith(said["text"]):  # a second pass from the start: its
                    said["again"] = True  # text comes whole in the last event, not as deltas on top of the first
                    return
                d = delta[len(said["text"]):]
                said["text"] = delta
            else:
                d = delta
                said["text"] += delta
            if not d:
                return
            sink.write(f"data: {json.dumps({'type': 'transcript.text.delta', 'delta': d}, ensure_ascii=False)}\n\n".encode())

        backend_of = {}

        def run(b, _):
            backend_of["b"] = b
            said.pop("mac", None)
            return b.transcribe(ask, partial, gone)

        out = self.hub.router.call("asr", run, sink, line, gone)
        sink.start(200, "text/event-stream")
        sink.write(f"data: {json.dumps({'type': 'transcript.text.done', **out}, ensure_ascii=False)}\n\n".encode())
        sink.end()
        line.update(status=200, bytes=sink.bytes)

    def _speak(self, ask, line, gone):
        line["chars"] = len(ask["input"])
        sink = _Sink(self, gone, line)
        wav = ask["response_format"] == "wav"

        class Framed:  # WAV: a stream header first, sizes unknown (as the model server's front door does)
            started = False

            def start(s, status, ctype):
                if not s.started:
                    s.started = True
                    sink.start(status, "audio/wav" if wav else "audio/pcm")
                    if wav:
                        sink.write(speech.wav_stream_header())

            def write(s, data):
                sink.write(data)

        framed = Framed()
        seconds = self.hub.router.call("tts", lambda b, m: b.speak(self.hub.with_tts_options(b, ask, m), framed, gone),
                                       framed, line, gone)
        framed.start(200, "")
        sink.end()
        line.update(status=200, bytes=sink.bytes, audio_s=seconds)

    def _play(self, body, line):
        """Read aloud on this Mac's speakers: {input, voice? (the owner's chosen one), persona?}."""
        if self.hub.play is None:
            raise HubError("missing", "this hub has no speakers to play on")
        try:
            ask = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            raise HubError("user", "the body isn't JSON") from None
        if not isinstance(ask, dict) or not isinstance(ask.get("input"), str) or not ask["input"].strip():
            raise HubError("user", "send {\"input\": the text, \"voice\"?: a voice's name, \"persona\"?: how to read it}")
        for k in ("voice", "persona"):
            if ask.get(k) is not None and not isinstance(ask[k], str):
                raise HubError("user", f"{k} must be text")
        if len(ask["input"]) > MAX_SPEAK:
            raise HubError("user", f"at most {MAX_SPEAK} characters to read on this Mac")
        line["chars"] = len(ask["input"])
        self.hub.play(ask["input"], ask.get("voice") or None, ask["persona"] if "persona" in ask else None)  # "": none
        return self._json(200, {"ok": True, "message": "reading aloud on this Mac"}, line)

    def _ocr(self, body, line, gone):
        try:
            ask = json.loads(body or b"{}")
            image = base64.b64decode(ask.get("image") or "", validate=True)
        except (ValueError, AttributeError, TypeError, RecursionError):
            raise HubError("user", "send {\"image\": base64 of a PNG or JPEG}") from None
        if not image:
            raise HubError("user", "no image: send it as base64 in \"image\"")
        line["pages"] = 1
        out = self.hub.router.call("ocr", lambda b, _: b.ocr({"image": image}, gone), trip=line, gone=gone)
        return self._json(200, out, line)

    def _voices(self, line):
        cooling = self.hub.router.status()
        plan = [b for b, _ in self.hub.router.plan("tts")]
        first = next((b for b in plan if not cooling.get(b, {}).get("cooling_s")), plan[0])
        b = self.hub.router.backends[first]
        voices = b.adapter.voices() if isinstance(b, B.Mac) else None
        if voices is None:
            conn, r = b.http.open("GET", "/v1/audio/voices", timeout=10)
            try:
                voices = json.loads(r.read()).get("voices", []) if r.status == 200 else []
            finally:
                B._Http.close(conn, r)
        return self._json(200, {"voices": voices, "backend": first}, line)

    # --- the model server's search ---

    def _search(self, path, body, caller, line, gone):
        """A search call passed on to the model server as it is, with the hub's search key (never the caller's token)."""
        line["service"] = "search"
        parts = path.split("/")  # "", v1, vector_stores, <collection>, search
        per_collection = len(parts) == 5 and parts[2] == "vector_stores" and parts[4] == "search" and COLLECTION.fullmatch(parts[3])
        if not per_collection and path not in SEARCH_PATHS:
            raise HubError("missing", f"{path}: not a call this hub answers")
        if self.command != ("GET" if path == "/v1/vector_stores" else "POST"):
            raise HubError("missing", f"{self.command} {path}: not a call this hub answers")
        denied = caller.may("search")
        if denied:
            raise denied
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if query and (path != "/v1/vector_stores" or not QUERY.fullmatch(query)):
            raise HubError("user", "only the collection list takes a query (limit, after: plain characters)")
        b = self.hub.router.backends.get("server")
        if b is None:
            raise HubError("missing", "search is the model server's: set its address first (Settings → Hub → Model server)")
        key = self.hub.search_key()
        if not key:
            raise HubError("refused", f"{b.shown}'s search key isn't saved: Settings → Hub → Model server")
        self._quota(caller, line)
        headers = {"Content-Type": self.headers.get("Content-Type") or "application/json", "Authorization": f"Bearer {key}",
                   "Accept": self.headers.get("Accept") or "application/json"}
        headers.update({h: self.headers[h] for h in MCP_HEADERS if path == "/mcp" and self.headers.get(h)})
        line["backend"], line["tried"] = "server", ["server"]
        conn, r = b.http.open(self.command, path + (f"?{query}" if query else ""), body or None, headers, gone)
        try:
            data = r.read(SEARCH_ANSWER + 1)
        except (OSError, http.client.HTTPException) as e:
            raise HubError("down", f"{b.shown}'s search answer broke off ({type(e).__name__})") from None
        finally:
            B._Http.close(conn, r)
        if len(data) > SEARCH_ANSWER:
            raise HubError("fatal", f"{b.shown}'s search answer is over {SEARCH_ANSWER // 2 ** 20} MB")
        if r.status == 401:  # its key, not the caller's question: the owner fixes it
            raise HubError("refused", f"{b.shown} didn't take the hub's search key: save it again (Settings → Hub → Model server)")
        self.send_response(r.status)
        self.send_header("Content-Type", r.getheader("Content-Type") or "application/json")
        self.send_header("Content-Length", str(len(data)))
        for h in MCP_HEADERS:
            if path == "/mcp" and r.getheader(h):
                self.send_header(h, r.getheader(h))
        _which(self, line)
        self.end_headers()
        self.wfile.write(data)
        line.update(status=r.status, bytes=len(data))
        return r.status

    # --- answers ---

    def _send(self, code, data, ctype, line=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        _which(self, line)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        if line is not None:
            line.update(status=code, bytes=len(data))
        return code

    def _json(self, code, obj, line=None):
        return self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json", line)

    def _error(self, e, status=None):
        status = status or e.status
        err = {"code": status, "type": e.kind, "message": str(e)}
        body = json.dumps({"error": err}, ensure_ascii=False).encode()
        sink = getattr(self, "_sink", None)
        if sink is not None and sink.started:  # the answer has begun: it ends here, with its error where it can say so
            self.close_connection = True
            try:
                if sink.ctype.startswith("text/event-stream"):
                    if self.path.split("?", 1)[0] == "/v1/chat/completions":  # a chat answer ends as OpenRouter's
                        end = {"object": "chat.completion.chunk",               # does: a last chunk saying it failed
                               "choices": [{"index": 0, "delta": {}, "finish_reason": "error"}]}
                        sink.write(b"data: " + json.dumps(end).encode() + b"\n\n")
                    sink.write(b"data: " + json.dumps({"type": "error", "error": {"code": status, "type": e.kind,
                                                                                   "message": str(e)}},
                                                      ensure_ascii=False).encode() + b"\n\n")
                    sink.end()
                # sound or a JSON body: the connection just ends short (no last chunk), so the caller sees it cut
            except OSError:
                pass
            return status
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if e.retry_after:
                self.send_header("Retry-After", str(e.retry_after))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass
        return status
