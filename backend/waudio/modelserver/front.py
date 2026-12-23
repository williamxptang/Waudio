"""The model server's front door (plan 6 phase 3): the one address clients use ([server] listen, the model server "0.0.0.0:8080").
The engines listen on 127.0.0.1 only; nothing reaches them but through here.

LLM calls (the engine with role "llm") pass through unchanged: every path, method, query and body goes to the engine
as it came, and its answer comes back as it was made: streamed answers chunk by chunk, never held back, llama-server's
own fields (timings, usage, slots …) untouched. A caller that hangs up ends the engine's call too (its connection is
closed, as if the caller had been talking to the engine).

Honest answers:
  - /v1/models and /models answer at once: from the engine when it is ready, else from a copy of its list (taken
    each time the LLM turns ready; models.json beside the status file), with a state header saying what it is doing.
  - /health, /v1/health, /props, /slots, /metrics answer at once: the engine's answer when it is ready, else 503.
  - any other call waits for the engine to be ready: an engine that is stopped, failed or unloaded is started (the
    ledger decides, as for any start), and the call waits up to the caller's limit (the X-Waudio-Wait header, in
    seconds; else [server] wait_s). A call that would wait longer gets 503 with Retry-After and the reason in words.
  - / is a status page and /status the same as JSON (the server's status file, read live).
  - /v1/contract says which of the contract's services this server offers (contract.py; never the LLM's).
  - a path llama-server doesn't serve (a browser's /favicon.ico, a probe) is 404 and never starts the LLM.
Every call is one line in the call log ([server] call_log): time, caller, method, path, engine, status, wait,
duration, bytes, and the engine's usage and timings when the answer carries them.

Framing: an answer with a length keeps it (one cut short by the engine closes the caller's connection, never leaves it
waiting); a streamed answer goes chunked to an HTTP/1.1 caller and always ends with its last chunk (Connection: close
or not), and to an HTTP/1.0 caller as a body that ends when the connection closes; HEAD, 204 and 304 carry the
engine's own headers and no body. Limits: a request body up to MAX_REQUEST, a wait up to the LLM's start limit plus a
minute, a caller silent for IDLE_S is let go.
"""
import base64, html, http.client, ipaddress, json, logging, os, select, socket, ssl, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import contract, gpuqueue, speech
from .config import PRIORITIES
from . import images
from .ocr import page_text
from .worker import protocol
from .identity import NAME, VERSION

log = logging.getLogger("waudio.modelserver")
HOP = {"connection", "keep-alive", "proxy-connection", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "content-length"}  # never passed on (each side has its own)
QUICK = {"/health", "/v1/health", "/props", "/slots", "/metrics"}  # answered at once: they never start an engine
MODELS = {"/v1/models", "/models"}
SPEECH = {"/v1/audio/transcriptions": "asr", "/v1/audio/speech": "tts", "/v1/audio/voices": "tts"}  # done here, not passed
# the contract's fixed names (contract.json): renaming the app or the server changes none of them
OCR_PATH = contract.service("ocr")["path"]  # a page read by the engine with role "ocr" (a model worker): {"image": base64}
WAIT_HEADER = contract.header("wait")  # the caller's own wait limit, in seconds
PRIORITY_HEADER = contract.header("priority")  # a GPU call's class (live, normal, background): the hub's word, from the
# owner's control addresses only; anyone else's call has [server] default_priority (a caller can't raise its own)
STATE_HEADER = contract.header("state")  # what the engine is doing, on answers made here
RETRY_AGAIN_S = 10  # an engine that failed or was just refused: started again by a call at most this often
TAIL = 64 * 1024  # the last bytes of a streamed answer kept for the call log's usage and timings
KEEP_BODY = 4 * 1024 * 1024  # a non-streamed answer up to this size is read for the call log's usage and timings
MAX_REQUEST = 64 * 1024 * 1024  # the largest request body taken (a 60k-token prompt is well under 1 MB)
IDLE_S = 300  # a caller that sends or reads nothing for this long is let go (an idle keep-alive connection too)
LLM_PATHS = {"/v1", "/completion", "/completions", "/chat", "/tokenize", "/detokenize", "/infill", "/embedding",
             "/embeddings", "/rerank", "/reranking", "/apply-template", "/lora-adapters", "/slots", "/props", "/health",
             "/metrics", "/models", "/sleep"}  # llama-server's paths (by their first part); anything else is 404


from .tls import FrontDoorError, LOOPBACK, tls_context  # noqa: E402  (here too: the front door's own names)


class Refusal(str):
    """Why a call wasn't let in, with the state its answer says (X-Waudio-State) when it isn't the engine's own."""

    def __new__(cls, text, state):
        out = super().__new__(cls, text)
        out.state = state
        return out


