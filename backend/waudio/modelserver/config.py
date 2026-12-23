"""The model server's settings: a TOML file with a [server] table and one [engines.<name>] table per engine.

A mistake is refused with a reason that names it — an unknown key (a typo must never be silently ignored), a missing
one, a value of the wrong kind, two engines on one port — so nothing starts on settings that don't say what was meant.
The memory numbers are measured, not guessed (plan 6 phase 1).
"""
import ipaddress
import json
import functools, math, os, re, threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    """The settings file is wrong; the message says where and how, in plain words."""


GPUS = {"single": 1}  # layout -> number of GPU cards; the two-GPU layout ("dual") is designed but off in this build
DEVICES = ("gpu", "cpu")
KINDS = ("http", "worker")
ROLES = ("llm", "asr", "tts", "ocr")  # what the front door sends an engine: the LLM's calls, dictation, read-aloud, pages

SERVER_KEYS = {  # key: (type, default); default None = required
    "gpus": (str, "single"),
    "status_file": (str, None),
    "log_dir": (str, ""),
    "margin_gpu_mib": (int, 300),
    "margin_ram_mib": (int, 2048),
    "check_every_s": (float, 2.0),
    "health_failures": (int, 3),
    "listen": (str, ""),  # the front door, "host:port" (the model server: "0.0.0.0:8080"); "" = no front door
    "wait_s": (float, 30.0),  # how long a call waits for its engine to be ready, unless the caller says (X-Waudio-Wait)
    "upstream_idle_s": (float, 900.0),  # an engine silent this long in the middle of an answer: the call is ended
    "call_log": (str, ""),  # one line per call through the front door (JSON lines); "" = no log
    "voices_dir": (str, ""),  # the owner's voices for read-aloud (<name>.wav + <name>.txt …), breeze-server's too
    "gpu_home": (str, ""),  # no longer used (an idle card is emptied instead: gpu_free_after_s): read, and said so
    "gpu_home_after_s": (float, 60.0),  # no longer used, as gpu_home
    "gpu_free_after_s": (float, 60.0),  # an idle card is emptied (every GPU engine stopped) after this long; 0 = at
    # once, below 0 = never. The owner's choice on the Mac (Model → LLM) wins: kept in gpu.json beside the status file
    "default_priority": (str, "normal"),  # a call's class when the hub doesn't say it (a caller that came straight here)
    "control_from": (list, ["127.0.0.1", "::1"]),  # the addresses (or networks) allowed the owner's GPU controls (/gpu)
    # the front door's own certificate (https), beside the settings unless a path says otherwise; the installer makes it
    # the first time. A front door off this machine (listen not 127.0.0.1 / ::1 / localhost) speaks https only
    "tls_cert": (str, "tls/server.crt"),
    "tls_key": (str, "tls/server.key"),
}
ENGINE_KEYS = {
    "kind": (str, None),
    "cmd": (list, None),
    "cwd": (str, ""),
    "env": (dict, {}),
    "port": (int, 0),  # http engines only
    "health": (str, "/health"),
    "health_timeout_s": (float, 2.0),
    "unload": (str, ""),  # an engine that can free its memory without stopping (breeze-server's /v1/unload)
    "load": (str, ""),
    "device": (str, None),
    "card": (int, 0),  # the GPU card a GPU engine runs on (only 0 while gpus = "single")
    "gpu_mib": (int, 0),
    "ram_mib": (int, None),
    "start_timeout_s": (float, None),
    "stop_grace_s": (float, 10.0),
    "unload_timeout_s": (float, 10.0),
    "autostart": (bool, False),
    "worker": (dict, {}),  # a worker's start settings (its "kind" and what that kind needs)
    "role": (str, ""),  # what the front door sends it ("llm"); "" = none (reached only through the supervisor)
    "slots": (int, 1),  # GPU queue: calls it runs at once (llama-server's --parallel)
    "call_s": (float, 10.0),  # GPU queue: how long a call usually holds it, until learned
    "ready_s": (float, 10.0),  # GPU queue: from stopped or unloaded to ready, until learned (measured, phase 1)
    "keep_slots": (bool, False),  # its prompt slots are saved before it is freed and restored after (--slot-save-path)
    "unloaded_gpu_mib": (int, 0),  # GPU memory it keeps while unloaded (llama-server asleep: ~2300); a load needs the rest
    "loaded": (str, ""),  # where it says whether its model is in memory: "" = its health's "loaded"; or "/props !is_sleeping"
    "modes": (dict, {}),  # ways to run it, the owner's choice (the LLM: { lite = { cmd = [...], slots, ready_s, ram_mib,
                          # about }, fast = {...} }): each a cmd and what differs; changed at the next idle moment
    "mode": (str, ""),  # the mode it starts in ("" = the first); the owner's last choice (modes.json) comes first
    "model": (str, ""),  # the model it runs, as the owner names it ("Qwen4 35B A3B"): what clients and the Mac's pages
                         # see instead of a file path; "" = the model file's own name
}
MODE_KEYS = {"cmd": (list, None), "slots": (int, 0), "ready_s": (float, 0.0), "ram_mib": (int, 0), "about": (str, ""),
             "model": (str, "")}  # a mode's own model ("" = the engine's): modes are the model choices it offers
