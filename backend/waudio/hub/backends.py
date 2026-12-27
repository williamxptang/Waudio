"""Where the hub's calls go. Each backend answers the services it can, the same way:

    forward(path, raw, sink, gone, line) -> {tokens_in, tokens_out}   the LLM (Wbridge only): the call's own bytes, the answer
                                                                      streamed into sink as it comes
    transcribe(ask, on_partial, gone) -> {text, language, raw, capped, looped}
    speak(ask, sink, gone) -> seconds of sound   16-bit 24 kHz mono, streamed into sink
    ocr(ask, gone) -> {text, blocks}
    probe() -> (reachable, ready, detail)   cheap: never a real inference, never a paid call
    describe() -> its catalog entry

sink: start(status, content_type) once, then write(bytes); sink.started tells the router the answer has begun (no
fallback after that). gone: an Event set when the caller has hung up (the backend stops its work). A failure is a
HubError (errors.py).

    ModelServer       the model server, on its own machine (its front door): never sent a key, a caller's token or any header but its own
    Wbridge    the LLM bridge on this Mac: every LLM call goes there as it came (its key from this Mac's keychain)
    Mac        Waudio's own models in this process, through the app's adapter (MacAdapter below)
"""
import base64, hashlib, http.client, io, ipaddress, json, logging, re, select, socket, ssl, threading, time, wave
from urllib.parse import urlsplit

import numpy as np

from .. import NAME, VERSION, platforms as osd
from ..budget import NoRoom
from ..engine.asr_text import KEYBOARD_LANGUAGES
from ..engine import images
from ..engine.ocr import page_text
from .callers import CALL_CLASS
from . import server_contract
from .errors import HubError, from_status
from .settings import server_label

log = logging.getLogger("waudio")
LANGUAGES = sorted(set(KEYBOARD_LANGUAGES.values()))  # what dictation can be told to write (Qwen3-ASR's)
# the model server's header names, from the hub's copy of its contract (server_contract.json), never its code
WAIT_HEADER = server_contract.header("wait")  # the longest a call waits there for its engine
PRIORITY_HEADER = server_contract.header("priority")  # the call's class, from its caller (callers.CALL_CLASS; the
# server trusts it from the owner's control addresses only)
STATE_HEADER = server_contract.header("state")  # what the model server's engine is doing, on its own answers
# ("reserved": the owner keeps its GPU free)
TAIL = 64 * 1024  # the end of a streamed answer kept to find its usage
SAMPLE_RATE = 24000  # the sound the hub hands out: 16-bit, 24 kHz, mono (as the model server's read-aloud)
ASR_RATE = 16000


class Backend:
    name = ""
    services = set()
    probe_sees_login = True  # its probe would fail on a key or login it refuses (False: only a call can tell)

    def describe(self):
        return {"name": self.name, "services": sorted(self.services), "streaming": True}

    def probe(self):
        return True, True, ""

    def transcribe(self, ask, on_partial, gone):
        raise HubError("missing", f"{self.name} doesn't do dictation")

    def speak(self, ask, sink, gone):
        raise HubError("missing", f"{self.name} doesn't read aloud")

    def ocr(self, ask, gone):
        raise HubError("missing", f"{self.name} doesn't read pages")


# --- talking HTTP to a backend ---

class CertificateMismatch(OSError):
    """The server's certificate isn't the one the owner trusted (seen: its SHA-256, or None)."""

    def __init__(self, seen):
        super().__init__("not the trusted certificate")
        self.seen = seen


