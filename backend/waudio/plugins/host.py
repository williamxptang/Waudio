"""The plugin host (plan 6 phase 7; the guideline: docs/plugins.md). It finds the plugins in the owner's folders
([plugins] dirs), checks each manifest before any plugin code runs, and keeps what the owner approved:

- approval: a plugin runs only once the owner approved it, as it is now (its fingerprint, uses, devices and actions);
  any change of those needs a new approval, and nothing updates on its own;
- its hub caller "plugin.<id>": made at approval for the uses the owner granted (the required ones, and the optional
  ones the owner didn't decline), with the owner's day's cap; the hub logs and meters its calls under that name;
- its token: made anew each time its process starts, handed to that process in its hello (never in its environment,
  never written down), and worth nothing once the process ends, however it ends (a process left behind can't use the
  hub);
- its process: started on first use (its fingerprint checked again first) with only the environment the guideline
  names, stopped when idle;
- the owner's gates: an action that changes something asks each time (unless the owner said "always" for it); an
  audible one is refused in quiet hours (and the hub refuses a plugin's sound then too);
- crashes (an exit of its own, or a call that hung and had to be ended): started again on its next use, at least 5 s
  later; 5 in 3 minutes turn it off (kept across restarts), on the owner's "needs attention" list;
- devices: a plugin asks for a lease (only on the devices it declared; an output not in quiet hours); the mic alone
  (the measurement lease) only with the owner's grant (always, or this time only; after a No it isn't asked again),
  and never while the app records; the mic comes as a stream, to the plugin's own processes only, that ends with its
  lease.

The default plugins folder (<data>/plugins/installed) is always read, then the owner's [plugins] dirs; with no plugin
in any of them the app runs as without plugins.
"""
import hashlib, json, logging, os, re, shutil, socket, subprocess, tempfile, threading, time
from dataclasses import dataclass, field
from pathlib import Path

from .. import NAME
from . import devices as dev
from .manifest import API, QUICK_S, ManifestError, check_settings, load
from .process import GRACE_S, PluginError, PluginProcess

log = logging.getLogger("waudio")
RESTART_AFTER_S = 5.0
END_WAIT_S = 15.0  # how long a start waits for the last process's end to be handled (its group's kill: ~2 × 2 s + 5 s)
CRASHES, CRASH_WINDOW_S = 5, 180.0
IDLE_STOP_S = 300.0
DAILY_CALLS = 200  # a plugin's hub calls a day unless the owner sets another cap (Settings → Hub → Who can use it)
TONES = ("ok", "warn", "bad", "info")
KEEP_JOBS = 100  # finished jobs remembered (the oldest forgotten first)
GRANTS = ("mic-exclusive",)  # what a plugin may be granted beyond its manifest (the measurement lease)
ANSWERS = ("always", "once", "no")  # the owner's answer to a grant: "once" lasts one lease
OUTPUTS = ("speaker", "airplay", "bluetooth")  # devices that make sound: no lease in quiet hours
PRIORITY_MOST = 10  # a plugin's lease priority: 0 to 10 (the app's own uses stand above every plugin)
QUIET = re.compile(r"^(\d\d):(\d\d)-(\d\d):(\d\d)$")


TRASH_COMMANDS = (["trash"], ["gio", "trash"])  # macOS's, then Linux's; none found: moved into the plugin's data


def set_aside_compiled(folder, data):
    """Every __pycache__ really inside a plugin's folder to the Trash (`trash`, else `gio trash`; else moved into its
    data folder), before it starts: a compiled file there is never what runs, approved or not. (One reached through a
    link isn't touched: it counts in the fingerprint instead.) OSError when one can't be set aside."""
    for cache in sorted(Path(folder).rglob("__pycache__"), key=lambda p: len(p.parts), reverse=True):
        if not cache.is_dir():
            continue
        for cmd in TRASH_COMMANDS:
            if shutil.which(cmd[0]):
                try:
                    subprocess.run([*cmd, str(cache)], check=True, timeout=20, capture_output=True)
                    break
                except (OSError, subprocess.SubprocessError):
                    continue
        if cache.exists():
            aside = data / ".old-pycache" / f"{time.time_ns()}"
            aside.parent.mkdir(parents=True, exist_ok=True)
            cache.rename(aside)


INSTALLED = "installed"  # the default plugins folder, inside the host's own: <data>/plugins/installed


@dataclass
class Policy:
    """[plugins] in config.toml: the owner's, never a plugin's."""
    dirs: list = field(default_factory=list)
    quiet_hours: str = "23:30-08:00"
    always_allow: list = field(default_factory=list)  # "plugin-id:action-id" that need no yes each time
    idle_stop_s: float = IDLE_STOP_S
    daily_calls: int = DAILY_CALLS

    @classmethod
    def from_table(cls, t):
        """[plugins] -> Policy, or ValueError naming the mistake (a wrong quiet_hours never means "never quiet")."""
        t = t or {}
        dirs, always, idle = t.get("dirs", []), t.get("always_allow", []), t.get("idle_stop_s", IDLE_STOP_S)
        if not isinstance(dirs, list) or not all(isinstance(d, str) for d in dirs):
            raise ValueError(f"[plugins] dirs is a list of folders: [\"~/my-plugins\"], not {dirs!r}")
        if not isinstance(always, list) or not all(isinstance(a, str) for a in always):
            raise ValueError("[plugins] always_allow is a list of \"plugin-id:action-id\"")
        if isinstance(idle, bool) or not isinstance(idle, (int, float)) or idle <= 0:
            raise ValueError(f"[plugins] idle_stop_s is a number of seconds above 0: not {idle!r}")
        p = cls(list(dirs), str(t.get("quiet_hours", "23:30-08:00")), list(always), float(idle),
                t.get("daily_calls", DAILY_CALLS))
        m = QUIET.match(p.quiet_hours.strip())
        if not m or int(m.group(1)) > 23 or int(m.group(3)) > 23 or int(m.group(2)) > 59 or int(m.group(4)) > 59:
            raise ValueError(f"[plugins] quiet_hours {p.quiet_hours!r} must look like \"23:30-08:00\" (this Mac's time)")
        if isinstance(p.daily_calls, bool) or not isinstance(p.daily_calls, int) or p.daily_calls < 0:
            raise ValueError(f"[plugins] daily_calls is a whole number of calls (0: no cap): not {p.daily_calls!r}")
        return p

    def quiet(self, when):
        """Is the local time `when` (a struct_time) inside the quiet hours ("HH:MM-HH:MM", over midnight allowed)?"""
        m = QUIET.match(self.quiet_hours.strip())
        if not m:
            return True  # never reached through from_table; fails closed
        a, b = int(m.group(1)) * 60 + int(m.group(2)), int(m.group(3)) * 60 + int(m.group(4))
        now = when.tm_hour * 60 + when.tm_min
        if a == b:  # an empty range ("00:00-00:00"): never quiet
            return False
        return a <= now < b if a < b else (now >= a or now < b)