MODEL_NAME = re.compile(r"[^/\\\x00-\x1f]{1,60}")  # a name, never a path
MODEL_FILE = re.compile(r"\.(gguf|safetensors|bin|onnx)$")  # a model file, by its extension
SHELL = re.compile(rb"#!\s*\S*/(?:env\s+)?(?:ba|z|da)?sh\b")  # a shell script's first line
SCRIPT_MOST = 64 * 1024  # a script an engine runs is read for its model file up to this size
IN_SCRIPT = re.compile(r"""[^\s"'=]+\.(?:gguf|safetensors|bin|onnx)(?=["'\s;)]|$)""")


def model_file(cmd):
    """The model file (or folder) an http engine's command runs: the word after -m / --model when it is a path or a
    model file (never a program's module: python -m …), else the first model file on its own (not a flag's value,
    such as --mmproj's), else the first one named in the shell script the command runs (a wrapper; its comments
    skipped). "" when none."""
    after = [cmd[i + 1] for i, c in enumerate(cmd[:-1]) if c in ("-m", "--model")] + \
        [c.split("=", 1)[1] for c in cmd if c.startswith(("-m=", "--model="))]  # the --model=… form too
    if after and ("/" in after[0] or MODEL_FILE.search(after[0])):  # a path or a model file, never a module
        return after[0]
    # a model file on its own: never the program (i = 0), nor a flag's value (--mmproj X, --mmproj=X)
    alone = [c for i, c in enumerate(cmd) if i and MODEL_FILE.search(c) and not c.startswith("-")
             and not cmd[i - 1].startswith("-")]
    if alone:
        return alone[0]
    # the shell wrapper the command runs, by its full path (never one found in the current folder), never a program
    text = _script(cmd[0]) if cmd and Path(cmd[0]).is_absolute() else ""
    found = IN_SCRIPT.search("\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#")))
    return found.group(0) if found else ""


def _script(word):
    """The text of the shell script a command word names (a file of at most SCRIPT_MOST whose #! line runs a shell:
    sh, bash, zsh, dash), else ""."""
    try:
        st = Path(word).stat()
    except (OSError, ValueError):
        return ""
    return _read_script(word, st.st_mtime_ns, st.st_size) if 0 < st.st_size <= SCRIPT_MOST else ""


@functools.lru_cache(maxsize=32)
def _read_script(path, mtime_ns, size):  # read again only when it changed
    try:
        with open(path, "rb") as f:
            raw = f.read(SCRIPT_MOST)
    except OSError:
        return ""
    first = raw.split(b"\n", 1)[0]
    return raw.decode("utf-8", "replace") if SHELL.match(first) else ""


def worker_model(worker):
    """A worker engine's model, by its setup (an OCR worker: the setup's model, or the page reader it was given); ""
    for a worker kind that names none."""
    if worker.get("kind") != "ocr":
        return ""
    from .ocr import SETUPS  # file reading only: no model library comes in
    if worker.get("reader"):
        return Path(str(worker["reader"])).name
    return SETUPS.get(worker.get("setup") or "ppocr", {}).get("name", "")


PRIORITIES = ("live", "normal", "background")  # a GPU call's class, first to last (gpuqueue.py)
GPU_FILE = "gpu.json"  # beside the status file: the owner's GPU settings from the Mac (free_after_s, reserved_until)
MODES_FILE = "modes.json"  # beside the status file: the mode each engine was last set to (kept across restarts)