class FrontDoor:
    def __init__(self, sup):
        self.sup = sup
        cfg = sup.cfg
        self.llm = cfg.role("llm")
        self.models_file = Path(cfg.status_file).with_name("models.json")
        self.call_log = Path(cfg.call_log) if cfg.call_log else None
        self.log_lock = threading.Lock()
        self.attempts = {}  # engine name -> (when a call last asked for it to be started, an Event set when that ended)
        self.start_lock = threading.Lock()
        host, _, port = cfg.listen.rpartition(":")
        tls = tls_context(cfg)  # before anything listens: no certificate, no front door
        door = self

        class Handler(_Handler):
            front = door

        try:
            self.httpd = _Server((host, int(port)), Handler)
        except OSError as e:
            raise FrontDoorError(f"the front door can't listen on {cfg.listen}: {e.strerror or e}") from None
        self.https = tls is not None
        if tls is not None:  # each caller's handshake happens in its own thread, on its first read: a slow one never
            self.httpd.socket = tls.wrap_socket(self.httpd.socket, server_side=True,  # holds up the others
                                                do_handshake_on_connect=False)
        self.thread = None
        self.closed = threading.Event()
        self.queue = gpuqueue.GpuQueue(sup)  # each GPU card's calls by class, then in order (plan 6 phase 5)
        sup.queue = self.queue

    @property
    def address(self):
        return self.httpd.server_address

    def serve(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True,
                                       name="front door")
        self.thread.start()
        if self.llm:
            threading.Thread(target=self._keep_model_list, daemon=True, name="model list").start()

    def _keep_model_list(self):
        """Each time the LLM turns ready (a start, a restart), its model list is copied once: /v1/models then answers
        at once even while it is down, without a client having asked first."""
        e, copied, said = self.sup.engines[self.llm], None, None
        while not self.closed.wait(1.0):
            if e.state != "ready" or copied == e.since:
                continue
            try:
                conn = http.client.HTTPConnection("127.0.0.1", e.spec.port, timeout=5)
                conn.request("GET", "/v1/models")
                r = conn.getresponse()
                body = r.read(KEEP_BODY)
                conn.close()
                if r.status == 200:
                    keep_models(self.models_file, body)
                    copied, said = e.since, None
                    continue
                why = f"it answered {r.status}"
            except (OSError, http.client.HTTPException) as err:
                why = str(err)
            if why != said:  # once per kind of failure, not every second
                log.warning(f"front door: copying the model list: {why} (tried again every second)")
                said = why

    def close(self):
        self.closed.set()
        self.queue.close()
        self.httpd.shutdown()
        self.httpd.server_close()

    # --- the engine behind a call ---

    def max_wait(self):
        """The longest a call may wait for the LLM: its start limit, plus a minute."""
        return self.sup.engines[self.llm].spec.start_timeout_s + 60 if self.llm else 60

    def wait_ready(self, name, limit, gone=None):
        """Have engine name ready within limit seconds (starting it if it is down). -> (True, "", 0) or (False, the
        reason, seconds to retry after); (False, None, 0) when the caller left (gone, an Event) while it waited. A
        server that is stopping starts nothing. (An engine's start limit is a deadline, not how long it takes, so the
        call waits out its own limit rather than being turned away on the deadline.)"""
        sup, e = self.sup, self.sup.engines[name]
        end = time.monotonic() + max(0.0, limit)
        while True:
            if gone is not None and gone.is_set():
                return False, None, 0
            if e.state == "ready" and name not in sup.loading:
                return True, "", 0
            if sup.abort.is_set():
                return False, "the server is stopping", 30
            if e.state in ("stopped", "failed", "refused", "unloaded") and not e.ending:
                attempt = self._start(name, gated=e.state in ("failed", "refused"))
                if attempt.is_set() and e.state in ("failed", "refused"):  # tried, and it didn't work: say so now
                    return (False,) + self._why(name)
            if time.monotonic() >= end:
                return (False,) + self._why(name)
            time.sleep(0.05)

    def admit(self, name, limit, gone, priority="normal"):
        """Let a call go to engine name: a GPU engine through the GPU queue (its turn, in arrival order), a CPU engine
        once it is ready. -> (True, "", 0, ticket) — ticket: its place on the GPU, given back with release (None for a
        CPU engine) — or (False, the reason, seconds to retry after, None); (False, None, 0, None) when the caller left."""
        if self.sup.engines[name].spec.device != "gpu":
            return self.wait_ready(name, limit, gone) + (None,)
        try:
            return True, "", 0, self.queue.enter(name, limit, gone, priority)
        except gpuqueue.Gone:
            return False, None, 0, None
        except gpuqueue.Reserved as err:  # the owner holds the GPU: said as the state "reserved"
            return False, Refusal(str(err), "reserved"), err.retry_after, None
        except gpuqueue.Busy as err:
            return False, str(err), err.retry_after, None
        except Exception as err:  # a surprise is a plain 503, never a dropped call
            log.error(f"front door: the GPU queue for {name}: {type(err).__name__}: {err}")
            return False, f"the GPU queue failed on this call ({type(err).__name__}: {err})", gpuqueue.RETRY_AGAIN_S, None

    def release(self, ticket, whole=True):
        """The call is over; whole: answered as asked (its time teaches the queue how long calls take)."""
        if ticket is not None:
            self.queue.leave(ticket, learn=whole)

    def control_allowed(self, address):
        return control_allowed(address, self.sup.cfg.control_from)

    def _start(self, name, gated=True):
        """Ask the supervisor to start (or load back) name, in the background; one that failed or was refused (gated)
        at most once per RETRY_AGAIN_S, one that was stopped (or unloaded) at once. -> the Event of that attempt (set
        once it has ended)."""
        with self.start_lock:
            if self.sup.abort.is_set():  # stopping: nothing is started
                done = threading.Event()
                done.set()
                return done
            last = self.attempts.get(name)
            if last is not None and (not last[1].is_set() or (gated and time.monotonic() - last[0] < RETRY_AGAIN_S)):
                return last[1]
            ended = threading.Event()
            self.attempts[name] = (time.monotonic(), ended)
        try:
            threading.Thread(target=self._ensure, args=(name, ended), daemon=True, name=f"start {name}").start()
        except RuntimeError as e:  # no thread to be had: this attempt is over, a later call tries again
            log.error(f"front door: starting {name}: {e}")
            ended.set()
        return ended

    def _ensure(self, name, ended):
        try:
            self.sup.ensure(name)
        except Exception as e:  # a surprise is the engine's failure, never the front door's
            log.error(f"front door: starting {name}: {type(e).__name__}: {e}")
            self.sup.engines[name]._fail(f"couldn't start: {type(e).__name__}: {e}")
        finally:
            with self.start_lock:  # the gate counts from the attempt's end: a slow failed start isn't retried at once
                if self.attempts.get(name, (None, None))[1] is ended:
                    self.attempts[name] = (time.monotonic(), ended)
            ended.set()

    def _why(self, name):
        """(the reason a call can't go to name now, seconds to retry after)."""
        e = self.sup.engines[name]
        if e.state == "starting":
            left = e.spec.start_timeout_s - (time.time() - e.since)
            return f"{name} is starting (up to {max(left, 0):.0f} s more)", max(1, int(left) + 1)
        if e.state == "loading" or name in self.sup.loading:
            return f"{name} is loading its model back", max(1, int(e.spec.start_timeout_s))
        if e.state in ("unloading", "stopping") or e.ending:
            return f"{name} is {'being ended' if e.ending else e.state}", max(1, int(e.spec.stop_grace_s))
        if e.state == "refused":
            return f"{name} can't start now: {e.reason}", RETRY_AGAIN_S
        if e.state == "failed":
            return f"{name} failed: {e.reason}", RETRY_AGAIN_S
        return f"{name} is {e.state}{': ' + e.reason if e.reason else ''}", RETRY_AGAIN_S

    # --- the call log ---

    def note(self, line):
        if self.call_log is None:
            return
        text = json.dumps(line, ensure_ascii=False) + "\n"
        try:
            with self.log_lock:
                self.call_log.parent.mkdir(parents=True, exist_ok=True)
                with open(self.call_log, "a", encoding="utf-8") as f:
                    f.write(text)
        except OSError as e:
            log.error(f"call log {self.call_log}: {e}")