MOST = {"title": 120, "label": 80, "value": 300, "rows": 50, "groups": 10, "message": 500}


def _row(r):
    if not (isinstance(r, dict) and isinstance(r.get("label"), str)
            and isinstance(r.get("value", ""), (str, int, float, bool)) and r.get("tone", "info") in TONES):
        raise ValueError("each row is {label: text, value: text or a number, tone: ok, warn, bad or info}")
    return {"label": r["label"][:MOST["label"]], "value": str(r.get("value", ""))[:MOST["value"]],
            "tone": r.get("tone", "info")}


def check_page(out):
    """A status or check answer, rebuilt in the shape the app builds pages from (nothing else of it passes, and
    nothing past the limits): {title, rows: [{label, value, tone}], groups: [{title, rows}]}. ValueError otherwise."""
    if not isinstance(out, dict) or not isinstance(out.get("title", ""), str):
        raise ValueError("a page is {title, rows: [{label, value, tone}], groups?}")
    rows, groups = out.get("rows", []), out.get("groups", [])
    if not isinstance(rows, list) or not isinstance(groups, list) or len(rows) > MOST["rows"] or len(groups) > MOST["groups"]:
        raise ValueError(f"rows (at most {MOST['rows']}) and groups (at most {MOST['groups']}) are lists")
    if not all(isinstance(g, dict) and isinstance(g.get("title", ""), str) and isinstance(g.get("rows", []), list)
               and len(g.get("rows", [])) <= MOST["rows"] and "groups" not in g for g in groups):
        raise ValueError("groups are [{title, rows}] (a group holds no groups)")
    return {"title": out.get("title", "")[:MOST["title"]], "rows": [_row(r) for r in rows],
            "groups": [{"title": g.get("title", "")[:MOST["title"]], "rows": [_row(r) for r in g.get("rows", [])]}
                       for g in groups]}


def check_progress(p):
    """A job's progress line, as the app shows it: {progress: 0..1 or None, message: text}."""
    v = p.get("progress")
    v = min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {"progress": v, "message": str(p.get("message", ""))[:MOST["message"]]}


def check_done(out):
    if not isinstance(out, dict) or not isinstance(out.get("ok"), bool) or not isinstance(out.get("message", ""), str):
        raise ValueError("an action answers {ok: true or false, message: text}")
    return {"ok": out["ok"], "message": out.get("message", "")[:MOST["message"]]}


class Plugin:
    def __init__(self, manifest, fingerprint):
        self.m = manifest
        self.fp = fingerprint  # as of the last scan (read again before its process starts)
        self.process = None
        self.crashes = []
        self.restart_at = 0.0
        self.lock = threading.Lock()  # one start at a time
        self.mic = None  # the socket its mic stream goes to, while it holds the mic
        self.token = None  # its current run's hub token (in memory only)