def _untrusting_context():
    """TLS for a server that made its own certificate: no authority to ask, so its certificate is checked by its
    SHA-256 against the one the owner trusted (_Pinned), never by name or issuer."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class _Pinned(http.client.HTTPSConnection):
    """https to the model server: its certificate's SHA-256 must be the one trusted, checked right after the handshake,
    before a single byte of the call is sent."""

    def __init__(self, host, port, pin, timeout):
        super().__init__(host, port, timeout=timeout, context=_untrusting_context())
        self.pin = pin

    def connect(self):
        super().connect()
        der = self.sock.getpeercert(binary_form=True)
        seen = hashlib.sha256(der).hexdigest() if der else None
        if seen != self.pin:
            self.sock.close()
            self.sock = None
            raise CertificateMismatch(seen)


def fingerprint_of(host, port, timeout=6.0):
    """The SHA-256 of the certificate a server at host:port shows (the handshake only: nothing is sent), or OSError."""
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with _untrusting_context().wrap_socket(raw, server_hostname=None) as s:
            der = s.getpeercert(binary_form=True)
    if not der:
        raise ssl.SSLError("no certificate")
    return hashlib.sha256(der).hexdigest()


SLOW_LINK_S = 12.0  # each step of asking the model server how it is: over a slow link an answer can take 3 to 8 s
#                   though the server is well
CONNECT_S = 4.0  # with a second address: how long the first may take to connect before the next is tried
LOOKUP_S = 2.0  # with a second address: how long a name may take to look up (a .local name away from home takes 5 s
#                 to fail, and no connect timeout covers a lookup); on the home network it takes milliseconds
IDLE_S = 15.0  # a connection kept open after a call is used for the next one only within this long (by the wall clock:
#               after the Mac slept, or moved to another network, its way may be gone without a word)
IDLE_MOST = 4  # at most this many kept open (calls at the same time each have their own)
STALE = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, ssl.SSLEOFError)  # a send to a closed one


def _lookup(host, port, within):
    """host's addresses (getaddrinfo) within seconds, else OSError; a lookup still going is left to end by itself."""
    try:
        ipaddress.ip_address(host)
        return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)  # (a number: nothing to look up)
    except ValueError:
        pass
    got, done = [], threading.Event()

    def look():
        try:
            got.append(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as e:
            got.append(e)
        done.set()
    threading.Thread(target=look, daemon=True).start()
    if not done.wait(within):
        raise socket.timeout(f"looking up the address took over {within:g}s")
    if isinstance(got[0], Exception):
        raise got[0]
    return got[0]


def _socket_to(infos, timeout):
    """A connected socket to the first of infos (getaddrinfo's) that takes one, else the last failure."""
    failed = OSError("no address")
    for family, kind, proto, _, addr in infos:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(addr)
            return sock
        except OSError as e:
            sock.close()
            failed = e
    raise failed


class _Http:
    def __init__(self, url, timeout, who="the backend", pin=None, also=()):
        """pin: for a server with its own certificate (the model server), the SHA-256 the owner trusted ("" none yet:
        nothing is sent); None: an ordinary https server, checked the usual way (a provider).
        also: the same server's other addresses (the model server away from home: [hub] server_away), tried in order
        when one can't be connected to; a call is sent to one only once it is connected there (never twice)."""
        self.who = who  # named in a failure the caller reads (never its address)
        self.places = [self._place(u) for u in [url, *[a for a in also if a]]]
        self.at = 0  # the address the last connection was made to (calls try it first)
        self.connected = False  # any connection made yet (else where() can't say)
        self.timeout = timeout
        self.pin = pin
        self.idle = []  # (connection, its address's index, when) kept open after a call read to its end
        self.idle_lock = threading.Lock()

    @staticmethod
    def _place(url):
        u = urlsplit(url)
        return u.scheme == "https", u.hostname, u.port or (443 if u.scheme == "https" else 80), u.path.rstrip("/")

    https = property(lambda self: self.places[self.at][0])
    host = property(lambda self: self.places[self.at][1])
    port = property(lambda self: self.places[self.at][2])
    base = property(lambda self: self.places[self.at][3])

    def _kept(self, i):
        """A connection kept open to address i, not too old and not closed at the server's end (-> it, else None); the
        others close."""
        now, found, drop = time.time(), None, []
        with self.idle_lock:
            for entry in list(self.idle):
                conn, at, when = entry
                if now - when > IDLE_S:
                    self.idle.remove(entry); drop.append(conn)
                elif found is None and at == i:
                    self.idle.remove(entry); found = conn
        for conn in drop:
            conn.close()
        if found is not None:
            try:  # readable while idle: the server closed it (or sent what nobody asked for), so it is never sent a call
                if found.sock is None or select.select([found.sock], [], [], 0)[0]:
                    raise OSError("closed while idle")
            except (OSError, ValueError):
                found.close()
                return None
        return found

    def _keep(self, conn):
        with self.idle_lock:
            self.idle.append((conn, conn._hub_at, time.time()))
            extra = self.idle[:-IDLE_MOST]
            del self.idle[:-IDLE_MOST]
        for c, _, _ in extra:
            c.close()

    def _connect(self, timeout, home_first, reuse=True):
        """A connection to the first address that takes one (the one last used first, or home first; one kept open
        from an earlier call before a new one), nothing sent yet; else the failure of the most telling address (a
        certificate that isn't the trusted one first)."""
        at = self.at  # read once: another thread may move it meanwhile
        order = list(range(len(self.places))) if home_first else [at] + [i for i in range(len(self.places)) if i != at]
        failed = []
        for i in order:
            reach = min(CONNECT_S, timeout) if i != order[-1] else timeout  # (the last has none after it to try: all of it)
            conn = self._kept(i) if reuse else None
            if conn is not None:
                conn.sock.settimeout(timeout)
                conn._hub_reused = True
                self.at, self.connected = i, True
                return conn, None
            https, host, port, _ = self.places[i]
            if https and self.pin is not None:
                if not self.pin:
                    raise HubError("refused", f"{self.who} isn't trusted yet: Settings → Hub → Model server → Test, then Trust")
                conn = _Pinned(host, port, self.pin, reach)
            else:
                conn = (http.client.HTTPSConnection if https else http.client.HTTPConnection)(host, port, timeout=reach)
            try:
                if len(self.places) > 1:  # (its name looked up within LOOKUP_S, not the system's 5 s away from home)
                    infos = _lookup(host, port, min(LOOKUP_S, reach) if i != order[-1] else reach)
                    conn._create_connection = lambda address, t=None, source=None, infos=infos: _socket_to(infos, t)
                conn.connect()
                conn.sock.settimeout(timeout)
            except (OSError, http.client.HTTPException) as e:
                conn.close()
                failed.append(e)
                continue
            self.at, self.connected = i, True
            conn._hub_base = self.places[i][3]  # its own address's path, whatever another thread chose since
            conn._hub_at, conn._hub_reused = i, False
            return conn, None
        return None, next((e for e in failed if isinstance(e, CertificateMismatch)), failed[0])

    def where(self):
        """"home" (its first address) or "away" (another), as the last connection went; None before any."""
        return None if not self.connected else "home" if self.at == 0 else "away"

    def open(self, method, path, body=None, headers=None, gone=None, timeout=None, home_first=False):
        """-> (conn, response). A hang-up (gone) closes the connection, which ends the backend's work. home_first: try
        the first address first (a health check: a way home is taken again as soon as it answers)."""
        reuse = True
        while True:
            conn, r, retry = self._send(method, path, body, headers, gone, timeout or self.timeout, home_first, reuse)
            if not retry:
                return conn, r
            reuse = False  # a connection kept open had been closed at the other end: once more, on a new one

    def _send(self, method, path, body, headers, gone, timeout, home_first, reuse):
        conn, failed = self._connect(timeout, home_first, reuse)
        if failed is not None:
            conn = None
        reused = conn is not None and conn._hub_reused
        sent = False  # the whole call went out (from then on it may be running there: never sent again)
        watcher = None
        if gone is not None and conn is not None:
            done = threading.Event()

            def watch():
                while not done.is_set():
                    if gone.wait(0.1) and not done.is_set():
                        try:
                            conn.sock and conn.sock.shutdown(2)
                        except OSError:
                            pass
                        return

            watcher = done
            threading.Thread(target=watch, daemon=True).start()
        try:
            if failed is not None:
                raise failed
            conn.request(method, conn._hub_base + path, body, headers or {})
            sent = True
            r = conn.getresponse()
        except (OSError, http.client.HTTPException, ValueError) as e:
            if conn is not None:
                conn.close()
            if watcher is not None:
                watcher.set()
            if isinstance(e, ValueError):  # a header value http.client won't send (a key with a line break): never in the words
                raise HubError("refused", f"{self.who}'s key can't be sent: it isn't one line of plain characters") from None
            if gone is not None and gone.is_set():  # the caller left: not this backend's failure
                raise HubError("broken", "the caller left") from None
            if reused and not sent and isinstance(e, STALE):  # closed at its end while kept: the call never got there
                return None, None, True
            if isinstance(e, CertificateMismatch):
                raise HubError("refused", f"{self.who}'s certificate isn't the one you trusted (if it was installed "
                                          "again, test it in Settings → Hub → Model server and trust the new one)") from None
            if isinstance(e, ssl.SSLError):
                raise HubError("down", f"{self.who} didn't answer in https (its release may be older)") from None
            if isinstance(e, ConnectionRefusedError):
                raise HubError("down", f"{self.who} refused the connection: its server isn't running") from None
            raise HubError("down", f"{self.who} didn't answer: it may be off, asleep or off the network") from None
        r._hub_done, r._hub_gone, r._hub_http = watcher, gone, self
        return conn, r, False

    @staticmethod
    def close(conn, r):
        """The call is over: its connection is kept open for the next call if it answered 200 and that was read to the
        end (and the server keeps it, and the caller didn't leave), else closed."""
        if getattr(r, "_hub_done", None) is not None:
            r._hub_done.set()
        owner, gone = getattr(r, "_hub_http", None), getattr(r, "_hub_gone", None)
        if (owner is not None and r.status == 200 and r.isclosed() and not r.will_close and conn.sock is not None
                and not (gone is not None and gone.is_set())):
            owner._keep(conn)
        else:
            conn.close()


def _failure(r, who):
    """A non-200 answer -> its HubError, with the backend's own message."""
    try:
        text = r.read(4000).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException):
        text = ""
    try:
        err = json.loads(text).get("error", {})
        msg = err.get("message") if isinstance(err, dict) else err
    except (ValueError, AttributeError):
        err, msg = None, None
    after = r.getheader("Retry-After")
    after = float(after) if after and after.isascii() and after.replace(".", "", 1).isdigit() else None
    if r.status == 503 and (r.getheader(STATE_HEADER) or "").lower() == "reserved":
        return HubError("reserved", f"{who}: {msg or text[:300] or r.reason}", after)
    return from_status(r.status, f"{who}: {msg or text[:300] or r.reason}", after)


