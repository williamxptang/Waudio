"""The hub's settings: config.toml's [hub] table, checked whole (a mistake is refused with a reason that names it).

    on, port                   the API on this Mac (127.0.0.1 only; 8686: other local servers hold 11434/11435, 8888)
    tokens                     "required" (every caller sends its own token) or "local" (programs on this Mac need none)
    fallback, cooldown_s,      a backend that fails before its answer starts: the next in the list, if fallback is on;
    max_hops                   the failed one is skipped for cooldown_s; at most max_hops more backends are tried
    timeout_s                  a backend that sends nothing this long is given up on
    wait_s                     how long the model server may keep a call in its GPU queue (sent as its wait header)
    asr, tts, ocr              each service's backends, in order: "mac", "server"
    server_url                 the model server (its front door): https:// (http only to this Mac itself)
    server_away                the same model server's other address, used only while server_url can't be reached
                               (away from home: its Tailscale address, "https://100.x.y.z:8080"); same certificate
    server_cert_sha256         the model server's own certificate, as the owner trusted it (its SHA-256, 64 hex
                               digits; "" none yet: nothing is sent to it until the owner trusts it on the Hub page)
    (the model server's name on the pages and in messages is the one it gives itself: server_label below; an old
    server_name, once the owner's own, is still read and ignored)
    model_options              the owner's options per model (the ⚙︎ on its card), kept here, never on the model server:
                               { tts = { "mac:Breeze-TTS-2-int8" = { temperature = 0.8 } } } (hub/options.py)
    wbridge_url                Wbridge's pass-through address (127.0.0.1:11434/route/v1; another only for a test copy)
    (the LLM has no setting here: every LLM call goes to Wbridge, the LLM bridge on this Mac, after the hub's own token
    check and count; the call's "model" names a Wbridge profile and passes through unchanged; Wbridge's key is in this
    Mac's keychain under the name "wbridge". The hub's own LLM routing is retired: llm, llm_profiles, providers and
    llm_via, and the LLM part of model_options, are still read from an older config.toml, and ignored.)
"""
import ipaddress
import math
import re
from urllib.parse import urlsplit
from dataclasses import dataclass, field

SERVICES = ("asr", "tts", "ocr", "llm")
WBRIDGE = "wbridge"  # the LLM bridge on this Mac: the LLM's one backend, and its key's name in the keychain
WBRIDGE_URL = "http://127.0.0.1:11434/route/v1"
SHOWN = {"mac": "This Mac", WBRIDGE: "Wbridge"}  # the built-in backends as the owner knows them
BACKENDS = {  # name -> the services the router can send it (the LLM is Wbridge's alone: see WBRIDGE)
    "mac": {"asr", "tts", "ocr"},
    "server": {"asr", "tts", "ocr"},
}
SEARCH_KEY = "server:search"  # the model server's search key's name in the keychain
KEYS = {  # key: (type, default)
    "on": (bool, True),
    "port": (int, 8686),
    "tokens": (str, "required"),
    "fallback": (bool, True),
    "cooldown_s": (float, 30.0),
    "max_hops": (int, 2),
    "timeout_s": (float, 120.0),
    "wait_s": (float, 60.0),
    "asr": (list, ["mac"]),
    "tts": (list, ["mac"]),
    "ocr": (list, ["mac"]),
    "server_url": (str, ""),
    "server_cert_sha256": (str, ""),
    "server_away": (str, ""),
    "model_options": (dict, {}),
    "wbridge_url": (str, WBRIDGE_URL),
}


# settings no longer used: still read (an older config.toml keeps working), and ignored (the hub's own LLM routing is retired)
OLD_PROVIDER_NAME = re.compile(r"[a-z][a-z0-9-]{0,23}")  # a provider's name before 0.7.148: also its key's name in the keychain
RETIRED = {"server_name", "llm", "llm_profiles", "providers", "llm_via", "claude_binary", "mac_llm_url", "deepseek_url"}
NAME_MOST = 40  # characters of the model server's name on the pages


