"""Who may call the hub: each caller has its own token (shown once when it is made, kept only as its SHA-256), the
services and LLM profiles it may use, and a daily cap on calls. Waudio's own features call in this process as the
built-in caller APP, with no token. Kept in callers.json (owner-only file) in the hub's folder."""
import contextvars, hashlib, hmac, json, os, re, secrets, threading, time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import HubError
from .settings import SERVICES
from .server_contract import PRIORITIES  # a GPU call's class on the model server, first to last (its contract)

PREFIX = "wh_"  # a hub token: easy to spot (and to keep out of logs and other programs' settings)
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
ALL_SERVICES = list(SERVICES) + ["speak", "search"]  # search: the model server's collections, granted by name only
DEFAULT_SERVICES = list(SERVICES)  # "speak" (reading aloud on this Mac's speakers) only when granted by name
PLUGIN_SERVICE = re.compile(r"^plugin:[a-z0-9][a-z0-9.-]{1,40}$")  # a plugin's actions, from outside (by the owner)


def known_service(s):
    return s in ALL_SERVICES or (isinstance(s, str) and bool(PLUGIN_SERVICE.match(s)))
RESERVED = {"waudio", "this-mac"}  # the app's own callers' names
# The class of the call this thread is making for its caller (set where the caller is known: hub/server.py for a
# program's call, hub/app.py for the app's own), sent to the model server with it (backends.py, X-Waudio-Priority)
CALL_CLASS = contextvars.ContextVar("call_class", default="normal")


@dataclass
class Caller:
    name: str
    kind: str = "app"  # "app" (another program of the owner's), "plugin", or "own" (Waudio itself)
    services: list = field(default_factory=lambda: list(DEFAULT_SERVICES))
    profiles: list = field(default_factory=lambda: ["*"])  # LLM profiles it may use ("*" = all)
    daily_calls: int = 0  # 0 = no cap
    token_sha256: str = ""
    created: str = ""
    priority: str = ""  # its calls' class on the model server's GPU (live, normal, background); "" = by its kind

    def call_class(self):
        """Its calls' class: the owner's choice, else live for the app's own (someone is waiting), normal for others."""
        return self.priority if self.priority in PRIORITIES else ("live" if self.kind == "own" else "normal")

    def may(self, service, profile=None):
        """-> None, or a HubError("denied") saying what it may not."""
        if service not in self.services:
            return HubError("denied", f"{self.name} may not use {service} (it may use: {', '.join(self.services) or 'nothing'})")
        if service == "llm" and "*" not in self.profiles and (profile or "default") not in self.profiles:
            return HubError("denied", f"{self.name} may not use the LLM profile {profile or 'default'!r} "
                                      f"(it may use: {', '.join(self.profiles)})")
        return None


