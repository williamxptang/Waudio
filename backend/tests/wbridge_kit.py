"""A stand-in Wbridge for the checks (test_hub_wbridge*.py, test_wbridge*.py, test_hub_page_wbridge.py): a Python HTTP server
in a thread with Wbridge's two doors as backend/waudio/wbridge.py describes them, and its own folder (admin-token,
stopped). Never the real Wbridge, its launch agent, its ports or its folder.

    admin door   /admin/status, /admin/options, /admin/backends, /admin/models, /admin/callers (GET, PUT), /admin/test/<backend>,
                 /admin/stop {"when"}: the token on every call; a request with an Origin header, or a Host that isn't
                 127.0.0.1:<port> or localhost:<port>, is refused; options and models each have a value it refuses; a save that
                 would leave a caller's choice with no working model is a 400 naming the choice. Backend controls (by their
                 `controls` list, as Wbridge 0.1.73): /admin/backends/<name>/models (+ load, unload, settings) and .../modes, .../mode.
                 Backends here are neutral: "alpha" (controls models), "beta" (controls mode); the caller is "app1".
    pass-through /route/v1/chat/completions (streamed with a tool_calls chunk, or one JSON answer), /route/v1/completions
                 and /route/v1/models: the key (KEY) on every call; each request is kept as it arrived (`seen`)

start()/halt() are its program starting and ending; runner(argv) is the stand-in for launchctl: it records the call and
"starts" the stand-in a moment later (never a real launchctl).
"""
import json, re, tempfile, threading, time
from urllib.parse import unquote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from modelserver_kit import SCRATCH, free_port
from hub_kit import stops
from waudio import NAME

TOKEN = "admin-token-0123456789abcdef"
KEY = "wbridge-llm-key-0123456789"
CHUNKS = [  # a streamed answer: text, a tool call, usage, the end (as OpenAI-style servers send them)
    b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"from wbridge "}}]}\n\n',
    b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"lookup","arguments":"{\\"q\\":\\"x\\"}"}}]}}]}\n\n',
    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":13,"completion_tokens":5}}\n\n',
    b"data: [DONE]\n\n",
]
CTX_400 = b'{"error":{"message":"This model\'s context is 8192 tokens, you sent 9000","type":"invalid_request_error","code":"context_length_exceeded","param":"messages"}}'
ERROR_EVENT = [b": ping\n\n", b'data: {"error":{"message":"the backend broke","type":"server_error","code":"upstream"}}\n\n', b"data: [DONE]\n\n"]
ONE = {"object": "chat.completion", "model": "opus", "usage": {"prompt_tokens": 7, "completion_tokens": 2},
       "choices": [{"index": 0, "message": {"role": "assistant", "content": "from wbridge"}, "finish_reason": "stop"}]}
TODAY = {"date": "2026-12-20", "chat": {"calls": 12, "fallbacks": 0, "rooms": {"alpha": {"calls": 12, "fallbacks": 0}}},
         "wbridge": {"calls": 28, "fallbacks": 3, "clients": {"opencode": {"calls": 25, "fallbacks": 3}, "notes-app": {"calls": 3, "fallbacks": 0}}},
         # groups the page has never heard of: one by its key, one with a label of its own, each with a map of named sub-counts
         "tools": {"calls": 5, "fallbacks": 0, "by_kind": {"fetch": {"calls": 3, "fallbacks": 0}, "search": {"calls": 2, "fallbacks": 0}}},
         "extras": {"label": "Side jobs", "calls": 4, "fallbacks": 0}}
OPTIONS = {"MAIN_MODEL": "opus", "MAIN_EFFORT": "high", "AUX_MODEL": "sonnet", "AUX_EFFORT": "low", "WBRIDGE_GENERIC_MAX": 2,
           "cache_split": True, "engine_watch": False, "GPU_URL": "https://gpu.example:8443", "DEEPSEEK_URL": "https://api.deepseek.example",
           "RETRY_LIMIT": "3"}