def server_label(url, said=None):
    """The model server as the pages and messages name it: the name it gives itself (its /status server.host, e.g.
    "gpu-box"), else its address's host name (gpu-box.local → gpu-box), else "Model server" (an address that is only
    numbers, or this Mac's own, names nothing)."""
    if isinstance(said, str):
        name = " ".join(said.split()).split(".")[0]  # a full host name by its first part, as an address's is
        if 0 < len(name) <= NAME_MOST and name.isprintable():
            return name
    host = (urlsplit(str(url or "")).hostname or "").strip(".")
    try:
        ipaddress.ip_address(host)
        host = ""
    except ValueError:
        pass
    if host == "localhost":
        host = ""
    host = host.split(".")[0][:NAME_MOST]
    return host or "Model server"


class SettingsError(ValueError):
    pass


@dataclass
class Settings:
    on: bool = True
    port: int = 8686
    tokens: str = "required"
    fallback: bool = True
    cooldown_s: float = 30.0
    max_hops: int = 2
    timeout_s: float = 120.0
    wait_s: float = 60.0
    asr: list = field(default_factory=lambda: ["mac"])
    tts: list = field(default_factory=lambda: ["mac"])
    ocr: list = field(default_factory=lambda: ["mac"])
    server_url: str = ""
    server_cert_sha256: str = ""
    server_away: str = ""
    model_options: dict = field(default_factory=dict)
    wbridge_url: str = WBRIDGE_URL

    def options(self, service, backend, model):
        """The owner's options for that model ({} none)."""
        return (self.model_options.get(service) or {}).get(f"{backend}:{model}", {})

    def backends(self):
        """name -> the services it can serve: the built-in backends, and Wbridge (the LLM)."""
        return {**BACKENDS, WBRIDGE: {"llm"}}

    def shown(self, name):
        """A backend as the owner knows it: the model server by its own name, the others by SHOWN."""
        if name == "server":
            return server_label(self.server_url)
        return SHOWN.get(name, name)

    def route(self, service, profile=None):
        """[(backend, None)] for a service: the LLM is always Wbridge (the profile is Wbridge's, passed through)."""
        if service == "llm":
            return [(WBRIDGE, None)]
        return [(b, None) for b in getattr(self, service)]

    def used(self):
        """Every backend any route names (Wbridge always: every LLM call goes there)."""
        return {b for s in ("asr", "tts", "ocr") for b in getattr(self, s)} | {WBRIDGE}