NAMED = ("id", "name", "model", "model_alias")  # where an engine's answer names its model (a file path, often)


def named_models(body, shown):
    """The model list or /props as the engine said it, with its model named as the owner named it (shown) wherever it
    names its model (its file's path, or an alias it was started with), and model_path left out: the model server's
    folders never reach a caller. Not JSON: as it was."""
    try:
        data = json.loads(body)
    except ValueError:
        return body

    def clean(v):
        if isinstance(v, dict):
            return {k: (shown if k in NAMED and isinstance(x, str) else clean(x))  # its path, or an alias: the owner's name
                    for k, x in v.items() if k != "model_path"}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    return json.dumps(clean(data)).encode()


def keep_models(f, body):
    """The model list's copy, written whole (a temporary file of its own, then swapped in); not JSON: not kept."""
    try:
        json.loads(body)
    except ValueError:
        return
    tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # one per writer: no two share it
    try:
        tmp.write_bytes(body)
        tmp.replace(f)
    except OSError as e:
        log.error(f"front door: keeping the model list: {e}")
        try:
            tmp.unlink(missing_ok=True)  # its own half-written temporary file: never left behind
        except OSError:
            pass


def _address(text):
    """An address or network as the controls compare it: an IPv4-mapped IPv6 one as IPv4 (a %scope is Python's to
    read)."""
    net = ipaddress.ip_network(text, strict=False)
    if net.version == 6 and net.prefixlen >= 96 and net.network_address.ipv4_mapped:
        net = ipaddress.ip_network(f"{net.network_address.ipv4_mapped}/{net.prefixlen - 96}", strict=False)
    return net


def own_host(host):
    """Is a request's Host this machine: an address (any), or this machine's own name (modelserver, modelserver.local,
    localhost)? A page rebound to this address by DNS names its own host instead."""
    host = host.strip().lower()
    if host.startswith("["):  # [IPv6]:port
        name = host[1:host.index("]")] if "]" in host else ""
    else:
        name, _, port = host.rpartition(":") if host.count(":") == 1 else (host, "", "")  # name:port, or bare IPv6
        if host.count(":") == 1 and not (port.isascii() and port.isdigit()):
            return False  # "name:" or "name:abc" isn't a port: never this machine
    name = name.rstrip(".") if not name.startswith("[") else name  # "modelserver.local." is the same name, fully spelled
    if not name:
        return False
    try:
        ipaddress.ip_address(name.split("%", 1)[0])
        return True
    except ValueError:
        pass
    me = socket.gethostname().lower()
    return name in ("localhost", me, me.split(".")[0], me.split(".")[0] + ".local")


def control_allowed(address, allowed):
    """Is a caller at address (as the socket says it, maybe "::ffff:1.2.3.4" or "fe80::1%en0") one of allowed
    ([server] control_from: addresses or networks)?"""
    try:
        caller = _address(address)
    except ValueError:
        return False
    return any(caller.version == a.version and caller.subnet_of(a) for a in map(_address, allowed))  # (a scope counts)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128  # callers waiting to be taken (the default 5 is for small servers)

    def handle_error(self, request, client_address):
        """A caller that can't speak https (plain http, a scan, a handshake cut short) is one quiet log line, never a
        traceback per connection."""
        e = sys.exc_info()[1]
        if isinstance(e, (ssl.SSLError, ConnectionError, TimeoutError)):
            what = "didn't finish its https handshake" if isinstance(e, ssl.SSLError) else "went quiet or hung up"
            log.info("a caller at %s %s: %s", client_address[0], what, type(e).__name__)
            return
        super().handle_error(request, client_address)


def _figures(body):
    """usage and timings from an answer (a JSON body, or a stream's last data lines). -> dict, maybe empty."""
    out = {}
    text = body.decode("utf-8", "replace")
    stripped = text.strip()
    candidates = [stripped] if stripped.startswith("{") else \
        [l[5:].strip() for l in reversed(text.splitlines()) if l.startswith("data:")]
    for c in candidates:
        if not c.startswith("{"):
            continue
        try:
            d = json.loads(c)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        for k in ("usage", "timings"):
            if k not in out and isinstance(d.get(k), dict):
                out[k] = d[k]
        if len(out) == 2:
            break
    return out