@dataclass
class EngineSpec:
    name: str
    kind: str
    cmd: list
    cwd: str
    env: dict
    port: int
    health: str
    health_timeout_s: float
    unload: str
    load: str
    device: str
    card: int
    gpu_mib: int
    ram_mib: int
    start_timeout_s: float
    stop_grace_s: float
    unload_timeout_s: float
    autostart: bool
    worker: dict
    role: str
    slots: int = 1
    call_s: float = 10.0
    ready_s: float = 10.0
    keep_slots: bool = False
    loaded: str = ""
    unloaded_gpu_mib: int = 0
    modes: dict = field(default_factory=dict)  # name -> {cmd, slots, ready_s, ram_mib, about, model}
    mode: str = ""
    model: str = ""

    def model_name(self, mode=None):
        """The model it runs in a mode (default: the one it is in), as the owner named it (that mode's, else its own),
        else: a worker's, by its setup; an http engine's, its model file's name (no folders, no extension, no shard
        number), found in its command (after -m / --model or on its own) or in the script its command runs; "" when
        none says one. Never an engine's own name, nor a program's module (python -m …)."""
        mode = self.mode if mode is None else mode
        named = (self.modes.get(mode) or {}).get("model") or self.model
        if named:
            return named
        if self.kind == "worker":
            return worker_model(self.worker)
        cmd = (self.modes.get(mode) or {}).get("cmd") or self.cmd
        found = model_file(cmd)
        return re.sub(r"-0*1-of-0*\d+$", "", MODEL_FILE.sub("", Path(found).name)) if found else ""

    def with_mode(self, mode):
        """This engine as it runs in mode: its cmd, and what the mode sets (slots, ready_s, ram_mib)."""
        m = self.modes[mode]
        if not hasattr(self, "_own"):  # the engine's own values, for a mode that doesn't set one
            self._own = {k: getattr(self, k) for k in ("slots", "ready_s", "ram_mib")}
        self.mode, self.cmd = mode, list(m["cmd"])
        for k in ("slots", "ready_s", "ram_mib"):
            setattr(self, k, m.get(k) or self._own[k])
        return self


@dataclass
class Config:
    gpus: str
    status_file: str
    log_dir: str
    margin_gpu_mib: int
    margin_ram_mib: int
    check_every_s: float
    health_failures: int
    listen: str
    wait_s: float
    upstream_idle_s: float
    call_log: str
    voices_dir: str
    gpu_home: str = ""
    gpu_home_after_s: float = 60.0
    gpu_free_after_s: float = 60.0
    default_priority: str = "normal"
    control_from: list = field(default_factory=lambda: ["127.0.0.1", "::1"])
    tls_cert: str = "tls/server.crt"
    tls_key: str = "tls/server.key"
    engines: dict = field(default_factory=dict)

    def role(self, role):
        """The name of the engine with this role, or None."""
        return next((n for n, e in self.engines.items() if e.role == role), None)