def parse(table):
    """config.toml's [hub] table (or None) -> Settings, or SettingsError naming the mistake."""
    table = table or {}
    if not isinstance(table, dict):
        raise SettingsError("[hub] must be a table")
    unknown = sorted(set(table) - set(KEYS) - RETIRED)
    if unknown:
        raise SettingsError(f"[hub]: unknown setting {', '.join(unknown)} (known: {', '.join(sorted(KEYS))})")
    out = {}
    for key, (typ, default) in KEYS.items():
        v = table.get(key, default)
        if typ is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if (typ is int and isinstance(v, bool)) or not isinstance(v, typ):
            raise SettingsError(f"[hub]: {key} must be {typ.__name__}, not {v!r}")
        out[key] = list(v) if typ is list else dict(v) if typ is dict else v
    s = Settings(**out)
    if not 1024 <= s.port <= 65535:
        raise SettingsError(f"[hub]: port {s.port} must be from 1024 to 65535")
    if s.tokens not in ("required", "local"):
        raise SettingsError(f"[hub]: tokens = {s.tokens!r} (\"required\" or \"local\")")
    for k in ("cooldown_s", "timeout_s", "wait_s"):
        if not (math.isfinite(getattr(s, k)) and getattr(s, k) > 0):
            raise SettingsError(f"[hub]: {k} must be above 0")
    if not 0 <= s.max_hops <= 2:
        raise SettingsError("[hub]: max_hops must be from 0 to 2 (a call tries at most 3 backends)")
    for service in ("asr", "tts", "ocr"):
        for b in getattr(s, service):
            if not isinstance(b, str) or b not in BACKENDS or service not in BACKENDS[b]:
                raise SettingsError(f"[hub]: {service} has {b!r}, which can't serve it "
                                    f"(it can go to: {', '.join(n for n, v in BACKENDS.items() if service in v)})")
        if len(set(getattr(s, service))) != len(getattr(s, service)):
            raise SettingsError(f"[hub]: {service} names a backend twice")
    w = urlsplit(s.wbridge_url)
    try:
        w.port
    except ValueError:
        raise SettingsError("[hub]: wbridge_url has a port that isn't a number from 0 to 65535") from None
    if w.scheme != "http" or w.hostname not in ("127.0.0.1", "localhost", "::1") or w.username or w.password:
        raise SettingsError("[hub]: wbridge_url must be http:// on this Mac itself (127.0.0.1, localhost or [::1]): "
                            "Wbridge's key and every prompt go there")
    if "server" in s.used() and not s.server_url.startswith(("http://", "https://")):
        raise SettingsError("[hub]: server is used, so server_url must be its address (\"https://10.0.0.5:8080\")")
    for key in ("server_url", "server_away"):
        if getattr(s, key):
            u = urlsplit(getattr(s, key))
            try:
                u.port
            except ValueError:
                raise SettingsError(f"[hub]: {key} has a port that isn't a number from 0 to 65535") from None
            if u.username or u.password or not u.hostname or not (u.scheme == "https" or
                                                                  (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"))):
                raise SettingsError(f"[hub]: {key} must be https:// (the model server speaks https; plain http only to "
                                    "this Mac itself), with no name or password in it")
    if s.server_away and not s.server_away.startswith("https://"):
        raise SettingsError("[hub]: server_away must be https:// (the same server, with the same trusted certificate)")
    if s.server_away and not s.server_url:
        raise SettingsError("[hub]: server_away is the model server's other address: set server_url (its home address) first")
    if s.server_away and s.server_away.rstrip("/") == s.server_url.rstrip("/"):
        raise SettingsError("[hub]: server_away is the same address as server_url: leave it empty")
    _check_model_options(s)
    if s.server_cert_sha256 and not re.fullmatch(r"[0-9a-f]{64}", s.server_cert_sha256):
        raise SettingsError("[hub]: server_cert_sha256 is the model server's certificate's SHA-256: 64 hex digits, lower case")
    return s


def _check_model_options(s):
    """model_options: { tts = { "backend:model" = {...} } }, each model's options checked (options.check). An older
    file's llm part (retired) is read and ignored: it is dropped here."""
    from .options import OptionsError, check
    s.model_options.pop("llm", None)
    unknown = sorted(set(s.model_options) - {"tts"})
    if unknown:
        raise SettingsError(f"[hub]: model_options has {', '.join(unknown)} (known: tts)")
    for service, models in s.model_options.items():
        if not isinstance(models, dict):
            raise SettingsError(f"[hub]: model_options.{service} must be a table of \"backend:model\" = {{ ... }}")
        for key, options in models.items():
            backend, _, model = key.partition(":") if isinstance(key, str) else ("", "", "")
            if not backend or not model:
                raise SettingsError(f"[hub]: model_options.{service}: {key!r} must be \"backend:model\"")
            try:
                check(service, options, f"model_options.{service}.{key}")
            except OptionsError as e:
                raise SettingsError(f"[hub]: {e}") from None


def leftover_provider_keys(hub_table, has_secret):
    """The names of the old providers in [hub] (retired in 0.7.148) whose key is still in the keychain: names only, never a
    key. Nothing is deleted here: the owner removes one on request (POST hub/key with an empty value)."""
    providers = hub_table.get("providers") if isinstance(hub_table, dict) else None
    if not isinstance(providers, dict):
        return []
    return sorted(n for n in providers if isinstance(n, str) and OLD_PROVIDER_NAME.fullmatch(n) and n not in BACKENDS
                  and n != WBRIDGE and has_secret(n))


def leftover_provider_keys_note(hub_table, has_secret):
    """The one line for the log (None when there is nothing to say): the old providers' names, never a key."""
    try:
        left = leftover_provider_keys(hub_table, has_secret)
    except Exception:  # (a keychain that won't answer: nothing to say)
        return None
    if not left:
        return None
    return (f"hub: the keychain still holds keys of LLM providers the hub no longer has ({', '.join(left)}); "
            "remove one by sending it an empty key (hub/key), or in Keychain Access")