# what Wbridge may add to an option (all optional: label, help, kind "text" | "number" | "bool"); the rest send none, and the page
# falls back to the NAME, no help and a kind guessed from the value. RETRY_LIMIT's value is a string: only its kind says "number"
META = {"MAIN_MODEL": {"label": "Main model", "help": "The model for the main calls.", "kind": "text"},
        "MAIN_EFFORT": {"label": "Main effort", "help": "How hard that model thinks: low, medium, high, xhigh or max.", "kind": "text"},
        "AUX_MODEL": {"label": "Helper model", "help": "The model for the helper calls (or same).", "kind": "text"},
        "GPU_URL": {"label": "GPU box address", "help": "Where Wbridge finds the GPU box. Used from the next call."},
        "RETRY_LIMIT": {"label": "Retry limit", "help": "How many times a failed call is tried again.", "kind": "number"}}
START_TIME = {"MAIN_MODEL", "MAIN_EFFORT", "AUX_MODEL", "AUX_EFFORT", "WBRIDGE_GENERIC_MAX"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
LENGTHS = ("dynamic", "short", "long", "none")  # a choice's `length`, as the README says
CLASHES = ("opus", "gpubox", "opus+ds", "sonnet-l")  # model names Wbridge keeps for itself (generic models, other models)
EVIL = '<img src=x onerror="window.__pwn=7">"it\'s'  # a string that would inject an element, then an attribute, if it were taken as HTML
BUILTIN_BACKENDS = [
    {"name": "claude", "kind": "claude", "source": "built-in", "login": "keychain", "key_set": False, "pinned": False, "controls": []},
    {"name": "deepseek", "kind": "openai", "source": "built-in", "url": "https://api.deepseek.example", "key_env": "DEEPSEEK_API_KEY",
     "key_set": True, "pinned": False, "controls": []},
    {"name": "gpubox", "kind": "openai", "source": "built-in", "url": "https://gpu.example:8443", "key_set": False, "pinned": True, "wake_503": True,
     "controls": []},
    {"name": "alpha", "kind": "openai", "source": "built-in", "url": "http://127.0.0.1:9/v1", "key_set": True, "pinned": False, "controls": ["models"]},
    {"name": "beta", "kind": "openai", "source": "built-in", "url": "https://beta.example:8443", "key_set": False, "pinned": True, "controls": ["mode"]}]
BUILTIN_MODELS = {"default": ["gpubox:*", "deepseek:deepseek-v4-pro"], "deepseek": ["deepseek:deepseek-v4-pro"], "local": ["gpubox:*"],
                  "claude": ["claude:claude-sonnet-5-5"]}
BUILTIN_ALIASES = {"quick": "local"}
BUILTIN_CHOICES = {"main": {"gm": "default", "aux": "deepseek", "length": "short", "label": "Main", "help": "The usual one."}}
READ_ONLY_BACKEND = ("source", "key_set", "pinned", "login", "controls")
BACKEND_FIELDS = ("name", "kind", "url", "models", "key_env", "cert_sha256", "wake_503")
MODELS = [{"id": "m-small", "loaded": True, "loading": False, "label": "Small", "context": 8192},
          {"id": "m-big", "loaded": False, "loading": False, "label": "Big"},
          {"id": "m-evil", "loaded": False, "loading": False, "label": EVIL}]
MODES = [{"name": "FAST", "about": "Quick answers, small model", "model": "tiny.gguf", "slots": 4, "ready_s": 20, "ram_mib": 6000},
         {"name": "Deep", "about": "<b>Long</b> thinking", "model": "huge.gguf", "slots": 1, "ready_s": 90, "ram_mib": 48000}]


class Standin:
    def __init__(self, door=True, folder=None, token=TOKEN):
        self.folder = Path(folder) if folder else Path(tempfile.mkdtemp(prefix="wbridge-standin-", dir=SCRATCH))
        self.door, self.token = door, token
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.route = f"{self.base}/route/v1"
        self.seen = []  # (method, path, headers, raw body) of every call that got in
        self.refused = []  # (path, why): admin calls turned away
        self.options = dict(OPTIONS)
        self.saved = {k: v for k, v in OPTIONS.items() if k not in ("cache_split", "engine_watch")}  # options saved (and not removed)
        self.pending = []
        self.backends = [{"name": "lab", "kind": "openai", "url": "https://lab.example/v1", "models": ["lab-1"],
                          "key_env": "ROUTE_LAB", "cert_sha256": "ab" * 32, "wake_503": False},
                         {"name": "lab2", "kind": "openai", "url": "https://lab2.example/v1", "models": ["l2"],
                          "cert_sha256": "cd" * 32}]  # route.json's (with fields the page doesn't edit: a pin, an explicit wake_503: false)
        self.models = {"fast": {"tries": ["lab:lab-1", "claude:claude-sonnet-5-5"], "params": {"temperature": 0.5}, "label": "Fast one"}}  # route.json's
        self.caller_label = "App One"
        self.choices = {}  # app1's choices saved in route.json (the built-in "main" is Wbridge's own)
        self.controls = {}  # backend name -> the `controls` list it reports (overrides the default above: a check swaps them)
        self.omodels = [dict(m) for m in MODELS]  # alpha's models as its control lists them
        self.busy = {}  # model id -> "load" | "unload" while that action runs
        self.action_delay = 0.0  # seconds a load or unload takes
        self.action_fail = ""  # a load or unload answered 502 with this reason
        self.list_delay = 0.0  # seconds a list (models, modes) takes to answer
        self.list_fail = 0  # a list answered with this status (a 502: the backend is off)
        self.msettings = {"m-small": {"temperature": 0.7}}
        self.modes_state = {"current": "FAST", "default": "FAST", "next": None, "problem": None, "state": "ready", "running": "tiny.gguf"}
        self.mode_calls = []  # the bodies of POST .../mode
        self.mode_status = 0  # a mode switch answered with this status (a 409: not now; a 403: not allowed)
        self.mode_words = "the engine is busy: not now"  # its message ("" = no error body at all, as a bare 403 from a proxy)
        self.keys = set()  # ROUTE_ variables in Wbridge's .env (none: key_set is false)
        self.stopping = None  # "idle" | "now": a stop under way, as /admin/status says it
        self.health = "answers"
        self.extra_options, self.extra_backends, self.extra_today = {}, {}, {}  # more of what Wbridge reports, as it sends it (a check sets them)
        self.extra_put = {}  # what a PUT /admin/options took for those
        self.test_delay = 0.0  # seconds a test of a backend takes (it bumps today's count meanwhile: the page is redrawn)
        self.bump = 0
        self.stop_status = 0  # a stop answered with this status (a 500: Wbridge couldn't write its mark)
        self.status_delay = 0.0  # seconds /admin/status takes (it waits on a slow server for real)
        self.file_error = ""  # options.json / route.json broken as GET says it (file_error, route_json_error)
        self.broken = ""  # a broken options.json: its PUT answers 409 with these words
        self.claude_login = "keychain"
        self.in_flight = 0
        self.ignore_stop = False  # a stop is answered and its stopped file set, but it goes on answering and says nothing of
        #                           a stop in its status (a hung one: the app's own timers end the "Stopping…")
        self.began, self.upstream_closed = False, False  # a "hang" answer began; the caller left and it saw that
        self.hold = None  # an Event: a pass-through call waits for it (a call in flight)
        self.runs = []  # what the launchctl stand-in was asked
        self.delay = 0.3  # seconds before the program the launchctl stand-in starts answers
        self.httpd = None
        self.lock = threading.Lock()
        if door:
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "admin-token").write_text(token + "\n")
        stops.append(self.halt)

    @property
    def up(self):
        return self.httpd is not None

    def start(self):
        if self.httpd is not None:
            return
        self.stopping = None
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                me._handle(self)

            do_POST = do_PUT = do_GET

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self.httpd = Quiet(("127.0.0.1", self.port), H)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def halt(self):
        with self.lock:
            httpd, self.httpd = self.httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()

    def runner(self, argv):
        """launchctl's stand-in: recorded, and the program "starts" a moment later."""
        self.runs.append(list(argv))
        threading.Timer(self.delay, self.start).start()
        return 0, ""

    # --- one call ---

    def _send(self, h, code, obj, extra=None):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        h.send_response(code)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(data)

    def _handle(self, h):
        raw = h.rfile.read(int(h.headers.get("Content-Length") or 0)) if h.command != "GET" else b""
        path = h.path.split("?", 1)[0]
        if path.startswith("/admin"):
            return self._admin(h, path, raw)
        if path.startswith("/route/v1"):
            return self._route(h, path, raw)
        self._send(h, 404, {"error": {"message": "not here"}})

    def _admin(self, h, path, raw):
        headers = dict(h.headers.items())
        why = None
        if not self.door:
            return self._send(h, 404, {"error": {"message": "no admin door"}})
        if "Origin" in h.headers:  # any Origin header, an empty one too
            why = "origin"
        elif h.headers.get("Host") not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            why = "host"
        elif h.headers.get("Authorization") != f"Bearer {self.token}":
            why = "token"
        if why:
            self.refused.append((path, why))
            return self._send(h, 401 if why == "token" else 403, {"error": {"message": f"refused ({why})"}})
        self.seen.append((h.command, path, headers, raw))
        body = json.loads(raw or b"{}")
        mark = (self.folder / "stopped").exists()
        if path == "/admin/status" and h.command == "GET":
            time.sleep(self.status_delay)
            return self._send(h, 200, {
                "version": "0.1.56", "pid": 4242, "started": "2026-12-20T08:00:00.000Z",
                "options": {k: {"value": v, "source": "options.json" if k in self.saved else "default"} for k, v in self.options.items()},
                "inflight": {"default": self.in_flight} if self.in_flight else {}, "stopped_mark": mark, "stopping": self.stopping,
                "today": {**TODAY, "wbridge": {**TODAY["wbridge"], "calls": TODAY["wbridge"]["calls"] + self.bump}, **self.extra_today},
                "backends": {"claude": {"login": self.claude_login, "label": "Claude"}, "deepseek": {"key": True, "url": "https://api.deepseek.example"},
                             "gpubox": {"url": "https://gpu.example:8443", "health": self.health, "served": "qwen-test.gguf"},
                             # backends the page has never heard of: by their fields (health; nothing it knows)
                             "spare": {"url": "https://spare.example", "health": "answers (idle)", "served": "tiny.gguf"},
                             "odd": {"url": "https://odd.example"}, **self.extra_backends}})
        if path == "/admin/options":
            if h.command == "PUT":
                if not isinstance(body, dict):
                    return self._send(h, 400, {"error": {"message": "the body must be a JSON object of options"}})
                for k, v in body.items():
                    if k in self.extra_options:
                        continue
                    if k not in OPTIONS:
                        return self._send(h, 400, {"error": {"message": f"unknown option {k}; known: {', '.join(OPTIONS)}"}})
                    if k == "engine_watch" and v is True:
                        return self._send(h, 400, {"error": {"message": "engine_watch can't be on: no engine file here"}})
                    if k.endswith("_EFFORT") and v is not None and v not in EFFORTS:
                        return self._send(h, 400, {"error": {"message": f"{k} must be one of {', '.join(EFFORTS)}"}})
                if self.broken:  # (after the body's own checks, as Wbridge's door does)
                    return self._send(h, 409, {"error": {"message": self.broken}})
                for k, v in body.items():
                    if k in self.extra_options:
                        self.extra_put[k] = v
                    elif v is None:
                        self.saved.pop(k, None)
                        self.options[k] = OPTIONS[k]
                    else:
                        self.saved[k] = self.options[k] = v
                    if k in START_TIME and k not in self.pending:
                        self.pending.append(k)
            return self._send(h, 200, {"options": {k: {"value": self.saved.get(k), "in_force": (OPTIONS[k] if k in START_TIME else v),
                                                       "source": "options.json" if k in self.saved else "default",
                                                       "applies": "next start" if k in START_TIME else "live", **META.get(k, {}),
                                                       **({"pending_restart": k in self.pending} if k in START_TIME else {})}
                                                for k, v in self.options.items()} | self.extra_options, **({"file_error": self.file_error} if self.file_error else {})})
        if path == "/admin/backends":
            if h.command == "PUT":
                for i, b in enumerate(body.get("backends") or []):  # (the words of profiles/route/edit.mjs; read-only fields are ignored)
                    bad = [k for k in b if k not in BACKEND_FIELDS and k not in READ_ONLY_BACKEND]
                    if bad:
                        return self._send(h, 400, {"error": {"message": f"backends[{i}]: unknown field \"{bad[0]}\"; known: {', '.join(BACKEND_FIELDS)}"}})
                    if b.get("key_env") and not str(b["key_env"]).startswith("ROUTE_"):
                        return self._send(h, 400, {"error": {"message": f"backends[{i}] ({b.get('name')}): key_env \"{b['key_env']}\" is not allowed: it must be a variable made for route backends, named ROUTE_<NAME>"}})
                given = [{k: v for k, v in b.items() if k in BACKEND_FIELDS} for b in body.get("backends") or [] if b.get("source") != "built-in"]
                broken = self._broken(self.models, given)
                if broken:
                    return self._send(h, 400, {"error": {"message": broken}})
                self.backends = given
            return self._send(h, 200, {"backends": [{**b, "controls": self.controls.get(b["name"], b["controls"])} for b in BUILTIN_BACKENDS]
                                                    + [{**b, "source": "route.json", "key_set": b.get("key_env") in self.keys, "pinned": False,
                                                        "controls": self.controls.get(b["name"], [])} for b in self.backends],
                                       **({"route_json_error": self.file_error} if self.file_error else {})})
        if path == "/admin/models":
            if h.command == "PUT":
                given = body.get("models") or {}
                for name in given:
                    if name in CLASHES:
                        return self._send(h, 400, {"error": {"message": f"model \"{name}\": the name clashes with a generic model name; choose another"}})
                kept = {n: {k: v for k, v in m.items() if k != "source"} for n, m in given.items()
                        if not (m.get("source") == "built-in" and n in BUILTIN_MODELS and m.get("tries") == BUILTIN_MODELS[n])}
                broken = self._broken(kept, self.backends)
                if broken:
                    return self._send(h, 400, {"error": {"message": broken}})
                self.models = kept
            return self._send(h, 200, self._models_view())
        if path == "/admin/callers":
            if h.command == "PUT":
                for name, c in (body.get("callers") or {}).items():
                    if name == "generic" and "choices" in c:
                        return self._send(h, 400, {"error": {"message": 'caller "generic" has no choices: only callers with choices take a PUT'}})
                    if name not in ("generic", "app1"):
                        return self._send(h, 400, {"error": {"message": f"no caller {name}; known: generic, app1"}})
                if "app1" not in (body.get("callers") or {}) or "choices" not in body["callers"]["app1"]:
                    return self._send(h, 400, {"error": {"message": "the body must hold app1's choices (nothing to save)"}})
                kept = {}
                for cn, c in body["callers"]["app1"]["choices"].items():
                    rest = {k: v for k, v in c.items() if k != "source"}
                    for f in ("gm", "aux"):
                        if rest.get(f) not in {**BUILTIN_MODELS, **self.models}:
                            return self._send(h, 400, {"error": {"message": f"choice \"{cn}\": {f} names \"{rest.get(f)}\", which is not a model app1 can run"}})
                    for f in ("gm_effort", "aux_effort"):
                        if rest.get(f) is not None and rest[f] not in EFFORTS:
                            return self._send(h, 400, {"error": {"message": f"choice \"{cn}\": {f} must be one of {', '.join(EFFORTS)}"}})
                    if rest.get("length", "none") not in LENGTHS:
                        return self._send(h, 400, {"error": {"message": f"choice \"{cn}\": length must be one of {', '.join(LENGTHS)}", "field": "length"}})
                    if cn in BUILTIN_CHOICES and rest == BUILTIN_CHOICES[cn]:
                        continue
                    kept[cn] = rest
                self.choices = kept
            return self._send(h, 200, self._callers_view())
        bc = re.fullmatch(r"/admin/backends/([a-z0-9._-]+)/(.+)", path)
        if bc:
            return self._control(h, bc.group(1), bc.group(2), body)
        if path.startswith("/admin/test/") and h.command == "POST":
            name = path.rsplit("/", 1)[1]
            if name not in ("claude", "deepseek", "gpubox") + tuple(b["name"] for b in self.backends):
                return self._send(h, 404, {"error": {"message": f"no backend {name}; known: claude, deepseek, gpubox"}})
            if self.test_delay:
                self.bump += 1
                time.sleep(self.test_delay)
            return self._send(h, 200, {"ok": name != "gpubox", "seconds": 0.12, **({"error": "asleep"} if name == "gpubox" else {})})
        if path == "/admin/stop" and h.command == "POST":
            when = body.get("when")
            if self.stop_status:
                return self._send(h, self.stop_status, {"error": {"message": "admin error: couldn't write the stopped mark"}})
            if when not in ("idle", "now"):
                return self._send(h, 400, {"error": {"message": 'when must be "idle" or "now"'}})
            if self.stopping and not (self.stopping == "idle" and when == "now"):
                return self._send(h, 409, {"error": {"message": f"already stopping ({self.stopping})"}})
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "stopped").write_text("")
            self.stopping = None if self.ignore_stop else when
            self._send(h, 202, {"stopping": when})
            threading.Thread(target=self._stop, args=(when,), daemon=True).start()
            return
        self._send(h, 404, {"error": {"message": "no such admin call"}})

    def _models_view(self):
        models = {**{n: {"tries": t, "params": {}, "source": "built-in"} for n, t in BUILTIN_MODELS.items()},
                  **{n: {**m, "params": m.get("params", {}), "source": "route.json"} for n, m in self.models.items()}}
        return {"models": models, "aliases": dict(BUILTIN_ALIASES), **({"route_json_error": self.file_error} if self.file_error else {})}

    def _callers_view(self):
        merged = {**BUILTIN_CHOICES, **self.choices}
        return {"callers": {
            "generic": {"label": "Programs", "help": "Every other program: the template each caller gets."},
            "app1": {"label": self.caller_label, "help": "App one's Model box names one of these choices.",
                     "choices": {n: {**c, "source": "route.json" if n in self.choices else "built-in"} for n, c in merged.items()},
                     "builtin_choices": list(BUILTIN_CHOICES), "from_route_json": list(self.choices)}}}

    def _broken(self, models, backends):
        """What a save of models or backends would break: a choice whose model has no try on a backend that is there. -> words, or None."""
        names = {b["name"] for b in BUILTIN_BACKENDS} | {b["name"] for b in backends}
        every = {**{n: {"tries": t} for n, t in BUILTIN_MODELS.items()}, **models}
        for cn, c in {**BUILTIN_CHOICES, **self.choices}.items():
            for f in ("gm", "aux"):
                m = every.get(c.get(f))
                if m is None or not any(t.split(":", 1)[0] in names for t in m["tries"]):
                    return f"this would break app1's choices (choice \"{cn}\": {f} model \"{c.get(f)}\" would have no working backend); change the choice first"
        return None

    def _control(self, h, name, rest, body):
        """/admin/backends/<name>/...: the controls a backend lists, and a 404 for one it doesn't."""
        have = self.controls.get(name, next((b["controls"] for b in BUILTIN_BACKENDS if b["name"] == name), None))
        if have is None:
            return self._send(h, 404, {"error": {"message": f"no backend {name}"}})
        parts = rest.split("/")
        kind = "models" if parts[0] == "models" else "mode" if parts[0] in ("modes", "mode") else None
        if kind not in have:
            return self._send(h, 404, {"error": {"message": f"this backend has no {kind} control"}})
        if kind == "models":
            if len(parts) == 1 and h.command == "GET":
                time.sleep(self.list_delay)
                if self.list_fail:
                    return self._send(h, self.list_fail, {"error": {"message": "the model server isn't answering"}})
                return self._send(h, 200, {"models": [{**m, "loading": self.busy.get(m["id"]) == "load", "loaded": m["loaded"]} for m in self.omodels]})
            mid = unquote(parts[1]) if len(parts) > 1 else ""
            if "/" in mid or not mid:
                return self._send(h, 400, {"error": {"message": "a model id has no slash"}})
            if mid not in [m["id"] for m in self.omodels]:
                return self._send(h, 404, {"error": {"message": "no such model"}})
            if len(parts) == 3 and parts[2] in ("load", "unload") and h.command == "POST":
                if self.busy.get(mid):
                    return self._send(h, 409, {"error": {"message": "that model is already loading or unloading"}})
                if self.action_fail:
                    return self._send(h, 502, {"error": {"message": self.action_fail}})
                self.busy[mid] = parts[2]
                try:
                    time.sleep(self.action_delay)
                    for m in self.omodels:
                        if m["id"] == mid:
                            m["loaded"] = parts[2] == "load"
                finally:
                    self.busy.pop(mid, None)
                return self._send(h, 200, {"ok": True, "id": mid, "loaded": parts[2] == "load"})
            if len(parts) == 3 and parts[2] == "settings":
                if h.command == "PUT":
                    bad = [k for k in body if k not in ("temperature", "top_p", "max_tokens")]
                    if bad:
                        return self._send(h, 400, {"error": {"message": f"{bad[0]} is not a setting that can be changed here"}})
                    self.msettings[mid] = body
                return self._send(h, 200, {"ok": True, "id": mid, "settings": self.msettings.get(mid, {})} if h.command == "PUT"
                                  else {"id": mid, "settings": self.msettings.get(mid, {})})
        else:
            if rest == "modes" and h.command == "GET":
                time.sleep(self.list_delay)
                if self.list_fail:
                    return self._send(h, self.list_fail, {"error": {"message": "the model server isn't answering"}})
                return self._send(h, 200, {**self.modes_state, "modes": MODES})
            if rest == "mode" and h.command == "POST":
                self.mode_calls.append(body)
                if self.mode_status:
                    return self._send(h, self.mode_status, {"error": {"message": self.mode_words}} if self.mode_words else {})
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", str(body.get("mode"))) or body["mode"] not in [m["name"] for m in MODES]:
                    return self._send(h, 400, {"error": {"message": f"no mode {body.get('mode')}"}})
                self.modes_state["next"] = body["mode"]
                return self._send(h, 200, {"engine": "llm", "mode": body["mode"], "when": "next idle"})
        self._send(h, 404, {"error": {"message": "no such admin call"}})

    def _stop(self, when):
        if when == "idle":
            while self.in_flight:
                time.sleep(0.05)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "stopped").write_text("")
        if not self.ignore_stop:
            self.halt()
            self.stopping = None

    def _route(self, h, path, raw):
        self.seen.append((h.command, path, dict(h.headers.items()), raw))
        if h.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send(h, 401, {"error": {"message": "wrong key"}})
        if path == "/route/v1/models":
            return self._send(h, 200, {"object": "list", "data": [{"id": "fast", "object": "model"}, {"id": "opus", "object": "model"}]})
        try:
            ask = json.loads(raw)
        except ValueError:
            return self._send(h, 400, {"error": {"message": "not JSON"}})
        if ask.get("model") == "refuse-me":
            return self._send(h, 400, {"error": {"message": "no such profile: refuse-me"}})
        self.in_flight += 1
        try:
            model = ask.get("model")
            if model == "ctx-400":  # Wbridge's own context error, word for word
                return self._send(h, 400, CTX_400)
            if model == "error-event":  # a ping, then an error event instead of any content
                return self._stream(h, ERROR_EVENT, 0.05)
            if model == "pings":  # pings for a while, then the answer
                return self._stream(h, [b": ping\n\n"] * 4 + CHUNKS, 0.15)
            if model == "hang":  # an answer that never ends: until the caller leaves
                h.send_response(200)
                h.send_header("Content-Type", "text/event-stream")
                h.send_header("Transfer-Encoding", "chunked")
                h.end_headers()
                self.upstream_closed = False
                self.began = True
                try:
                    while True:
                        h.wfile.write(b"b\r\n: waiting\n\n\r\n")
                        h.wfile.flush()
                        time.sleep(0.1)
                except OSError:
                    self.upstream_closed = True
                    return
            if model in ("says-waudio", "says-wbridge") and not ask.get("stream"):
                return self._send(h, 200, ONE, {f"X-{NAME}-Backend" if model == "says-waudio" else "X-Wbridge-Backend": "gpubox"})
            if self.hold is not None:
                self.hold.wait(30)
            if not ask.get("stream"):
                return self._send(h, 200, ONE, {"X-Wbridge-Backend": "claude"})
            self._stream(h, CHUNKS, 0.05)
        finally:
            self.in_flight -= 1

    def _stream(self, h, chunks, gap):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        for c in chunks:
            h.wfile.write(b"%x\r\n%s\r\n" % (len(c), c))
            h.wfile.flush()
            time.sleep(gap)
        h.wfile.write(b"0\r\n\r\n")


def wait(cond, within=10.0, every=0.05):
    end = time.monotonic() + within
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(every)
    return bool(cond())