APP = Caller("waudio", kind="own")  # Waudio's own features, in this process
LOCAL = Caller("this-mac", kind="app")  # any program on this Mac, when [hub] tokens = "local"


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Callers:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.callers = {}
        self.problem = ""
        self.seen = None  # the file's (mtime, size) when read: a change from another process is read again
        self._load()

    def _load(self):
        """Read callers.json (again). A damaged file lets no one in and says why, never stops the app."""
        try:
            st = self.path.stat()
        except FileNotFoundError:
            self.callers, self.seen = {}, None
            return
        if self.seen == (st.st_mtime_ns, st.st_size):
            return
        try:
            data = json.loads(self.path.read_text())
            self.callers = {c["name"]: Caller(**c) for c in data.get("callers", [])}
            self.problem = ""
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            self.callers = {}
            self.problem = f"{self.path.name} can't be read ({type(e).__name__}): no caller is let in until it is fixed"
        self.seen = (st.st_mtime_ns, st.st_size)

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # an older leftover keeps its own mode through O_CREAT
        with os.fdopen(fd, "w") as f:
            json.dump({"callers": [asdict(c) for c in self.callers.values()]}, f, indent=1)
        os.replace(tmp, self.path)
        st = self.path.stat()
        self.seen = (st.st_mtime_ns, st.st_size)

    def add(self, name, kind="app", services=None, profiles=None, daily_calls=0):
        """Make a caller. -> its token (shown this once: only its hash is kept)."""
        if not NAME.match(name or ""):
            raise HubError("user", f"a caller's name is lower-case letters, digits, . _ - (up to 48): not {name!r}")
        if name in RESERVED or (name.startswith("plugin.") and kind != "plugin") or name.startswith("grant."):
            raise HubError("user", f"{name} is a name the app keeps for itself")
        if isinstance(daily_calls, bool) or not isinstance(daily_calls, int) or daily_calls < 0:
            raise HubError("user", f"a day's cap is a whole number of calls, 0 for none: not {daily_calls!r}")
        services = list(services if services is not None else DEFAULT_SERVICES)
        unknown = [s for s in services if not known_service(s)]
        if unknown:
            raise HubError("user", f"unknown service {', '.join(unknown)} (known: {', '.join(ALL_SERVICES)}, plugin:<id>)")
        if kind not in ("app", "plugin"):
            raise HubError("user", f"kind {kind!r}: app or plugin")
        token = PREFIX + secrets.token_urlsafe(24)
        with self.lock:
            self._load()
            if name in self.callers:
                raise HubError("user", f"there is already a caller named {name}: remove it first")
            self.callers[name] = Caller(name, kind, services, list(profiles or ["*"]), int(daily_calls), _hash(token),
                                        time.strftime("%Y-%m-%dT%H:%M:%S"))
            self._save()
        return token

    def rotate(self, name):
        """A new token for an existing caller (its settings kept); the old one is worth nothing from now on.
        -> the new token, or None when there is no such caller."""
        token = PREFIX + secrets.token_urlsafe(24)
        with self.lock:
            self._load()
            c = self.callers.get(name)
            if c is None:
                return None
            c.token_sha256 = _hash(token)
            self._save()
        return token

    def set_services(self, name, services):
        """The services an existing caller may use (a plugin's, when its approved uses change)."""
        unknown = [s for s in services if not known_service(s)]
        if unknown:
            raise HubError("user", f"unknown service {', '.join(unknown)} (known: {', '.join(ALL_SERVICES)}, plugin:<id>)")
        with self.lock:
            self._load()
            if name not in self.callers:
                return False
            self.callers[name].services = list(services)
            self._save()
            return True

    def set_cap(self, name, daily_calls):
        """A caller's day's cap (0: none), the owner's (a plugin's too: a new approval keeps it). -> found?"""
        if isinstance(daily_calls, bool) or not isinstance(daily_calls, int) or daily_calls < 0:
            raise HubError("user", f"a day's cap is a whole number of calls, 0 for none: not {daily_calls!r}")
        with self.lock:
            self._load()
            if name not in self.callers:
                return False
            self.callers[name].daily_calls = daily_calls
            self._save()
            return True

    def set_priority(self, name, priority):
        """A caller's class on the model server's GPU (live, normal, background; "" = by its kind). -> found?"""
        if priority not in PRIORITIES + ("",):
            raise HubError("user", f"a caller's class is {', '.join(PRIORITIES)} (or \"\" for its kind's): not {priority!r}")
        with self.lock:
            self._load()
            if name not in self.callers:
                return False
            self.callers[name].priority = priority
            self._save()
            return True

    def remove(self, name):
        with self.lock:
            self._load()
            if self.callers.pop(name, None) is None:
                return False
            self._save()
            return True

    def who(self, token):
        """The caller whose token this is, or None. Compared by hash, in constant time against each."""
        if not token or not token.startswith(PREFIX):
            return None
        with self.lock:
            self._load()  # a caller added or removed from the command line counts at once
        h = _hash(token)
        found = None
        for c in list(self.callers.values()):
            if hmac.compare_digest(c.token_sha256, h):
                found = c
        return found

    def still(self, caller, service):
        """Is this caller still the owner's, with that service (not removed, its token not changed, the service not
        taken back) — read again now, as after a change from another process."""
        with self.lock:
            self._load()
            c = self.callers.get(caller.name)
        return (c is not None and bool(caller.token_sha256) and hmac.compare_digest(c.token_sha256, caller.token_sha256)
                and service in c.services)

    def list(self):
        with self.lock:
            self._load()
        return [{k: v for k, v in asdict(c).items() if k != "token_sha256"} for c in self.callers.values()]