def _said(out, who):
    """A dictation answer the hub can hand on ({text: str, ...}), else HubError("fatal"): an unusable answer."""
    if not (isinstance(out, dict) and isinstance(out.get("text"), str)):
        raise HubError("fatal", f"{who} came back in a shape the hub doesn't take")
    return out


def usage_of(tail):
    """{tokens_in, tokens_out} from an OpenAI-style answer's end (a JSON body, or the last SSE event with usage)."""
    text = tail.decode("utf-8", "replace")
    found = None
    try:
        whole = json.loads(text)
        found = whole.get("usage") if isinstance(whole, dict) else None
    except (ValueError, RecursionError):
        for line in reversed(text.splitlines()):
            if line.startswith("data: ") and '"usage"' in line:
                try:
                    ev = json.loads(line[6:])
                    found = ev.get("usage") if isinstance(ev, dict) else None
                except (ValueError, RecursionError):
                    pass
                if found:
                    break
    found = found if isinstance(found, dict) else {}

    def count(k):
        v = found.get(k)
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0

    return {"tokens_in": count("prompt_tokens"), "tokens_out": count("completion_tokens")}


# --- the model server ---

class ModelServer(Backend):
    name = "server"
    services = {"asr", "tts", "ocr"}  # its LLM is the owner's to run (Settings → Model → LLM), not the hub's to route

    def __init__(self, url, timeout_s=120.0, wait_s=60.0, shown=None, pin="", also=()):
        """pin: its certificate's SHA-256 as the owner trusted it ([hub] server_cert_sha256); http (this Mac only) none.
        shown: its name until it gives its own (settings.server_label: from its address)."""
        self.url, self.shown = url, shown or server_label(url)
        self.http = _Http(url, timeout_s, self.shown, pin=pin, also=also)  # also: its away address ([hub] server_away)
        self.wait_s = wait_s
        self.version = None  # its server's version, from its status (the catalog shows it)
        self.models = {}  # service -> {engine, state} on the model server, from its status
        self.untrusted = False  # its last probe was refused: its certificate isn't (or no longer) the trusted one

    def _headers(self):  # nothing else, ever (never a key or a caller's token)
        return {"Content-Type": "application/json", WAIT_HEADER: f"{self.wait_s:g}", PRIORITY_HEADER: CALL_CLASS.get()}

    def _post(self, path, body, gone):
        conn, r = self.http.open("POST", path, json.dumps(body).encode(), self._headers(), gone)
        if r.status != 200:
            try:
                raise _failure(r, self.shown)
            finally:
                _Http.close(conn, r)
        return conn, r

    def probe(self):
        try:
            conn, r = self.http.open("GET", "/status", timeout=SLOW_LINK_S, home_first=True)
            try:
                st = json.loads(r.read(1 << 20)) if r.status == 200 else None
            finally:
                _Http.close(conn, r)
        except HubError as e:  # refused (not trusted, another certificate): it is there, the owner must look
            self.untrusted = e.kind == "refused"
            return self.untrusted, False, str(e)
        except ValueError as e:
            return False, False, str(e)
        self.untrusted = False
        if not st:
            return True, False, "its status didn't read"
        server = st.get("server") if isinstance(st.get("server"), dict) else {}
        self.version = server.get("version")
        if isinstance(server.get("host"), str):  # the name it gives itself: the pages and messages use it from now on
            self.shown = self.http.who = server_label(self.url, server["host"])
        engines = st.get("engines") if isinstance(st.get("engines"), dict) else {}
        self.models = {e["role"]: {"engine": n, "state": e.get("state"), "model": e.get("model") or ""} for n, e in engines.items()
                       if isinstance(e, dict) and e.get("role")}  # what answers each service there (the catalog)
        down = [n for n, e in engines.items() if not isinstance(e, dict) or e.get("state") in ("failed", "refused")]
        return True, not down, (f"{', '.join(down)} not working" if down else f"server {self.version}")

    def describe(self):
        return {**super().describe(), "streaming": True, "languages": LANGUAGES, "version": self.version,
                "models": self.models}

    def transcribe(self, ask, on_partial, gone):
        body = {"audio": base64.b64encode(ask["file"]).decode(), "stream": on_partial is not None,
                **{k: ask[k] for k in ("language", "context", "prefix", "strict", "max_tokens") if ask.get(k)}}
        conn, r = self._post("/v1/audio/transcriptions", body, gone)
        heard = False  # a word already handed on: from then on, no other backend
        try:
            if on_partial is None:
                return _said(json.loads(r.read()), f"{self.shown}'s dictation")
            done = None
            for raw in r:  # server-sent events, one per line
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                if not isinstance(ev, dict):
                    raise HubError("broken" if heard else "fatal", f"{self.shown}'s dictation sent an event the hub doesn't take")
                if ev.get("type") == "transcript.text.delta":
                    heard = True
                    on_partial(ev.get("delta", ""))
                elif ev.get("type") == "transcript.text.done":
                    done = ev
                elif ev.get("type") == "error":
                    e = ev.get("error") if isinstance(ev.get("error"), dict) else {}
                    raise HubError("broken" if heard else "fatal", f"{self.shown}: {e.get('message', 'dictation failed')}")
            if done is None:
                raise HubError("broken" if heard else "fatal", f"{self.shown}'s dictation ended without its last event")
            return _said({k: v for k, v in done.items() if k != "type"}, f"{self.shown}'s dictation")
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise HubError("broken" if heard else "fatal", f"{self.shown}'s dictation: {type(e).__name__}") from None
        finally:
            _Http.close(conn, r)

    def speak(self, ask, sink, gone):
        body = {k: ask[k] for k in ("input", "voice", "persona", "mood", "seed", "temperature", "top_p", "top_k")
                if ask.get(k) not in (None, "")}
        conn, r = self._post("/v1/audio/speech", {**body, "response_format": "pcm"}, gone)
        try:
            try:  # the answer is taken only once its first sound is here: one that breaks off before can fall back
                chunk = r.read1(65536)
            except (OSError, http.client.HTTPException) as e:
                if gone is not None and gone.is_set():
                    raise HubError("broken", "the caller left") from None
                raise HubError("down", f"{self.shown}'s sound broke off before it began ({type(e).__name__})") from None
            if not chunk:
                raise HubError("down", f"{self.shown} answered with no sound at all")
            n = 0
            sink.start(200, "audio/pcm")
            while chunk:
                n += len(chunk)
                sink.write(chunk)
                if gone is not None and gone.is_set():
                    raise HubError("broken", "the caller left")
                chunk = r.read1(65536)
            return round(n / 2 / SAMPLE_RATE, 2)
        except (OSError, http.client.HTTPException) as e:
            raise HubError("broken", f"{self.shown}'s sound broke off ({type(e).__name__})") from None
        finally:
            _Http.close(conn, r)

    def ocr(self, ask, gone):
        conn, r = self._post(server_contract.OCR_PATH, {"image": base64.b64encode(ask["image"]).decode()}, gone)
        try:
            out = json.loads(r.read())
            if not (isinstance(out, dict) and isinstance(out.get("text"), str) and isinstance(out.get("blocks"), list)):
                raise HubError("fatal", f"{self.shown}'s page reading came back in a shape the hub doesn't take")
            return out
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise HubError("fatal", f"{self.shown}'s page reading: {type(e).__name__}") from None
        finally:
            _Http.close(conn, r)