class PluginHost:
    def __init__(self, policy, folder, hub=None, hub_url="", devices=None, clock=time.monotonic, local_time=time.localtime,
                 ask_owner=None):
        """folder: the host's own (approvals.json and owner.json: what the owner decided; data/<plugin>/: each
        plugin's own folder). hub: the app's Hub (its callers hold the plugins' callers; its attention list gets their
        problems)."""
        self.policy = policy
        self.folder = Path(folder)
        self.hub = hub
        self.hub_url = hub_url
        self.devices = devices or dev.Devices()
        self.devices.on_release_request = self._release_request
        self.devices.on_end = self._lease_ended
        self.clock, self.local_time = clock, local_time
        self.lock = threading.Lock()
        self.file_lock = threading.Lock()  # the host's records, written from several threads
        self.mic_lock = threading.Lock()  # a mic reader added, or cut, one at a time
        self.plugins = {}
        self.problems = []  # [{folder, why}]: refused before any code ran
        self.problem_keys = set()
        self.jobs = {}  # job id -> {plugin, action, progress, message, done, result, cancel}
        self.job_seq = 0
        self.streams = {}
        self._sockets = None  # its mic sockets' folder: made when a plugin first reads the mic, gone when it closes
        self._sockets_lock = threading.Lock()
        self.approvals = self._read("approvals.json")
        self.owner_problem = None
        self.owner = self._read("owner.json", strict=True)  # pid -> {"off": why, "settings": {...}, "grants": {...}}
        self.closed = threading.Event()
        self.ask_owner = ask_owner  # (title, text, timeout_s) -> True on the owner's Allow: outside callers' asks
        self.links = None
        self.part_problems = {}  # plugin id -> why its ready part was left out of the last list (parts())  # Waudio for Chrome's links (link.Links): its parts' messages, set by the app
        self.on_parts = None  # () -> None: the approved parts changed (the app assembles Waudio for Chrome again)
        if hub is not None:
            self._link(hub)

    # --- what is kept ---

    def _read(self, name, strict=False):
        """A record of the host's. Damaged: approvals.json counts as empty (every plugin asks again: safe);
        owner.json (what the owner turned off, granted, set) is kept as it is and no plugin runs until it is fixed
        (read as empty, an "off" would come back on)."""
        p = self.folder / name
        try:
            data = json.loads(p.read_text()) if p.exists() else {}
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (ValueError, OSError) as e:
            if strict:
                self.owner_problem = f"{name} can't be read ({type(e).__name__})"
                log.error(f"plugins: {self.owner_problem}; no plugin runs until it is fixed")
                self._attention("plugins-records", f"No plugin runs: {self.owner_problem}",
                                f"Fix or remove {p} (it holds which plugins you turned off), then restart.")
                return {}
            log.error(f"plugins: {name} can't be read ({type(e).__name__}); every plugin needs approving again")
            data = {}
        return data

    def _write(self, name, data):
        with self.file_lock:
            text = json.dumps(data, indent=1)
            self.folder.mkdir(parents=True, exist_ok=True)
            os.chmod(self.folder, 0o700)
            tmp = self.folder / f".{name}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp, self.folder / name)

    def _owner(self, pid):
        return self.owner.setdefault(pid, {})

    def _save_owner(self):
        if self.owner_problem:  # never over a damaged record of the owner's decisions
            raise PluginError("not_ready", f"plugins are off: {self.owner_problem}")
        self._write("owner.json", self.owner)

    # --- finding them ---

    def folders(self):
        """The folders whose subfolders are plugins: the default one (always; made when missing) first, then the
        owner's own ([plugins] dirs), each once. -> [Path]."""
        out = [self.folder / INSTALLED]
        for d in self.policy.dirs:
            p = Path(d).expanduser()
            if p not in out:
                out.append(p)
        return out

    def scan(self):
        """Read the owner's folders: each manifest checked before any code runs. A plugin that can't be read is listed
        with its reason; nothing here ever stops the app."""
        found, problems = {}, []
        try:
            (self.folder / INSTALLED).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # (read as empty below)
        for root in self.folders():
            try:
                folders = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
            except OSError as e:
                problems.append({"folder": str(root), "why": f"can't be read ({type(e).__name__})"})
                continue
            for folder in folders:
                try:
                    if not (folder / "waudio-plugin.json").exists():
                        continue
                    m = load(folder)
                    fp = m.fingerprint()
                except ManifestError as e:
                    problems.append({"folder": str(folder), "why": str(e)})
                    continue
                except Exception as e:  # a manifest the checks didn't foresee: refused, never a crash
                    problems.append({"folder": str(folder), "why": f"{folder.name}: its manifest can't be read "
                                                                   f"({type(e).__name__})"})
                    continue
                if not m.fits_api():
                    problems.append({"folder": str(folder), "why": f"{m.name} was written for guideline {m.waudio_api}; "
                                                                   f"this {NAME} has {API}"})
                    continue
                if m.id in found:
                    problems.append({"folder": str(folder), "why": f"another plugin already has the id {m.id}"})
                    continue
                found[m.id] = Plugin(m, fp)
        with self.lock:
            stale = []
            for pid, p in self.plugins.items():
                if pid in found and p.fp == found[pid].fp:
                    found[pid] = p  # unchanged: it keeps its running process
                else:
                    stale.append(p)  # changed or gone: its process (and its token) ends
            self.plugins, self.problems = found, problems
        for p in stale:
            self._end(p)
            self._end_grants(p.m.id)  # an outside caller's grant was for the code the owner saw then
        keys = {f"plugin-problem-{hashlib.sha256(p['folder'].encode()).hexdigest()[:10]}": p for p in problems}
        for key in self.problem_keys - set(keys):
            self._clear(key)  # fixed, or its folder gone
        for key, p in keys.items():
            self._attention(key, p["why"], "Fix the plugin's manifest, or remove its folder from Settings → Plugins.")
        self.problem_keys = set(keys)
        self._parts_changed()
        return self.list()

    def _approval_of(self, m, fp):
        return {"fingerprint": fp, "uses": sorted(m.uses), "devices": sorted(m.devices),
                "actions": sorted(f"{a.id}:{a.kind}:{a.audible}:{a.changes_state}" for a in m.actions.values())}

    def _approved(self, pid, fp):
        a = self.approvals.get(pid)
        return a is not None and {k: v for k, v in a.items() if k not in ("at", "order", "declined")} == \
            self._approval_of(self.plugins[pid].m, fp)

    def state(self, pid):
        p = self.plugins[pid]
        if self.owner_problem or self.owner.get(pid, {}).get("off"):
            return "off"
        if pid not in self.approvals:
            return "needs approval"
        return "ready" if self._approved(pid, p.fp) else "changed"

    def granted_uses(self, pid):
        """What its process may use at the hub: its required uses, and the optional ones the owner didn't decline."""
        m = self.plugins[pid].m
        declined = self.approvals.get(pid, {}).get("declined", [])
        return [u for u in m.uses if u in m.required or u not in declined]

    def list(self):
        out = []
        placed = sorted((self._place(q), q) for q, x in self.plugins.items() if x.m.part is not None and self.state(q) == "ready")
        placed = [q for _, q in placed]
        for pid, p in self.plugins.items():
            m, mine = p.m, self.owner.get(pid, {})
            out.append({"id": pid, "name": m.name, "version": m.version, "description": m.description,
                        "private": m.private, "state": self.state(pid), "approved": pid in self.approvals,
                        "off": mine.get("off", ""), "uses": m.uses,
                        "required": m.required, "granted": self.granted_uses(pid) if pid in self.approvals else [],
                        "devices": m.devices,
                        "grants": {k: ("ask" if v == "ask-again" else v) for k, v in mine.get("grants", {}).items()},
                        "running": bool(p.process and p.process.running),
                        "actions": [{"id": a.id, "label": a.label, "kind": a.kind, "audible": a.audible,
                                     "changes_state": a.changes_state,
                                     "always": f"{pid}:{a.id}" in self.policy.always_allow} for a in m.actions.values()],
                        "settings": m.settings, "values": {**m.defaults(), **mine.get("settings", {})},
                        "process": bool(m.run),
                        "extension": m.part.adds() if m.part is not None else None,
                        "place": [placed.index(pid), len(placed)] if pid in placed else None})  # its part's, of the parts
        return out

    # --- Waudio for Chrome's parts (plan 8) ---

    def _place(self, pid):
        """Where its part (and tab) goes: where the owner moved it (Settings), else in the order approved, after those."""
        mine = self.owner.get(pid, {}).get("place")
        return (0, mine) if isinstance(mine, int) and not isinstance(mine, bool) else (1, self.approvals.get(pid, {}).get("order", 0))

    def move_part(self, pid, earlier):
        """Move a plugin's part one place earlier or later among the parts in Waudio for Chrome (its tab with it).
        Every part then has the owner's place, kept across an approval again and a restart. -> the parts' ids, in order."""
        order = [x[0] for x in self.parts()]
        if pid not in order:
            raise PluginError("not_ready", f"{self.plugins[pid].m.name if pid in self.plugins else pid} has no part in "
                                           f"{NAME} for Chrome now")
        i = order.index(pid)
        j = i - 1 if earlier else i + 1
        if 0 <= j < len(order):
            order[i], order[j] = order[j], order[i]
            for n, other in enumerate(order):
                self._owner(other)["place"] = n
            self._save_owner()
            self._parts_changed()
        return order

    def parts(self):
        """The parts to assemble: each approved, switched-on plugin's, as it was approved, in the owner's order
        (moved in Settings; by default the order they were approved). Its files are read anew here, never trusted from the last scan: the hash of what
        the copy must hold is taken first, then the plugin's fingerprint is checked against its approval, so a file
        changed since is either caught by the fingerprint or makes the copy differ from the hash (assemble refuses to
        build). -> [(plugin id, its name, part.Part, the part's files' hash)]."""
        from .assemble import Refused, part_hash
        plugins = dict(self.plugins)  # (a scan on another thread may change the listing meanwhile)
        out, self.part_problems = [], {}
        ready = []
        for pid, p in plugins.items():
            if p.m.part is None:
                continue
            try:
                state = self.state(pid)
            except KeyError:  # dropped by that scan just now
                continue
            if state == "ready":
                ready.append((self._place(pid), pid))
            elif state == "changed":  # approved once, changed since: its tab is gone until the owner approves again
                self.part_problems[pid] = "its files changed since it was approved"
        for _, pid in sorted(ready):
            p = plugins[pid]
            try:
                files = part_hash(p.m.part.folder)
                fp = p.m.fingerprint()
            except (OSError, ManifestError, Refused) as e:
                log.warning(f"plugins: {pid}'s part can't be read ({type(e).__name__}); left out")
                self.part_problems[pid] = f"its files can't be read ({type(e).__name__})"
                continue
            if not self._approved(pid, fp):  # changed since the last scan: left out; the next scan reads it whole
                self.part_problems[pid] = "its files changed since it was approved"
                continue
            out.append((pid, p.m.name, p.m.part, files))
        return out

    def _parts_changed(self):
        if self.on_parts is not None:
            try:
                self.on_parts()
            except Exception as e:  # never the end of an approval or a scan
                log.error(f"plugins: assembling {NAME} for Chrome failed ({type(e).__name__}: {e})")

    def part_message(self, pid, body):
        """An envelope from a plugin's part (Waudio for Chrome's link; core stamped the channel): to its process, as
        {"part": body}, only while it is approved, on and its part declares native (its process started if need be)."""
        p = self.plugins.get(pid)
        if p is None or p.m.part is None or not p.m.part.native or self.state(pid) != "ready":
            return False
        proc = self._process(pid)
        with proc.lock:
            proc._write({"part": body})
        proc.last_used = time.monotonic()
        return True

    # --- the owner's decisions ---

    def approve(self, pid, decline=()):
        """Approve the plugin as it is now (its fingerprint, uses, devices and actions), declining any of its optional
        uses; its hub caller gets what was granted (the owner's cap kept)."""
        p = self.plugins[pid]
        fp = p.m.fingerprint()
        if fp != p.fp:  # the owner would approve a manifest they haven't seen
            raise PluginError("user", f"{p.m.name} changed since it was listed: look again (rescan) before approving")
        bad = [u for u in decline if u not in p.m.optional or u in p.m.required]
        if bad:
            raise PluginError("user", f"only an optional use can be declined: not {', '.join(bad)}")
        if self.hub is not None and getattr(self.hub.callers, "problem", None):
            raise PluginError("not_ready", f"the hub's callers can't be read ({self.hub.callers.problem}): fix that "
                                           f"first (Settings → Hub → Who can use it), so no caller of yours is lost")
        self._end(p)  # a new approval: a fresh process with what is granted now
        self._end_grants(pid)  # and no grant given for what it was before
        with p.lock:
            uses = [u for u in p.m.uses if u in p.m.required or u not in decline]
            if self.hub is not None:  # the hub first: a refusal there leaves nothing half done
                name = f"plugin.{pid}"
                try:
                    if not self.hub.callers.set_services(name, uses):
                        self.hub.callers.add(name, kind="plugin", services=uses, daily_calls=self.policy.daily_calls)
                        self.hub.callers.rotate(name)  # no token until its process starts
                except Exception as e:
                    raise PluginError("fatal", f"the hub refused {p.m.name}'s caller: {e}") from None
            p.fp = fp
            self.approvals[pid] = {**self._approval_of(p.m, fp), "declined": sorted(decline),
                                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "order": time.time_ns()}
            self._write("approvals.json", self.approvals)
            self._owner(pid).pop("off", None)
            self._save_owner()
            p.crashes = []
        self._clear(f"plugin-{pid}")
        self._parts_changed()
        return self.state(pid)

    def turn_off(self, pid, why="turned off by the owner"):
        """Off (kept across restarts): its process ends and its token is worth nothing."""
        self._owner(pid)["off"] = why
        self._save_owner()
        self._end(self.plugins[pid])
        self._end_grants(pid)
        self._parts_changed()

    def turn_on(self, pid):
        self._owner(pid).pop("off", None)
        self._save_owner()
        self.plugins[pid].crashes = []
        self._clear(f"plugin-{pid}")
        self._parts_changed()
        return self.state(pid)

    def forget(self, pid):
        """Withdraw the approval, its hub caller and everything the owner decided for it (grants, settings, off). The
        approval goes first: a start asked for meanwhile is refused."""
        with self.plugins[pid].lock:
            self.approvals.pop(pid, None)
            self._write("approvals.json", self.approvals)
        self._end(self.plugins[pid])
        self.owner.pop(pid, None)
        self._save_owner()
        if self.hub is not None:
            self.hub.callers.remove(f"plugin.{pid}")
        self._end_grants(pid)
        self._parts_changed()

    def set_settings(self, pid, values):
        """The owner's values for the plugin's settings (checked against its schema); its process restarts with them."""
        try:
            full = check_settings(self.plugins[pid].m.settings, values)
        except ManifestError as e:
            raise PluginError("user", str(e)) from None
        m = self.plugins[pid].m
        self._owner(pid)["settings"] = {k: v for k, v in full.items() if m.settings[k].get("default") != v}
        self._save_owner()
        self._end(self.plugins[pid])
        return {**m.defaults(), **self._owner(pid)["settings"]}

    def grant(self, pid, permission, answer="always"):
        """The owner's answer to a permission beyond the manifest ("mic-exclusive", the measurement lease): "always",
        "once" (this time only: the next lease), or "no" (then it isn't asked again until the owner changes it)."""
        if permission not in GRANTS:
            raise PluginError("user", f"a plugin may be granted {', '.join(GRANTS)}: not {permission!r}")
        if answer not in ANSWERS:
            raise PluginError("user", f"the answer is {', '.join(ANSWERS)}: not {answer!r}")
        if permission == "mic-exclusive" and "mic" not in self.plugins[pid].m.devices:
            raise PluginError("user", f"{self.plugins[pid].m.name} didn't declare the mic")
        grants = dict(self._owner(pid).get("grants", {}))
        grants[permission] = answer
        self._owner(pid)["grants"] = grants
        self._save_owner()
        self._clear(f"plugin-{pid}-{permission}")
        if answer == "no":
            self.devices.release("mic", f"plugin.{pid}", exclusive_only=True)  # a shared listen may go on
        return {k: ("ask" if v == "ask-again" else v) for k, v in grants.items()}

    def _granted(self, pid, permission):
        """-> "yes" (and a "once" used up), "no" (the owner said no), or "ask"."""
        grants = self._owner(pid).get("grants", {})
        answer = grants.get(permission) if isinstance(grants, dict) else None
        if answer == "once":
            grants[permission] = "ask-again"
            self._save_owner()
            return "yes"
        return {"always": "yes", "no": "no"}.get(answer, "ask")

    # --- its process ---

    def _process(self, pid):
        p = self.plugins[pid]
        if not p.m.run:
            raise PluginError("not_ready", f"{p.m.name} has no process of its own: its part runs in {NAME} for Chrome")
        if self.closed.is_set():
            raise PluginError("not_ready", f"{NAME} is quitting")
        with p.lock:
            state = self.state(pid)
            if state == "ready" and not (p.process is not None and p.process.running):
                fp = p.m.fingerprint()  # changed since the scan? then not without the owner's new approval
                if fp != p.fp:
                    p.fp = fp
                    state = "changed"
            if state != "ready":
                raise PluginError("denied", f"{p.m.name} " + ("changed since you approved it" if state == "changed"
                                                              else f"is {state}") + ": see Settings → Plugins")
            if p.process is not None and p.process.running:
                return p.process
            old = p.process
            if old is not None and getattr(old, "proc", None) is not None and not old.handled.wait(END_WAIT_S):
                # its exit not handled yet (a crash takes its process group with it first): a new process now would
                # make that end a late one, so its crash would go uncounted and its leases stay held
                raise PluginError("not_ready", f"{p.m.name} is still ending; try again in a moment")
            wait = p.restart_at - self.clock()
            if wait > 0:
                raise PluginError("not_ready", f"{p.m.name} crashed a moment ago; it starts again in {wait:.0f} s")
            data = self.folder / "data" / pid
            data.mkdir(parents=True, exist_ok=True)
            try:
                set_aside_compiled(p.m.folder, data)  # a run that ignores PYTHON* (-I, -E) finds no compiled file either
            except OSError as e:
                raise PluginError("not_ready", f"{p.m.name}'s __pycache__ couldn't be set aside before it starts: {e}")
            p.token = self.hub.callers.rotate(f"plugin.{pid}") if self.hub is not None else ""
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", ""),
                   "LANG": os.environ.get("LANG", "en_US.UTF-8"), "TMPDIR": tempfile.gettempdir(),
                   **({"SSH_AUTH_SOCK": os.environ["SSH_AUTH_SOCK"]} if os.environ.get("SSH_AUTH_SOCK")
                      and any(d.startswith("board:") for d in p.m.devices) else {}),  # a board's plugin only (ssh)
                   "PYTHONDONTWRITEBYTECODE": "1",  # nothing compiled is written, and none is read: a fresh empty
                   "PYTHONPYCACHEPREFIX": (prefix := tempfile.mkdtemp(prefix="plugin-pyc-")),  # folder of the host's
                   "WAUDIO_HUB_URL": self.hub_url, "WAUDIO_PLUGIN_DIR": str(p.m.folder),
                   "WAUDIO_PLUGIN_DATA": str(data), "WAUDIO_APP": NAME.lower()}
            proc = PluginProcess(p.m, env, on_request=lambda req, pid=pid: self._request(pid, req),
                                 on_end=lambda proc, cause, code, pid=pid: self._ended(pid, proc, cause, code))
            proc.pyc_prefix = prefix  # the host's own empty folder for this run: removed when the run ends
            p.process = proc
            try:
                proc.start({"waudio_api": API, "token": p.token or "",
                            "granted": {"uses": self.granted_uses(pid), "devices": p.m.devices},
                            "settings": {**p.m.defaults(), **self.owner.get(pid, {}).get("settings", {})}})
            except PluginError:
                self._revoke(pid)  # a start that failed: its token worth nothing
                if getattr(proc, "proc", None) is None:  # it never ran, so no end will clear its folder: done here
                    shutil.rmtree(prefix, ignore_errors=True)
                raise
            return proc

    def _ended(self, pid, proc, cause, code):
        """Every end of a plugin's process, however it came: its token voided, its leases and its mic stream ended; a
        crash, a hang or a missing hello also counts toward its crash budget. An end of an earlier process (a late
        exit) touches nothing of the current one."""
        shutil.rmtree(getattr(proc, "pyc_prefix", ""), ignore_errors=True) if getattr(proc, "pyc_prefix", "") else None
        p = self.plugins.get(pid)
        if p is None or p.process is not proc:
            return
        self._revoke(pid)
        self._cut_mic(p)
        self.devices.release_all(f"plugin.{pid}")
        if cause in ("crashed", "hung", "no hello"):
            self._crashed(pid, f"{cause} (code {code})")

    def _crashed(self, pid, how):
        p = self.plugins[pid]
        now = self.clock()
        p.crashes = [t for t in p.crashes if now - t < CRASH_WINDOW_S] + [now]
        p.restart_at = now + RESTART_AFTER_S
        log.warning(f"plugin {pid} {how}; crash {len(p.crashes)} in {CRASH_WINDOW_S:g} s")
        if len(p.crashes) >= CRASHES:
            why = f"it crashed {len(p.crashes)} times in {CRASH_WINDOW_S / 60:g} minutes"
            self._attention(f"plugin-{pid}", f"{p.m.name} was turned off: {why}",
                            "Look at its log, then turn it on again in Settings → Plugins.")  # listed before it shows off
            self._owner(pid)["off"] = why
            self._save_owner()

    def _revoke(self, pid):
        """Its token is worth nothing from now on (a new one is made when its process starts again)."""
        p = self.plugins.get(pid)
        if p is not None:
            p.token = None
        if self.hub is not None:
            self.hub.callers.rotate(f"plugin.{pid}")

    def _end(self, p):
        """Its process stopped, its token voided, its leases (and its mic stream) ended. Never at the same time as a
        start of its process (its lock)."""
        with p.lock:
            if p.process is not None:
                p.process.stop()
            self._revoke(p.m.id)
            self._cut_mic(p)
            self.devices.release_all(f"plugin.{p.m.id}")

    def _stop(self, pid):
        p = self.plugins.get(pid)
        if p is not None:
            self._end(p)

    def stop_idle(self):
        """Stop the plugins unused for idle_stop_s (never one with a call in hand), and end the leases that ran out."""
        self.devices.expire()
        with self.lock:
            busy = {j["plugin"] for j in self.jobs.values() if not j["done"]}
        for pid, p in list(self.plugins.items()):
            proc = p.process
            if proc is not None and proc.running and not proc.pending and pid not in busy \
                    and time.monotonic() - proc.last_used > self.policy.idle_stop_s:  # (the process's own clock)
                self._stop(pid)

    def close(self):
        """Every plugin stopped at once (each within its own bounded ladder), then its mic sockets' folder removed
        (the host's own, as each plugin run's compiled-files folder is)."""
        self.closed.set()
        stops = [threading.Thread(target=self._end, args=(p,), daemon=True) for p in list(self.plugins.values())]
        for t in stops:
            t.start()
        for t in stops:
            t.join(20)
        with self._sockets_lock:
            folder, self._sockets = self._sockets, None
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    @property
    def sockets(self):
        """The folder of its mic sockets (short: a Unix socket's path has a length limit), made when first needed."""
        with self._sockets_lock:
            if self.closed.is_set():  # closing: none made after its clean-up (a mic stream asked for now is refused)
                raise OSError("the host is closing")
            if self._sockets is None:
                self._sockets = Path(tempfile.mkdtemp(prefix="wp-"))
            return self._sockets

    # --- calls ---

    def page(self, pid):
        """Its status, as a page."""
        try:
            return check_page(self._process(pid).call("status", {}, QUICK_S))
        except ValueError as e:
            raise PluginError("fatal", f"{self.plugins[pid].m.name} answered in a shape {NAME} doesn't take: {e}") from None

    def check(self, pid):
        try:
            return check_page(self._process(pid).call("check", {}, QUICK_S))
        except ValueError as e:
            raise PluginError("fatal", f"{self.plugins[pid].m.name} answered in a shape {NAME} doesn't take: {e}") from None

    def gate(self, pid, aid, confirmed):
        """None if the action may run now, else the PluginError saying why not (the owner's settings decide)."""
        m = self.plugins[pid].m
        a = m.actions.get(aid)
        if a is None:
            return PluginError("user", f"{m.name} has no action {aid!r}")
        if a.audible and self.policy.quiet(self.local_time()):
            return PluginError("denied", f"“{a.label}” makes sound, and it is quiet hours ({self.policy.quiet_hours})")
        if a.changes_state and not confirmed and f"{pid}:{aid}" not in self.policy.always_allow:
            return PluginError("denied", f"“{a.label}” changes something: it needs your yes")
        return None

    def run_for(self, pid, aid, params, caller, prompt, still=lambda: True, may_ask=lambda: None, by=None):
        """An action asked for from outside, by a caller of the hub's (a session grant, or one the owner gave
        plugin:<id>): the same gates as the owner's own run, except that an action that changes something (and isn't
        always allowed) asks the owner now, in prompt's dialog (grants.OwnerPrompt): it runs only on their Allow, and
        only if the caller may still call (still(): its grant not revoked or ended meanwhile). A caller never says yes
        for the owner."""
        from ..hub.grants import ASK_S, SHOWN, fits, shown
        if pid not in self.plugins:
            raise PluginError("user", f"no plugin {pid}")
        refused = self.gate(pid, aid, confirmed=True)  # every refusal but the yes itself comes first (quiet hours…)
        if refused is not None:
            raise refused
        m = self.plugins[pid].m
        if self.state(pid) != "ready":  # never ask the owner about an action that can't run
            raise PluginError("denied", f"{m.name} is {self.state(pid)}: see Settings → Plugins")
        a = m.actions[aid]
        yes, owner = False, None
        if a.changes_state and f"{pid}:{aid}" not in self.policy.always_allow:
            what = ", ".join(f"{k}: {v}" for k, v in (params or {}).items()) or "nothing more"
            if not fits(what):
                raise PluginError("user", f"params too long to show the owner whole (over {SHOWN} characters)")
            paused = may_ask()  # (None, or why the owner isn't asked now: their No's to this caller)
            if paused:
                raise PluginError("denied", paused)
            name = shown(m.name, 80)
            answer = prompt.ask(name, f"“{shown(caller, 40)}” asks {name} to: {shown(a.label, 80)} ({aid})\n\n"
                                      f"Its params, as the program sent them: [{shown(what, SHOWN)}]\n\n"
                                      f"Allow this once?", ASK_S, remember=a.remember or None)
            if answer not in (True, "remember"):
                e = PluginError("denied", f"“{a.label}” changes something, and the owner didn't allow it"
                                if answer is False else f"“{a.label}” changes something, and the owner couldn't be asked")
                e.owner_no = answer is False  # (the hub counts a grant's No's, the owner's own only: enough end it)
                raise e
            if not still():
                raise PluginError("denied", "the caller's grant ended while the owner was asked")
            if pid not in self.plugins or self.plugins[pid].m is not m:  # gone or changed while the owner was asked
                raise PluginError("denied", f"{m.name} changed while the owner was asked")
            yes = True
            owner = {"asked": True, "remember": answer == "remember"}
        return self.run(pid, aid, confirmed=yes, params=params, by=by or caller, owner=owner)

    def run(self, pid, aid, confirmed=False, params=None, by="", owner=None):
        """An action (answered when done) or a job (-> its job id at once; progress in jobs). owner: what the plugin is
        told of the owner's answer, {"asked", "remember"}: asked only when the Allow dialog was shown and the owner
        pressed an Allow button (run_for), never for an always-allowed action or the owner's own run."""
        owner = {"asked": bool(owner and owner.get("asked")), "remember": bool(owner and owner.get("remember"))}
        refused = self.gate(pid, aid, confirmed)
        if refused is not None:
            raise refused
        a = self.plugins[pid].m.actions[aid]
        proc = self._process(pid)
        if a.kind == "action":
            try:
                return check_done(proc.call(f"action:{aid}", params or {}, a.limit_s, owner=owner))
            except ValueError as e:
                raise PluginError("fatal", f"{self.plugins[pid].m.name} answered in a shape {NAME} doesn't take: {e}") from None
        with self.lock:
            self.job_seq += 1
            jid = f"{pid}:{aid}:{self.job_seq}"
            done = [k for k, j in self.jobs.items() if j["done"]]
            for k in done[:max(0, len(done) - KEEP_JOBS + 1)]:
                del self.jobs[k]
            job = {"plugin": pid, "action": aid, "by": by, "progress": 0.0, "message": "starting", "done": False,
                   "result": None,
                   "cancel": threading.Event()}
            self.jobs[jid] = job

        def progress(p):
            job.update(check_progress(p))

        def work():
            try:
                job["result"] = check_done(proc.call(f"job:{aid}", params or {}, a.limit_s, job=True,
                                                     on_progress=progress, cancel=job["cancel"], owner=owner))
            except PluginError as e:
                job["result"] = {"ok": False, "message": str(e), "kind": e.kind}
            except ValueError as e:
                job["result"] = {"ok": False, "message": f"an answer in a shape {NAME} doesn't take: {e}"}
            job["done"] = True

        threading.Thread(target=work, daemon=True, name=f"job {jid}").start()
        return {"job": jid}

    def job(self, jid):
        j = self.jobs.get(jid)
        return None if j is None else {k: v for k, v in j.items() if k != "cancel"}

    def cancel(self, jid):
        """The owner's Cancel: the job's cancel ladder starts, and the plugin's leases end now (a lease ends on cancel)."""
        j = self.jobs.get(jid)
        if j is not None:
            j["cancel"].set()
            self.devices.release_all(f"plugin.{j['plugin']}")

    # --- what a plugin asks of the host ---

    def _request(self, pid, req):
        p = self.plugins[pid]
        kind = req.get("request")
        if kind == "lease" and self.state(pid) != "ready":  # forgotten, off or changed meanwhile
            return {"error": {"kind": "denied", "message": f"{p.m.name} is {self.state(pid)}"}}
        holder = f"plugin.{pid}"
        if kind == "lease":
            device = str(req.get("device"))
            family = device if device.startswith("board:") else device.split(":")[0]
            if family not in p.m.devices:
                return {"error": {"kind": "denied", "message": f"{p.m.name} didn't declare {device} (its manifest's devices)"}}
            exclusive = req.get("exclusive") is True
            if family in OUTPUTS and self.policy.quiet(self.local_time()):
                return {"error": {"kind": "denied", "message": f"{device} makes sound, and it is quiet hours "
                                                               f"({self.policy.quiet_hours})"}}
            if device == "mic" and exclusive:
                answer = self._granted(pid, "mic-exclusive")
                if answer != "yes":
                    if answer == "ask":  # asked late, once: after the owner's No it isn't put to them again
                        self._attention(f"plugin-{pid}-mic-exclusive", f"{p.m.name} asks for the microphone alone (a "
                                        f"measurement: no other reader, your dictation waits)",
                                        "Allow it always, this time only, or not, in Settings → Plugins.")
                    return {"error": {"kind": "denied", "message": "the microphone alone needs your yes (Settings → "
                                                                   f"Plugins → {p.m.name})" if answer == "ask" else
                                      "you said no to the microphone alone"}}
            try:
                priority = req.get("priority", 0)
                priority = max(0, min(PRIORITY_MOST, priority)) if isinstance(priority, int) and not isinstance(
                    priority, bool) else 0  # the host's range, never the plugin's
                seconds = req.get("seconds")
                seconds = float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) \
                    and seconds > 0 else None
                lease = self.devices.lease(device, holder, exclusive, priority, seconds)
            except KeyError:
                return {"error": {"kind": "user", "message": f"there is no device {device!r} here"}}
            except dev.Busy as e:
                return {"error": {"kind": "not_ready", "message": str(e)}}
            out = {"result": lease.to_dict(self.clock())}
            if device == "mic" and req.get("stream") and "mic" in self.streams:
                try:
                    out["result"]["stream"] = self._mic_socket(p)
                except OSError as e:
                    self.devices.release("mic", holder)
                    return {"error": {"kind": "fatal", "message": f"the mic stream can't be opened ({type(e).__name__})"}}
            return out
        if kind == "release":
            self.devices.release(req.get("device"), holder)
            return {"result": {"released": req.get("device")}}
        if kind == "part":
            if p.m.part is None or not p.m.part.native:
                return {"error": {"kind": "denied", "message": f"{p.m.name} has no part that takes messages (its "
                                                               f"part.json: \"native\": true)"}}
            if self.state(pid) != "ready":
                return {"error": {"kind": "denied", "message": f"{p.m.name} is {self.state(pid)}"}}
            n = self.links.send(f"plugin:{pid}", req.get("body")) if self.links is not None else 0
            if not n:
                return {"error": {"kind": "not_ready", "message": f"{NAME} for Chrome isn't connected"}}
            return {"result": {"sent": n}}
        return {"error": {"kind": "user", "message": f"the host answers lease, release and part, not {kind!r}"}}

    def _mic_socket(self, p):
        """A Unix socket of its own, where it reads the mic stream while it holds the mic (one reader)."""
        path = self.sockets / f"{hashlib.sha256(p.m.id.encode()).hexdigest()[:12]}.sock"
        if len(str(path)) > 100:
            raise OSError("the socket's path is too long")
        if path.exists():
            path.unlink()
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        os.chmod(path, 0o600)
        srv.listen(1)
        stream = self.streams["mic"]

        def serve():
            srv.settimeout(10)
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            finally:
                srv.close()
            proc = p.process
            if proc is None or proc.proc is None or not dev.from_group(conn, proc.proc.pid):
                conn.close()  # not the plugin's own process: never another's ears
                return
            with self.mic_lock:
                if not self.devices.holds("mic", f"plugin.{p.m.id}"):  # its lease ended before it connected
                    conn.close()
                    return
                self._cut_mic_locked(p)
                p.mic = conn
                stream.add(conn)

        threading.Thread(target=serve, daemon=True).start()
        return str(path)

    def _cut_mic(self, p):
        with self.mic_lock:
            self._cut_mic_locked(p)

    def _cut_mic_locked(self, p):
        conn, p.mic = p.mic, None
        if conn is not None and "mic" in self.streams:
            self.streams["mic"].remove(conn)

    def _lease_ended(self, holder, device):
        """A lease ended (released, ran out, the device gone): what came with it ends too."""
        p = self.plugins.get(holder.removeprefix("plugin.")) if holder.startswith("plugin.") else None
        if p is not None and device == "mic":
            self._cut_mic(p)

    def _release_request(self, holder, device, asker):
        pid = holder.removeprefix("plugin.")
        p = self.plugins.get(pid)
        if p is not None and p.process is not None and p.process.running:
            with p.process.lock:
                try:
                    p.process._write({"release_request": {"device": device, "by": asker}})
                except PluginError:
                    pass

    @staticmethod
    def warn_tokens(hub):
        """With [hub] tokens = "local" a plugin's uses aren't enforced: said on the hub's list (and gone otherwise, and
        while the hub is switched off: then nothing can call it)."""
        if hub.settings.tokens == "local" and getattr(hub.settings, "on", True):
            hub.attention.set("plugins-tokens-local", "With [hub] tokens = \"local\", any program on this Mac may call "
                              "the hub without a token, plugins too: a plugin's uses aren't enforced",
                              "Set tokens to \"required\" in Settings → Hub → Who can use it.")
        else:
            hub.attention.clear("plugins-tokens-local")

    def _link(self, hub):
        """What the hub asks of the host: quiet hours (it refuses a plugin's sound then too), and which plugins a
        session grant may name (approved and on)."""
        hub.quiet = lambda: self.policy.quiet(self.local_time())
        hub.plugins = self
        grants = getattr(hub, "grants", None)
        if grants is not None:
            grants.prompt.fn = self.ask_owner  # the owner's Allow / Deny (platforms ask_owner; None: always No)
            grants.describe = lambda pid: (self.plugins[pid].m.name if pid in self.plugins
                                           and self.state(pid) == "ready" else None)
            grants.on_allow = self._tell_granted

    def _tell_granted(self, pid, asker):
        """The owner allowed a session grant for the plugin: it hears {"granted": {"by": asker}} (its process
        started if need be), e.g. so it gets ready before the first action."""
        if pid not in self.plugins or self.state(pid) != "ready":
            return
        proc = self._process(pid)
        with proc.lock:
            proc._write({"granted": {"by": asker}})

    def _end_grants(self, pid):
        grants = getattr(self.hub, "grants", None) if self.hub is not None else None
        if grants is not None:
            grants.revoke_plugin(pid)

    def repoint(self, hub):
        """The app's hub started again (a setting changed, the same port): its callers file is the same, so the
        plugins' runs and tokens go on; only the hub object the host talks to changes. The plugins' problems on the
        old hub's list stay on the new one's (they are set once, when they happen)."""
        for item in self.hub.attention.list():
            if item["key"].startswith("plugin"):
                hub.attention.put(item)  # as it was, since when included
        self.hub = hub
        self.warn_tokens(hub)  # about the new hub's tokens setting
        self._link(hub)  # (a new hub's grants start empty: a restart of the hub ends every session grant)

    def name_of(self, holder):
        """A lease holder as the owner knows it: a plugin's name ("plugin.<id>" -> its manifest's name)."""
        p = self.plugins.get(holder.removeprefix("plugin.")) if holder.startswith("plugin.") else None
        return p.m.name if p is not None else holder

    # --- the owner's list ---

    def _attention(self, key, what, fix):
        if self.hub is not None:
            self.hub.attention.set(key, what, fix)

    def _clear(self, key):
        if self.hub is not None:
            self.hub.attention.clear(key)