def kept_modes(status_file):
    """{engine: mode} as the owner last set them (MODES_FILE beside the status file); {} when there is none, or it
    can't be read (then each engine starts in its configured mode)."""
    try:
        data = json.loads((Path(status_file).parent / MODES_FILE).read_text())
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def keep_mode(status_file, engine, mode):
    """Remember the owner's mode for engine (written whole, then moved into place)."""
    path = Path(status_file).parent / MODES_FILE
    data = kept_modes(status_file)
    data[engine] = mode
    tmp = path.with_name(MODES_FILE + ".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def kept_gpu(status_file):
    """The owner's GPU settings as last set from the Mac (GPU_FILE beside the status file): {"free_after_s": seconds,
    "reserved_until": a wall-clock time, or 0 for "until let go"} — only what is there and well formed; {} when none."""
    try:
        data = json.loads((Path(status_file).parent / GPU_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items() if k in ("free_after_s", "reserved_until")
            and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)}


_GPU_WRITE = threading.Lock()  # one change to gpu.json at a time: two at once never lose one of them


def keep_gpu(status_file, **values):
    """Remember the owner's GPU settings (None removes one; read, changed and written whole, then moved into place,
    one change at a time). OSError when it can't be written."""
    path = Path(status_file).parent / GPU_FILE
    with _GPU_WRITE:
        data = kept_gpu(status_file)
        for k, v in values.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        tmp = path.with_name(f"{GPU_FILE}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, path)


def _take(table, keys, where):
    """table's values for keys, typed and with defaults; unknown or missing keys refused."""
    if not isinstance(table, dict):
        raise ConfigError(f"{where} must be a table")
    unknown = sorted(set(table) - set(keys))
    if unknown:
        raise ConfigError(f"{where}: unknown setting {', '.join(unknown)} (known: {', '.join(sorted(keys))})")
    out = {}
    for key, (typ, default) in keys.items():
        if key not in table:
            if default is None:
                raise ConfigError(f"{where}: {key} is missing")
            out[key] = type(default)(default) if isinstance(default, (dict, list)) else default
            continue
        v = table[key]
        if typ is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if (typ is int and isinstance(v, bool)) or not isinstance(v, typ):
            raise ConfigError(f"{where}: {key} must be {typ.__name__}, not {v!r}")
        out[key] = v
    return out


def _host(cmd):
    """The address an engine's cmd tells it to listen on: the one --host, or None (none, several, or unclear)."""
    hosts = [cmd[i + 1] for i, c in enumerate(cmd[:-1]) if c == "--host"] + [c[7:] for c in cmd if c.startswith("--host=")]
    if cmd and cmd[-1] == "--host":
        return None
    return hosts[0] if len(hosts) == 1 else None


def parse(data):
    """A dict (TOML read) -> Config, or ConfigError."""
    if not isinstance(data, dict):
        raise ConfigError("the settings must be a table")
    unknown = sorted(set(data) - {"server", "engines"})
    if unknown:
        raise ConfigError(f"unknown section {', '.join(unknown)} (known: server, engines)")
    s = _take(data.get("server", {}), SERVER_KEYS, "[server]")
    if s["gpus"] not in GPUS:
        raise ConfigError(f"[server]: gpus = {s['gpus']!r} isn't available in this build (only {', '.join(GPUS)})")
    for k in ("margin_gpu_mib", "margin_ram_mib", "health_failures"):
        if s[k] < (1 if k == "health_failures" else 0):
            raise ConfigError(f"[server]: {k} must not be below {1 if k == 'health_failures' else 0}")
    if not (math.isfinite(s["check_every_s"]) and s["check_every_s"] > 0):
        raise ConfigError("[server]: check_every_s must be above 0 (and a real number of seconds)")
    if not s["status_file"] or Path(s["status_file"]).suffix == ".lock":
        raise ConfigError("[server]: status_file must name a file, and not a .lock file (the server's lock sits beside it)")
    if not math.isfinite(s["gpu_free_after_s"]):
        raise ConfigError("[server]: gpu_free_after_s must be a real number of seconds (below 0: never)")
    if s["default_priority"] not in PRIORITIES:
        raise ConfigError(f"[server]: default_priority = {s['default_priority']!r} (known: {', '.join(PRIORITIES)})")
    for k in ("wait_s", "upstream_idle_s"):  # (gpu_home_after_s: no longer used, whatever it says)
        if not (math.isfinite(s[k]) and s[k] > 0):
            raise ConfigError(f"[server]: {k} must be above 0 (and a real number of seconds)")
    if s["listen"]:
        host, _, port = s["listen"].rpartition(":")
        if not host or not (port.isascii() and port.isdigit()) or not (0 < int(port) < 65536):
            raise ConfigError(f"[server]: listen = {s['listen']!r} must be host:port (the model server: \"0.0.0.0:8080\")")
    for a in s["control_from"]:
        try:
            if not isinstance(a, str):
                raise TypeError(a)
            ipaddress.ip_network(a, strict=False)
        except (TypeError, ValueError):
            raise ConfigError(f"[server]: control_from has {a!r}, which isn't an address or network (\"10.0.0.0/24\")")
    engines = data.get("engines", {})
    if not isinstance(engines, dict) or not engines:
        raise ConfigError("[engines]: at least one engine is needed")
    cfg = Config(**s)
    ports = {}
    kept = kept_modes(s["status_file"])
    for name, table in engines.items():
        where = f"[engines.{name}]"
        e = _take(table, ENGINE_KEYS, where)
        modes = {}
        for m, mt in e["modes"].items():
            modes[m] = _take(mt, MODE_KEYS, f"{where} modes.{m}")
            if not modes[m]["cmd"] or not all(isinstance(c, str) for c in modes[m]["cmd"]):
                raise ConfigError(f"{where} modes.{m}: cmd must be a list of strings")
        e["modes"] = modes
        for n_, named in [(None, e["model"])] + [(m, v["model"]) for m, v in modes.items()]:
            if named and not MODEL_NAME.fullmatch(named):
                raise ConfigError(f"{where}{f' modes.{n_}' if n_ else ''}: model is the name pages show (1 to 60 "
                                  f"characters, never a path): {named!r}")
        if modes:
            if e["mode"] and e["mode"] not in modes:
                raise ConfigError(f"{where}: mode = {e['mode']!r} isn't one of its modes ({', '.join(modes)})")
            e["mode"] = kept.get(name) if kept.get(name) in modes else (e["mode"] or next(iter(modes)))
            if not e["cmd"]:
                e["cmd"] = list(modes[e["mode"]]["cmd"])
        elif e["mode"]:
            raise ConfigError(f"{where}: mode needs modes")
        if e["kind"] not in KINDS:
            raise ConfigError(f"{where}: kind = {e['kind']!r} (known: {', '.join(KINDS)})")
        if e["device"] not in DEVICES:
            raise ConfigError(f"{where}: device = {e['device']!r} (known: {', '.join(DEVICES)})")
        if not e["cmd"] or not all(isinstance(c, str) for c in e["cmd"]):
            raise ConfigError(f"{where}: cmd must be a list of strings")
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in e["env"].items()):
            raise ConfigError(f"{where}: env values must be strings (env = {{ NAME = \"value\" }})")
        if e["kind"] == "http":
            if not (0 < e["port"] < 65536):
                raise ConfigError(f"{where}: port is missing or out of range (an http engine needs its port)")
            if e["port"] in ports:
                raise ConfigError(f"{where}: port {e['port']} is also {ports[e['port']]}'s (one engine per port)")
            ports[e["port"]] = name
            for cmd in [e["cmd"]] + [m["cmd"] for m in modes.values()]:  # every mode's cmd keeps the same rules
                said = [cmd[i + 1] for i, c in enumerate(cmd[:-1]) if c == "--port"] + \
                       [c[7:] for c in cmd if c.startswith("--port=")]
                if any(p != str(e["port"]) for p in said):
                    raise ConfigError(f"{where}: its cmd says --port {', '.join(said)} but port = {e['port']}")
                if _host(cmd) != "127.0.0.1":  # engines are reached only through the server, never from the network
                    raise ConfigError(f"{where}: an http engine must listen on 127.0.0.1 only: its cmd needs --host "
                                      f"127.0.0.1 (and no other --host); a wrapper script is trusted to pass it on")
        if e["kind"] == "worker" and not isinstance(e["worker"].get("kind"), str):
            raise ConfigError(f"{where}: worker settings need their kind (worker = {{ kind = \"ocr\", … }})")
        for k in ("health", "unload", "load"):
            if e[k] and not e[k].startswith("/"):
                raise ConfigError(f"{where}: {k} must be a path starting with / (it is {e[k]!r})")
        for k in ("unload", "load"):  # a path, and maybe its JSON body after a space
            _, _, body = e[k].partition(" ")
            if body:
                try:
                    json.loads(body)
                except ValueError:
                    raise ConfigError(f"{where}: {k}'s body after the path isn't JSON: {body!r}") from None
        if not (0 <= e["unloaded_gpu_mib"] < max(e["gpu_mib"], 1)) or (e["unloaded_gpu_mib"] and not e["unload"]):
            raise ConfigError(f"{where}: unloaded_gpu_mib must be below gpu_mib, and only with unload / load")
        if e["device"] == "gpu":
            if e["gpu_mib"] <= 0:
                raise ConfigError(f"{where}: a GPU engine needs its measured gpu_mib")
            if not (0 <= e["card"] < GPUS[s["gpus"]]):
                raise ConfigError(f"{where}: card {e['card']} doesn't exist with gpus = {s['gpus']!r}")
        elif e["gpu_mib"] != 0 or e["card"] != 0:
            raise ConfigError(f"{where}: a CPU engine needs no gpu_mib or card")
        limits = (e["start_timeout_s"], e["stop_grace_s"], e["unload_timeout_s"], e["health_timeout_s"])
        if e["ram_mib"] <= 0 or not all(math.isfinite(t) and t > 0 for t in limits):
            raise ConfigError(f"{where}: ram_mib and every time limit must be above 0 (and a real number of seconds)")
        if e["slots"] < 1 or not all(math.isfinite(t) and t > 0 for t in (e["call_s"], e["ready_s"])):
            raise ConfigError(f"{where}: slots must be at least 1, call_s and ready_s above 0")
        if e["keep_slots"] and e["kind"] != "http":
            raise ConfigError(f"{where}: keep_slots needs an http engine (llama-server's /slots)")
        if e["loaded"]:
            path, _, fld = e["loaded"].partition(" ")
            if not path.startswith("/") or not fld.lstrip("!") or " " in fld:
                raise ConfigError(f"{where}: loaded = {e['loaded']!r} must be \"/path field\" or \"/path !field\"")
        if bool(e["unload"]) != bool(e["load"]):
            raise ConfigError(f"{where}: unload and load come as a pair")
        if e["kind"] == "worker" and e["unload"]:
            raise ConfigError(f"{where}: a worker engine has no unload / load (only an http engine does)")
        if e["role"]:
            if e["role"] not in ROLES:
                raise ConfigError(f"{where}: role = {e['role']!r} (known: {', '.join(ROLES)})")
            if e["kind"] != ("worker" if e["role"] == "ocr" else "http"):
                raise ConfigError(f"{where}: role {e['role']!r} needs "
                                  f"{'a worker engine (kind = \"worker\")' if e['role'] == 'ocr' else 'an http engine'}")
            other = cfg.role(e["role"])
            if other:
                raise ConfigError(f"{where}: role {e['role']!r} is also {other}'s (one engine per role)")
        spec = EngineSpec(name=name, **e)
        cfg.engines[name] = spec.with_mode(spec.mode) if modes else spec
    asr = cfg.engines.get(cfg.role("asr") or "")
    from .asr_text import MEDIA_MARKER  # (needs no package: no numpy)
    if asr is not None and asr.kind == "http" and asr.env.get("LLAMA_MEDIA_MARKER") != MEDIA_MARKER:
        raise ConfigError(f"[engines.{asr.name}]: its env needs LLAMA_MEDIA_MARKER = \"{MEDIA_MARKER}\" (the marker "
                          f"dictation's prompt carries; another one would never place the audio)")
    if cfg.role("tts") and not cfg.voices_dir:
        raise ConfigError("[server]: voices_dir is needed with a read-aloud engine (role = \"tts\")")
    tts = cfg.engines.get(cfg.role("tts") or "")
    if tts is not None:  # the engine keeps its saved voices where the server looks for them
        said = [tts.cmd[i + 1] for i, c in enumerate(tts.cmd[:-1]) if c == "--voices-dir"] + \
               [c.split("=", 1)[1] for c in tts.cmd if c.startswith("--voices-dir=")]
        if len(said) != 1 or Path(said[0]) != Path(cfg.voices_dir):
            raise ConfigError(f"[engines.{tts.name}]: its cmd needs --voices-dir {cfg.voices_dir} ([server] voices_dir; "
                              f"it has {', '.join(said) or 'none'})")
    if cfg.listen:
        port = int(cfg.listen.rpartition(":")[2])
        taken = next((n for n, e in cfg.engines.items() if e.kind == "http" and e.port == port), None)
        if taken:
            raise ConfigError(f"[server]: listen's port {port} is also {taken}'s (the front door needs its own)")
    return cfg


def load(path):
    """The settings file at path -> Config, or ConfigError (a missing or unreadable file included)."""
    p = Path(path)
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no settings file at {p}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p} isn't valid TOML: {e}") from None
    cfg = parse(data)
    for k in ("tls_cert", "tls_key"):  # beside the settings file, unless the path says where
        setattr(cfg, k, str((p.parent / Path(getattr(cfg, k)).expanduser()).resolve()))
    return cfg