# --- Wbridge: the LLM ---

WBRIDGE_SILENT_S = 600.0  # Wbridge holds a call's headers until its backend's first byte, and its calls run 300 s and more
KEY_FOR_S = 60.0  # Wbridge's key is read from the keychain again after this long (a new key counts within a minute)


class Wbridge(Backend):
    """Wbridge, the LLM bridge on this Mac: the one backend of every LLM call. The caller's request goes on as it came (its
    bytes, its "model": a Wbridge profile), with Wbridge's key from this Mac's keychain (the name "wbridge"); the answer
    streams back as it comes. Nothing answering is "Wbridge isn't running"."""
    name = "wbridge"
    services = {"llm"}
    shown = "Wbridge"
    down_is_quiet = True  # off, or stopped by the owner: its own page says it, and a program that asks is told

    def __init__(self, url, timeout_s=120.0, secret=None):
        self.url = url
        self.http = _Http(url, max(timeout_s, WBRIDGE_SILENT_S), self.shown)
        self._key = None  # (when read, the key)
        self._refreshing = False
        self._saves = 0  # keys saved or removed through the app: a read begun before one never undoes it
        self._noted_no_key = False  # the probe has said "no key" once: no more probes until one is saved
        self.secret = secret or getattr(osd, "secret", lambda n: None)

    @property
    def attend_when_not_ready(self):
        """Not ready is on the owner's list ("wbridge-refused") only while a key is saved: one Wbridge refuses. No key is
        nothing to fix: only a program asking the LLM through the hub needs it, and that program is told."""
        return bool(self._key and self._key[1])

    def key_saved(self):
        """Is a key saved? What the hub already holds: never a keychain read on the caller's thread (a page's poll), a
        stale value is read again in the background. False until the first read is back."""
        now = time.monotonic()
        if (self._key is None or now - self._key[0] > KEY_FOR_S) and not self._refreshing:
            self._refreshing = True
            saves = self._saves

            def read():
                try:
                    value = self.secret("wbridge")
                    if self._saves == saves:
                        self._key = (time.monotonic(), value)
                except Exception:
                    pass
                finally:
                    self._refreshing = False
            threading.Thread(target=read, daemon=True, name="wbridge key").start()
        return bool(self._key and self._key[1])

    def set_key(self, value):
        """The key was just saved (or removed) through the app: counted at once."""
        self._saves += 1
        self._key = (time.monotonic(), value or None)
        self._noted_no_key = False

    def wants_probe(self):
        """No probe every 30 s while no key is saved: once to say so, then when a key is saved."""
        return self._noted_no_key is False or self.key_saved()

    def _headers(self):
        h = {"Content-Type": "application/json"}
        now = time.monotonic()
        if self._key is None or now - self._key[0] > KEY_FOR_S:  # read once a minute, not on every call
            self._key = (now, self.secret("wbridge"))
        key = self._key[1]
        if not key:
            self._noted_no_key = True
            raise HubError("refused", "Wbridge has no key here: save it in Settings → LLM → Settings")
        h["Authorization"] = f"Bearer {key}"
        return h

    def probe(self):
        try:
            conn, r = self.http.open("GET", "/models", headers=self._headers(), timeout=10)
            try:
                if r.status != 200:
                    raise _failure(r, self.shown)
            finally:
                _Http.close(conn, r)
        except HubError as e:
            return e.kind != "down", e.kind not in ("refused", "down"), str(e)  # busy: reachable, and its key works
        self._noted_no_key = False
        return True, True, ""

    def _open(self, method, path, body, gone, timeout=None):
        try:
            return self.http.open(method, path, body, self._headers(), gone, timeout)
        except HubError as e:
            if e.kind == "down":  # nothing there (refused, silent, off the network)
                raise HubError("busy", "Wbridge isn't running", 5) from None
            raise

    def forward(self, path, raw, sink, gone, line=None):
        """A call's own bytes to Wbridge, its answer piped to sink as it arrives: its status, content type and body, unparsed
        (server-sent events, error events and non-200 answers as they are). No stall limit of the hub's: Wbridge decides; only
        the socket's own read time limit. A caller that leaves closes the connection to Wbridge. -> {tokens_in, tokens_out}.
        line: the call's log line, its backend named as Wbridge says (X-<app>-Backend, X-Wbridge-Backend)."""
        if path not in ("/v1/chat/completions", "/v1/completions"):
            raise HubError("missing", "Wbridge answers /v1/chat/completions and /v1/completions")
        conn, r = self._open("POST", path[3:], raw, gone)
        tail = b""
        try:
            said = r.getheader(f"X-{NAME}-Backend") or r.getheader("X-Wbridge-Backend") or ""
            if line is not None and re.fullmatch(r"[A-Za-z0-9_.:+-]{1,60}", said):
                line["backend"] = f"wbridge:{said}"
            started = False
            while True:
                if gone is not None and gone.is_set():
                    raise HubError("broken", "the caller left")
                try:
                    chunk = r.read1(65536)
                except (OSError, http.client.HTTPException):
                    if gone is not None and gone.is_set():
                        raise HubError("broken", "the caller left") from None
                    if not started:
                        raise HubError("busy", "Wbridge isn't running", 5) from None
                    raise HubError("broken", "Wbridge's answer broke off") from None
                if not started:
                    sink.start(r.status, r.getheader("Content-Type") or "application/octet-stream")
                    started = True
                    if line is not None:
                        line["status"] = r.status
                if not chunk:
                    return usage_of(tail) if r.status == 200 else {"tokens_in": 0, "tokens_out": 0}
                sink.write(chunk)
                tail = (tail + chunk)[-TAIL:]
        finally:
            _Http.close(conn, r)

    def list_models(self, gone=None):
        """Wbridge's /route/v1/models, as it said it (bytes of JSON)."""
        conn, r = self._open("GET", "/models", None, gone, timeout=30)
        try:
            if r.status != 200:
                raise _failure(r, self.shown)
            return r.read(4_000_000)
        finally:
            _Http.close(conn, r)