class _Caller:
    """Watches a caller's connection while its call is away (waiting for the engine to start, or with the engine): if
    the caller hangs up, `gone` is set and the engine's connection (once there is one) is closed, so the engine ends
    that call as it would for a caller of its own. Once the answer is complete (its last piece seen), a hang-up is the
    caller's own business and nothing is closed."""

    def __init__(self, sock):
        self.sock = sock
        self.gone = threading.Event()
        self.done = threading.Event()
        self.complete = False  # the engine's answer has all arrived: a hang-up now cuts nothing
        self.conn = None
        self.upstream = None  # the engine's socket, once connected
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._watch, daemon=True, name="caller")
        self.thread.start()

    def attach(self, conn):
        with self.lock:
            self.conn = conn
            if self.gone.is_set():
                self._cut()

    def finish(self):
        self.done.set()

    def _cut(self):
        if self.complete or self.conn is None:
            return
        sock = self.conn.sock or self.upstream  # taken once: the call may close it at the same moment (an answer
        # that ends with the connection: http.client hands its socket to the response, and conn.sock is None)
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _readable(self):
        try:
            p = select.poll()
            p.register(self.sock, select.POLLIN | select.POLLHUP | select.POLLERR)
            return bool(p.poll(100))
        except (AttributeError, OSError, ValueError):  # no poll here: select (sockets under 1024 only)
            try:
                return bool(select.select([self.sock], [], [], 0.1)[0])
            except (OSError, ValueError):
                return False

    def _peek(self):
        """One byte the caller sent, left unread (b"": it hung up). Over https the bytes are TLS's own: peeked on a
        copy of the plain socket (TLS can't peek), where a hang-up reads the same."""
        if not isinstance(self.sock, ssl.SSLSocket):
            return self.sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        with socket.fromfd(self.sock.fileno(), self.sock.family, self.sock.type) as raw:
            return raw.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)

    def _watch(self):
        while not self.done.is_set():
            if not self._readable() or self.done.is_set():
                continue
            try:
                data = self._peek()
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                data = b""
            if data:  # the caller sent more (its next call, a stray byte): peeking can't see past it, so from here
                self._watch_for_close()  # only the end of its stream counts
                return
            with self.lock:
                self.gone.set()
                self._cut()
            return

    def _watch_for_close(self):
        while not self.done.is_set():
            if self._closed_by_caller():
                with self.lock:
                    self.gone.set()
                    self._cut()
                return

    def _closed_by_caller(self):
        """Whether the caller's end of the stream arrived, whatever unread bytes come before it (0.1 s at most)."""
        try:
            if hasattr(select, "POLLRDHUP"):  # Linux
                p = select.poll()
                p.register(self.sock, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
                return bool(p.poll(100))
            if hasattr(select, "kqueue"):  # macOS, BSD: a read event carries EV_EOF once the caller closed
                kq = select.kqueue()
                try:
                    ev = kq.control([select.kevent(self.sock.fileno(), select.KQ_FILTER_READ, select.KQ_EV_ADD)], 1, 0.1)
                finally:
                    kq.close()
                if any(e.flags & select.KQ_EV_EOF for e in ev):
                    return True
        except (OSError, ValueError):
            return False
        time.sleep(0.1)  # unread bytes wake a read event at once: never a busy loop
        return False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    front = None  # the FrontDoor (set by FrontDoor)
    server_version = f"{NAME}/{VERSION}"
    timeout = IDLE_S

    _ticket = None  # a speech call's place on the GPU (given back when the call ends)

    def log_message(self, *a):
        pass

    def send_error(self, code, message=None, explain=None):
        """The standard library's own errors (a request line it can't read, a method nothing here serves) in the
        contract's error shape, like every other error made here: JSON, never its HTML page."""
        self.close_connection = True
        if self.request_version == "HTTP/0.9":  # a line it couldn't read leaves this: an answer still gets its status line
            self.request_version = "HTTP/1.0"
        try:
            self._error(code, message or http.HTTPStatus(code).phrase)
        except OSError:
            pass

    def do_GET(self):
        self.serve()

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_GET

    # --- one call ---

    def serve(self):
        t0 = time.monotonic()
        path = self.path.split("?", 1)[0]
        line = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "client": self.client_address[0], "method": self.command,
                "path": path, "engine": None, "status": None, "wait_ms": 0, "ms": 0, "bytes": 0}
        caller = None
        ticket = None
        try:
            if path == "/gpu" and self.command == "POST" and not self.front.control_allowed(self.client_address[0]):
                self.close_connection = True  # its body is never read
                line["status"] = self._error(403, f"the GPU controls answer only "
                                                  f"{', '.join(self.front.sup.cfg.control_from)} ([server] control_from)")
                return
            body, status = self._body()
            if body is None:
                line["status"] = status
                return
            if self.command in ("GET", "HEAD") and path in ("/", "/status"):
                line["status"] = self._status(path)
                return
            if path == "/gpu":
                line["status"] = self._gpu(body)
                return
            if path.rstrip("/") == contract.PATH:  # (under /v1, but never the LLM's: it answers without any engine)
                line["status"] = self._contract()
                return
            if path in SPEECH:
                caller = _Caller(self.connection)
                self._speech(path, body, line, caller)
                return
            if path == OCR_PATH:
                caller = _Caller(self.connection)
                self._ocr(body, line, caller)
                return
            if path.startswith("/v1/audio/"):  # speech's own family: never passed to the LLM
                line["status"] = self._error(404, f"{path} isn't a path this server serves (speech: "
                                                  f"{', '.join(sorted(SPEECH))})")
                return
            if not path.startswith("/") or "/" + path.split("/")[1] not in LLM_PATHS:  # never starts the LLM for a stray call
                line["status"] = self._error(404, f"{path} isn't a path this server serves")
                return
            name = self.front.llm
            if name is None:
                line["status"] = self._error(404, "this server has no engine with role \"llm\"")
                return
            line["engine"] = name
            e = self.front.sup.engines[name]
            ready = e.state == "ready" and name not in self.front.sup.loading
            path = path.rstrip("/") or "/"  # /v1/models/ is /v1/models
            if path in MODELS and not ready:
                line["status"] = self._models_copy(name)
                return
            quick = path in QUICK or self.command in ("OPTIONS", "HEAD")  # never a reason to start or switch to it
            if quick and not ready:
                why, after = self.front._why(name)
                line["status"] = self._error(503, why, after, state=e.state)
                return
            caller = _Caller(self.connection)
            if path not in MODELS and not quick:
                w0 = time.monotonic()
                ok, why, after, ticket = self.front.admit(name, self._limit(), caller.gone, self._priority(line))
                line["wait_ms"] = round((time.monotonic() - w0) * 1000)
                if not ok:
                    if why is None:  # the caller left while it waited: nothing was sent to the engine
                        line["status"] = 499
                        self.close_connection = True
                        return
                    line["status"] = self._error(503, why, after, state=getattr(why, "state", None) or e.state)
                    return
            # a quick path (and the model list) answers within the engine's health limit: a ready engine that is
            # wedged never holds them for the long upstream limit
            limit = max(e.spec.health_timeout_s * 2, 5.0) if (quick or path in MODELS) else None
            if self.command == "GET" and (path in MODELS or path == "/props"):  # the model named, never its path
                line["status"] = self._named(e, path, limit)
                return
            self._pass(e, path, body, line, caller, limit)
        except OSError:  # the caller hung up, timed out or broke off mid-answer
            line["status"] = 499 if line["status"] in (None, 200) else line["status"]
            self.close_connection = True
        finally:
            if caller is not None:
                caller.finish()
            self.front.release(ticket or self._ticket, whole=line["status"] == 200 and not line.get("cut"))
            self._ticket = None
            line["ms"] = round((time.monotonic() - t0) * 1000)
            self.front.note(line)

    def _body(self):
        """(the request's body, None) — b"" without one — or (None, the status of the error already answered)."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():  # read whole, passed on with its length
            body = bytearray()
            while True:
                size_line = self.rfile.readline(1024).split(b";")[0].strip()
                try:
                    size = int(size_line, 16) if size_line and all(c in b"0123456789abcdefABCDEF" for c in size_line) else -1
                except ValueError:
                    size = -1
                if size < 0:  # not a hex size (a sign, a blank line, junk)
                    self.close_connection = True
                    return None, self._error(400, "a chunked body that isn't well formed")
                if size == 0:
                    while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):  # trailers
                        pass
                    return bytes(body), None
                if len(body) + size > MAX_REQUEST:
                    self.close_connection = True
                    return None, self._error(413, f"a request body over {MAX_REQUEST} bytes is more than this server takes")
                part = self.rfile.read(size)
                if len(part) < size:  # the caller left mid-body: nothing half is passed on
                    self.close_connection = True
                    return None, 499
                body += part
                self.rfile.readline(1024)  # the chunk's line end
        said = (self.headers.get("Content-Length") or "0").strip()
        if not (said.isascii() and said.isdigit()):  # "²" is a digit to Python, not a length
            self.close_connection = True
            return None, self._error(400, f"Content-Length {said!r} isn't a length")
        n = int(said)
        if n > MAX_REQUEST:
            self.close_connection = True
            return None, self._error(413, f"a request body of {n} bytes is more than this server takes ({MAX_REQUEST})")
        body = self.rfile.read(n) if n else b""
        if len(body) < n:  # the caller left mid-body: nothing half is passed on
            self.close_connection = True
            return None, 499
        return body, None

    def _priority(self, line):
        """This call's class: the hub's word (PRIORITY_HEADER) from the owner's control addresses, else the server's
        default; kept in the call log."""
        default = self.front.sup.cfg.default_priority
        said = (self.headers.get(PRIORITY_HEADER) or "").strip().lower()
        out = said if said in PRIORITIES and self.front.control_allowed(self.client_address[0]) else default
        line["priority"] = out
        return out

    def _limit(self):
        default = self.front.sup.cfg.wait_s
        try:
            v = float(self.headers.get(WAIT_HEADER, default))
        except ValueError:
            v = default
        if v != v or v < 0:  # NaN or below 0: the server's own
            v = default
        return min(v, self.front.max_wait())

    # --- answers made here ---

    def _send(self, code, body, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return code

    def _error(self, code, message, retry_after=None, state=None):
        body = json.dumps({"error": {"code": code, "message": message, "type": "unavailable_error" if code == 503
                                     else "invalid_request_error"}}).encode()
        extra = {}
        if retry_after:
            extra["Retry-After"] = str(int(retry_after))
        if state:
            extra[STATE_HEADER] = state
        return self._send(code, body, extra=extra)

    def _models_copy(self, name):
        e = self.front.sup.engines[name]
        try:
            body = self.front.models_file.read_bytes()
            json.loads(body)
        except (OSError, ValueError):
            why, after = self.front._why(name)
            return self._error(503, f"{why}; its model list isn't known yet", after, state=e.state)
        return self._send(200, named_models(body, e.spec.model_name() or name), extra={STATE_HEADER: e.state})

    def _named(self, e, path, limit):
        """GET the model list or /props from the engine and answer it with the model named as the owner named it
        (named_models): read whole (they are small), the engine's own status kept. A whole model list is kept (as the
        engine said it) for when the engine is down."""
        conn = http.client.HTTPConnection("127.0.0.1", e.spec.port, timeout=limit)
        try:
            conn.request("GET", self.path)
            r = conn.getresponse()
            raw, status, ctype = r.read(KEEP_BODY), r.status, r.getheader("Content-Type") or "application/json"
        except (OSError, http.client.HTTPException):
            why, after = self.front._why(e.spec.name)
            return self._error(503, why, after, state=e.state)
        finally:
            conn.close()
        if status == 200 and path in MODELS:
            self._keep_models(raw)
        return self._send(status, named_models(raw, e.spec.model_name() or e.spec.name), ctype=ctype,
                          extra={STATE_HEADER: e.state})

    @staticmethod
    def _queue_words(queue):
        """The GPU queue in plain words, one line per card."""
        out = []
        for card, c in queue.items():
            parts = [f"holding: {', '.join(c['holding']) or 'nothing'}"]
            if c["running"]:
                parts.append("running: " + ", ".join(f"{n} ×{k}" for n, k in c["running"].items()))
            if c["switching"]:
                parts.append(f"switching to {c['switching']}")
            if c["waiting"]:
                parts.append("waiting: " + ", ".join(f"{w['engine']} ({w['waited_s']:g} s)" for w in c["waiting"]))
            if c["pinned"]:
                parts.append(f"pinned to {c['pinned']}")
            out.append(f"<p>GPU {html.escape(card)}: {html.escape(' · '.join(parts))}</p>")
        return "".join(out)

    def _status(self, path):
        sup = self.front.sup
        st = sup.status(sup._gpu_seen)
        st["front"] = {"listen": sup.cfg.listen, "llm": self.front.llm, "https": self.front.https}
        st["gpu_queue"] = self.front.queue.snapshot()
        st["modes"] = self.front.queue.modes()  # the engines with modes (the LLM: lite / fast), and a change waiting
        st["contract"] = contract.load()["contract"]  # absent on an older server: it has no /v1/contract to ask
        if path == "/status":
            return self._send(200, json.dumps(st, indent=1).encode())
        rows = "".join(
            f"<tr><td>{html.escape(n)}</td><td>{html.escape(e['state'])}</td><td>{html.escape(e['reason'] or '')}</td>"
            f"<td>{html.escape(e['device'])}</td><td>{html.escape(e['since'])}</td></tr>" for n, e in st["engines"].items())
        gpu = ", ".join(f"GPU {c}: {v if v is not None else 'unreadable'} MiB free"
                        for c, v in (st.get("gpu_free_mib") or {}).items())
        title = html.escape(f"{NAME} server {VERSION}")
        page = (f"<!doctype html><meta charset=utf-8><title>{title}</title>"
                f"<style>body{{font:15px system-ui;margin:2em}}td,th{{padding:.3em .8em;text-align:left}}</style>"
                f"<h1>{title}</h1><p>{html.escape(st['server']['state'])} · "
                f"RAM {st['ram_free_mib']} MiB available{' · ' + html.escape(gpu) if gpu else ''}</p>"
                f"<table><tr><th>engine</th><th>state</th><th>why</th><th>on</th><th>since</th></tr>{rows}</table>"
                f"{self._queue_words(st['gpu_queue'])}"
                f"<p>JSON: <a href=/status>/status</a></p>").encode()
        return self._send(200, page, ctype="text/html; charset=utf-8")

    def _contract(self):
        """GET /v1/contract: which of the contract's services this server offers now (contract.answer)."""
        if self.command not in ("GET", "HEAD"):
            return self._error(405, f"GET {contract.PATH}")
        sup = self.front.sup
        roles = {e.spec.role for e in sup.engines.values() if e.spec.role}
        return self._send(200, json.dumps(contract.answer(roles, f"{NAME} model server", VERSION)).encode())

    # --- the owner's GPU controls (plan 6 phase 5): see the queue, pin an engine, free one now ---

    def _gpu(self, body):
        """GET /gpu: the GPU queue. POST /gpu {"pin": engine | null}, {"free": engine} (emptied off the card: stopped),
        {"mode": {engine: mode}} (at its next idle moment), {"free_after": seconds} (an idle card emptied after; 0 at
        once, below 0 never) or {"reserve": seconds | true | null} (the GPU kept free for the owner's other work, for a
        while or until let go; null lets it go): only from [server] control_from (the Mac's hub; loopback by default)."""
        q, cfg = self.front.queue, self.front.sup.cfg
        if self.command in ("GET", "HEAD"):
            return self._send(200, json.dumps(q.snapshot(), indent=1).encode())
        if self.command != "POST":
            return self._error(405, "GET the GPU queue, or POST {\"pin\": engine} / {\"free\": engine}")
        if not own_host(self.headers.get("Host") or ""):
            # a page rebound to this address (DNS rebinding) still names its own host: never this machine's
            return self._error(403, "the GPU controls answer only a call to this machine's address or name")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            # a web page can send plain text without asking first; JSON it can't: no page in a browser reaches these
            return self._error(415, "send the control as JSON (Content-Type: application/json)")
        client = self.client_address[0]
        try:
            ask = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            ask = None
        gpu = sorted(q.gpu)
        if not isinstance(ask, dict) or len(ask) != 1 or not ({"pin", "free", "mode", "free_after", "reserve"} & set(ask)):
            return self._error(400, f"send {{\"pin\": engine or null}}, {{\"free\": engine}}, {{\"mode\": "
                                    f"{{engine: mode}}}}, {{\"free_after\": seconds}} or {{\"reserve\": seconds, true or "
                                    f"null}} (GPU engines: {', '.join(gpu)})")
        (what, name), = ask.items()
        if what == "free_after":
            after, why = q.set_free_after(name)
            if after is None:
                return self._error(400, why)
            log.info(f"front door: an idle GPU is emptied after {after:g} s (below 0: never), set by {client}")
            return self._send(200, json.dumps({"free_after_s": after}).encode())
        if what == "reserve":
            until, why = q.reserve(name)
            if why:
                return self._error(400, why)
            log.info(f"front door: the GPU {'let go' if until is None else 'kept free'} by {client}")
            return self._send(200, json.dumps({"reserved_until": until}).encode())
        if what == "mode":
            if not (isinstance(name, dict) and len(name) == 1 and all(isinstance(v, str) for v in name.values())):
                return self._error(400, "send {\"mode\": {engine: mode}}, one engine")
            (engine, mode), = name.items()
            state, why = q.set_mode(engine, mode) if engine in q.gpu else (None, f"{engine!r} isn't a GPU engine here")
            if state is None:
                return self._error(400, why)
            log.info(f"front door: {engine} set to {mode} ({state}) by {client}")
            return self._send(200, json.dumps({"engine": engine, "mode": mode, "when": state}).encode())
        if not (name is None and what == "pin") and (not isinstance(name, str) or name not in q.gpu):
            return self._error(400, f"{name!r} isn't a GPU engine here (GPU engines: {', '.join(gpu)})")
        if what == "pin":
            pinned, why = q.pin(name)
            if pinned is None:
                return self._error(409, why)
            log.info(f"front door: GPU {'pinned to ' + name if name else 'unpinned'} by {client}")
            return self._send(200, json.dumps({"pinned": pinned}).encode())
        ok, why = q.free_now(name)
        if not ok:
            return self._error(409, why)
        log.info(f"front door: {name} freed its GPU memory, asked by {client}")
        return self._send(200, json.dumps({"freed": name}).encode())

    # --- reading a page (plan 6 phase 6): the engine with role "ocr", a model worker on the CPU ---

    def _ocr(self, body, line, caller):
        sup = self.front.sup
        name = sup.cfg.role("ocr")
        if name is None:
            line["status"] = self._error(404, "this server has no engine with role \"ocr\"")
            return
        line["engine"] = name
        if self.command != "POST":
            line["status"] = self._error(405, f"POST to {OCR_PATH}")
            return
        try:
            ask = json.loads(body or b"{}")
            data = base64.b64decode(ask.get("image") or "", validate=True)
            image = images.decode(data)
        except (ValueError, AttributeError, TypeError, RecursionError) as err:
            line["status"] = self._error(400, f"send {{\"image\": base64 of a PNG or JPEG}} ({err})")
            return
        w0 = time.monotonic()
        ok, why, after, ticket = self.front.admit(name, self._limit(), caller.gone, self._priority(line))
        line["wait_ms"] = round((time.monotonic() - w0) * 1000)
        if not ok:
            line["status"] = 499 if why is None else self._error(
                503, why, after, state=getattr(why, "state", None) or sup.engines[name].state)
            return
        e = sup.engines[name]
        try:
            page, _ = e.worker.call("read", {"route": None}, [protocol.image(image)], should_cancel=caller.gone.is_set)
        except Exception as err:  # the worker said why (a WorkerError), or it went
            line["status"] = 499 if caller.gone.is_set() else self._error(
                503, f"{name} couldn't read the page ({type(err).__name__}: {err})", 2, state=e.state)
            return
        finally:
            self.front.release(ticket)
        line["status"] = self._send(200, json.dumps(page_text(page), ensure_ascii=False).encode())

    # --- speech (plan 6 phase 4): done here, on the engines with role "asr" and "tts" ---

    def _speech(self, path, body, line, caller):
        sup, role = self.front.sup, SPEECH[path]
        name = sup.cfg.role(role)
        if name is None:
            line["status"] = self._error(404, f"this server has no engine with role \"{role}\"")
            return
        line["engine"] = name
        if path == "/v1/audio/voices":  # the voices that can be read: no engine needed
            if self.command != "GET":
                line["status"] = self._error(405, "GET the voice list")
                return
            names = speech.ReadAloud(0, sup.cfg.voices_dir).names()
            line["status"] = self._send(200, json.dumps({"voices": names}).encode())
            return
        if self.command != "POST":
            line["status"] = self._error(405, f"POST to {path}")
            return
        e = sup.engines[name]
        try:
            ask = self._speech_request(path, body)  # every value checked before an engine is started for it
            if path == "/v1/audio/speech":
                speech.ReadAloud(e.spec.port, sup.cfg.voices_dir).check(ask["voice"])
        except speech.SpeechError as err:  # an unknown voice
            line["status"] = self._error(err.status, str(err))
            return
        except (ValueError, TypeError) as err:
            line["status"] = self._error(400, str(err))
            return
        except Exception as err:  # a request that can't even be read (deep nesting, an odd form part): still a 400
            line["status"] = self._error(400, f"the request can't be read ({type(err).__name__})")
            return
        w0 = time.monotonic()
        ok, why, after, self._ticket = self.front.admit(name, self._limit(), caller.gone, self._priority(line))
        line["wait_ms"] = round((time.monotonic() - w0) * 1000)
        if not ok:
            if why is None:
                line["status"] = 499
                self.close_connection = True
                return
            line["status"] = self._error(503, why, after, state=getattr(why, "state", None) or e.state)
            return
        self._streaming = None
        try:
            if path == "/v1/audio/transcriptions":
                self._transcribe(e, ask, line, caller)
            else:
                self._speak(e, ask, line, caller)
        except speech.SpeechError as err:
            self._speech_failed(line, err.status, str(err), err.retry_after, e, caller)
        except (OSError, http.client.HTTPException) as err:
            self._speech_failed(line, 503, f"{name} isn't answering ({err}); it may have just stopped", 2, e, caller)
        except Exception as err:  # a surprise is answered (500 with what happened), never a dropped connection
            log.error(f"front door: {path}: {type(err).__name__}: {err}")
            self._speech_failed(line, 500, f"the server failed on this call ({type(err).__name__}: {err})", None, e,
                                caller)

    def _speech_failed(self, line, status, message, retry_after, e, caller):
        if caller.gone.is_set():
            line["status"] = 499
            self.close_connection = True
        elif self._streaming is None:  # nothing sent yet: an honest answer
            line["status"] = self._error(status, message, retry_after, state=e.state if status == 503 else None)
        else:  # a stream already going: dictation says so in it; sound just ends short
            if self._streaming == "events":
                self._stream_write(b"data: " + json.dumps({"type": "error", "error": {"code": status, "message": message}}
                                                           ).encode() + b"\n\n")
                self._stream_end()
            else:
                self.close_connection = True
            line["cut"] = True  # it ended short: the GPU queue learns nothing from it

    def _speech_request(self, path, body):
        """The call's settings, each value checked (ValueError with the reason): speech.parse_request."""
        return speech.parse_request(path, body, self.headers.get("Content-Type") or "")

    # a stream made here: chunked to an HTTP/1.1 caller, a body that ends with the connection to an HTTP/1.0 one

    def _stream_start(self, ctype, extra=None, kind="sound"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if self.request_version != "HTTP/1.1":
            self._framing = "close"
            self.close_connection = True
            self.send_header("Connection", "close")
        else:
            self._framing = "chunked"
            self.send_header("Transfer-Encoding", "chunked")
            if self.close_connection:
                self.send_header("Connection", "close")
        self.end_headers()
        self._streaming = kind

    def _stream_write(self, data):
        if not data:
            return
        if self._framing == "chunked":
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        else:
            self.wfile.write(data)
        self.wfile.flush()

    def _stream_end(self):
        if self._framing == "chunked":
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    def _transcribe(self, e, ask, line, caller):
        stream, sent = ask["stream"], {"text": ""}

        def start():  # the engine has said yes: a streamed answer starts now (an error before it is answered plainly)
            if stream:
                self._stream_start("text/event-stream", kind="events")
                line["status"] = 200

        def partial(text):
            if text.startswith(sent["text"]) and len(text) > len(sent["text"]):
                delta, sent["text"] = text[len(sent["text"]):], text
                self._stream_write(b"data: " + json.dumps({"type": "transcript.text.delta", "delta": delta},
                                                           ensure_ascii=False).encode() + b"\n\n")

        out = speech.transcribe(e.spec.port, ask["file"], language=ask["language"], context=ask["context"],
                                prefix=ask["prefix"], strict=ask["strict"], max_tokens=ask["max_tokens"],
                                on_partial=partial if stream else None, on_start=start,
                                timeout=self.front.sup.cfg.upstream_idle_s, hook=caller.attach)
        caller.complete = True
        line.update(seconds=out["seconds"], tokens=out["tokens"], language=out["language"])
        if stream:
            self._stream_write(b"data: " + json.dumps({"type": "transcript.text.done", **out}, ensure_ascii=False
                                                       ).encode() + b"\n\n")
            self._stream_end()
        elif ask["response_format"] == "text":
            line["status"] = self._send(200, out["text"].encode(), ctype="text/plain; charset=utf-8")
        else:
            line["status"] = self._send(200, json.dumps(out, ensure_ascii=False).encode())

    def _speak(self, e, ask, line, caller):
        voices = speech.ReadAloud(e.spec.port, self.front.sup.cfg.voices_dir, min(self.front.sup.cfg.upstream_idle_s, speech.READ_STALL_S),
                                  model=" ".join(e.spec.cmd), gone=caller.gone)
        wav = ask["response_format"] == "wav"
        held = bytearray()  # an odd byte carried to the next piece: every piece is whole 16-bit samples

        def write(chunk):
            if self._streaming is None:  # the answer starts with the first sound: an error before it can be said
                self._stream_start("audio/wav" if wav else "audio/pcm", {contract.header("sample_rate"): str(speech.SAMPLE_RATE),
                                                                         contract.header("sample_format"): "s16le"})
                line["status"] = 200
                if wav:
                    self._stream_write(speech.wav_stream_header())
            held.extend(chunk)
            whole = len(held) - len(held) % 2
            if whole:
                self._stream_write(bytes(held[:whole]))
                del held[:whole]

        n = voices.speak(ask["input"], ask["voice"], persona=ask["persona"], mood=ask["mood"], seed=ask["seed"],
                         write=write, hook=caller.attach, sampling=ask.get("sampling"))
        caller.complete = True
        if self._streaming is None:
            raise speech.SpeechError(502, "read-aloud's engine sent no sound")
        self._stream_end()
        line.update(bytes=n, voice=ask["voice"], audio_s=round(n / 2 / speech.SAMPLE_RATE, 2))

    # --- passing a call to the engine ---

    def _pass(self, e, path, body, line, caller, limit=None):
        front = self.front
        conn = http.client.HTTPConnection("127.0.0.1", e.spec.port, timeout=limit or front.sup.cfg.upstream_idle_s)
        caller.attach(conn)
        try:
            if caller.gone.is_set():
                line["status"] = 499
                self.close_connection = True
                return
            try:
                conn.connect()  # the engine's socket exists from here: a hang-up from now on can cut it
                caller.upstream = conn.sock
                if caller.gone.is_set():
                    line["status"] = 499
                    self.close_connection = True
                    return
                conn.putrequest(self.command, self.path, skip_accept_encoding=True)
                for k, v in self.headers.items():  # repeated headers stay repeated
                    if k.lower() not in HOP and k.lower() != WAIT_HEADER.lower():
                        conn.putheader(k, v)
                if body or self.command in ("POST", "PUT", "PATCH"):
                    conn.putheader("Content-Length", str(len(body)))
                conn.endheaders(body or None)
                r = conn.getresponse()
            except (ValueError, http.client.InvalidURL) as err:  # a path or header value that can't be passed on
                line["status"] = self._error(400, f"the request can't be passed on as it came: {err}")
                self.close_connection = True
                return
            except (OSError, http.client.HTTPException) as err:
                if caller.gone.is_set():
                    line["status"] = 499
                    self.close_connection = True
                    return
                # no answer at all (it just crashed, before the watch saw it): say so honestly, briefly
                line["status"] = self._error(503, f"{e.spec.name} isn't answering ({err}); it may have just stopped",
                                             2, state=e.state)
                return
            self._relay(r, path, line, caller)
        finally:
            caller.finish()
            conn.close()

    def _relay(self, r, path, line, caller):
        line["status"] = r.status
        self.send_response_only(r.status)  # the engine's own Server and Date come with its headers
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        if self.command == "HEAD" or r.status in (204, 304) or 100 <= r.status < 200:  # headers only
            said = r.getheader("Content-Length")
            if said is not None:
                self.send_header("Content-Length", said)
            self.end_headers()
            caller.complete = True
            return
        sized = r.length is not None and not r.chunked
        if sized:
            framing, expected = "sized", r.length
            self.send_header("Content-Length", str(r.length))
        elif self.request_version != "HTTP/1.1":  # an HTTP/1.0 caller can't take chunks: the body ends with the line
            framing, expected = "close", None
            self.close_connection = True
            self.send_header("Connection", "close")
        else:
            framing, expected = "chunked", None
            self.send_header("Transfer-Encoding", "chunked")
        if self.close_connection and framing != "close":  # the caller asked to close after this answer
            self.send_header("Connection", "close")
        self.end_headers()
        kept, n, broke = bytearray(), 0, False
        while True:
            try:
                chunk = r.read(65536) if framing == "sized" else r.read1(65536)
            except (OSError, http.client.HTTPException):
                broke = True  # the engine broke off mid-answer: so does this answer
                break
            if not chunk:
                broke = framing == "sized" and n < expected  # it promised more than it sent
                break
            n += len(chunk)
            if (chunk.startswith(b"data: [DONE]") or b"\ndata: [DONE]" in chunk  # the line, not words in a text
                    or b'"stop":true' in chunk or b'"stop": true' in chunk):  # llama's own streams end with "stop" (a key:
                # inside a text its quotes are escaped)
                caller.complete = True  # the stream's last piece is here: a hang-up now cuts nothing
            if framing == "chunked":
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            else:
                self.wfile.write(chunk)
            self.wfile.flush()
            if framing == "sized" and len(kept) < KEEP_BODY:
                kept += chunk
            elif framing != "sized":
                kept += chunk
                if len(kept) > TAIL:
                    del kept[:len(kept) - TAIL]
        if broke:
            self.close_connection = True  # the caller sees the answer end short, never waits for the rest
            line["cut"] = True  # in the call log too; and the GPU queue learns nothing from it
        elif framing == "chunked":
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        caller.complete = caller.complete or not broke
        line["bytes"] = n
        line.update(_figures(bytes(kept)))
        if caller.gone.is_set() and broke:
            line["status"] = 499
        if r.status == 200 and path in MODELS and not broke and n == len(kept):
            self._keep_models(bytes(kept))

    def _keep_models(self, body):
        keep_models(self.front.models_file, body)