# --- this Mac: Waudio's own models, through the app ---

class MacAdapter:
    """What the app gives the hub (app.py fills it in; tests give a stand-in):
        transcribe(audio, language, context, prefix, strict, on_partial) -> {text, language, raw, capped, looped}
            audio: float32 mono 16 kHz; on_partial(text so far) or None
        speak(text, voice, persona, mood, on_chunk, gone, on_rate): on_rate(sample rate) first, then on_chunk(float32
            audio) as it is made; it stops when gone is set
        ocr(image) -> the page result (engine/ocr/page.py): image H x W x 3 uint8 BGR
        voices() -> [names]
        state() -> {"asr": "loaded"/"not loaded", ...}"""


MAC_AUDIO_MOST_S = 300  # another program's clip on this Mac: at most 5 min (a longer one waits on the owner's own
                        # dictation's model; the route's next backend takes it)


def wav_to_16k(data):
    """WAV bytes -> float32 mono at 16 kHz, or HubError("user")."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            rate, width, channels, frames = w.getframerate(), w.getsampwidth(), w.getnchannels(), w.readframes(w.getnframes())
    except Exception:  # wave raises several kinds on a damaged file
        raise HubError("unsupported", "this Mac's dictation takes WAV audio (16-bit PCM)") from None
    if width != 2 or rate <= 0:
        raise HubError("unsupported", "this Mac's dictation takes 16-bit PCM WAV")
    a = np.frombuffer(frames[:len(frames) - len(frames) % (2 * channels)], "<i2").astype(np.float32) / 32768
    a = a.reshape(-1, channels).mean(axis=1)
    if rate != ASR_RATE and len(a):
        a = np.interp(np.arange(0, len(a), rate / ASR_RATE), np.arange(len(a)), a).astype(np.float32)
    return a


def pcm16(audio, rate):
    """float32 audio at rate -> 16-bit little-endian at 24 kHz."""
    a = np.asarray(audio, np.float32)
    if rate != SAMPLE_RATE and len(a):
        a = np.interp(np.arange(0, len(a), rate / SAMPLE_RATE), np.arange(len(a)), a)
    return (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes()


class Mac(Backend):
    name = "mac"
    services = {"asr", "tts", "ocr"}  # an LLM server on this Mac is one of the owner's providers

    def __init__(self, adapter):
        self.adapter = adapter

    def describe(self):
        return {**super().describe(), "streaming": True, "languages": LANGUAGES, "version": VERSION,
                "models": self.adapter.state(), "voices": self.adapter.voices()}

    def probe(self):
        return True, True, ", ".join(f"{k} {v}" for k, v in self.adapter.state().items())

    def _typed(self, fn, what, gone=None):
        """Run fn on this Mac's own models: a missing voice is the caller's (user); the caller gone is no one's
        failure (broken); any other failure is this backend's (down: the route's next backend may answer)."""
        try:
            return fn()
        except HubError:
            raise
        except Exception as e:
            if gone is not None and gone.is_set():
                raise HubError("broken", "the caller left") from None
            if isinstance(e, NoRoom):  # no failure of this backend; `from e` keeps the sentence for the owner
                raise HubError("no_room", str(e)) from e
            if type(e).__name__ == "VoiceMissing":
                raise HubError("user", f"no voice {str(e)!r} on this Mac") from None
            raise HubError("down", f"this Mac's {what} failed ({type(e).__name__}: {e})") from None

    @staticmethod
    def _to_caller(f, gone):
        """f (a write to the caller), with a failed write marking the caller gone."""
        def write(*a):
            try:
                return f(*a)
            except (OSError, http.client.HTTPException):
                if gone is not None:
                    gone.set()
                raise
        return write

    def transcribe(self, ask, on_partial, gone):
        audio = wav_to_16k(ask["file"])
        if len(audio) > MAC_AUDIO_MOST_S * ASR_RATE:
            raise HubError("unsupported", f"this Mac's dictation takes clips up to {MAC_AUDIO_MOST_S // 60} min")
        on_partial = self._to_caller(on_partial, gone) if on_partial else None
        return _said(self._typed(lambda: self.adapter.transcribe(
            audio, ask.get("language"), ask.get("context") or "", ask.get("prefix") or "", bool(ask.get("strict")),
            on_partial), "dictation", gone), "this Mac's dictation")

    def speak(self, ask, sink, gone):
        made = {"n": 0}

        def chunk(audio):
            if not sink.started:
                sink.start(200, "audio/pcm")
            data = pcm16(audio, rate["r"])
            made["n"] += len(data)
            sink.write(data)

        chunk = self._to_caller(chunk, gone)
        rate = {"r": SAMPLE_RATE}

        def on_rate(r):
            rate["r"] = r

        own = ask.get("sampling") or {}  # a program's own for this reading
        self._typed(lambda: self.adapter.speak(ask["input"], ask["voice"], ask.get("persona") or "",
                                               bool(ask.get("mood")), chunk, gone, on_rate,
                                               **({"sampling": own} if own else {})), "read-aloud", gone)
        if not sink.started:
            sink.start(200, "audio/pcm")
        return round(made["n"] / 2 / SAMPLE_RATE, 2)

    def ocr(self, ask, gone):
        try:
            image = images.decode(ask["image"])
        except ValueError as e:
            raise HubError("user", str(e)) from None
        return page_text(self._typed(lambda: self.adapter.ocr(image), "page reading"))
