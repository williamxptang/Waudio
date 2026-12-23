"""A plugin's manifest (waudio-plugin.json, docs/plugins.md): read and checked whole before any of the plugin's code
runs. A mistake is refused with a reason that names it; an unknown key is refused (a typo never passes silently); a
plugin written for another guideline version is flagged and skipped, never crashed on."""
import hashlib, json, os, re, stat
from dataclasses import dataclass, field
from pathlib import Path

API = 1  # this guideline's version (docs/plugins.md); goes up only when a change breaks a plugin
FILE = "waudio-plugin.json"
STRINGS = "strings.json"  # optional: the texts the plugin shows, by key; the manifest names one as "@key"
ID = re.compile(r"^[a-z0-9][a-z0-9.-]{1,40}$")  # up to 41: its hub caller, "plugin.<id>", fits the hub's 48
ACTION_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
USES = ("asr", "tts", "ocr", "llm", "speak")
DEVICES = re.compile(r"^(mic|speaker|airplay|bluetooth|serial|board:[a-z0-9][a-z0-9_-]{0,31})$")
PYC = re.compile(r"^(?P<stem>[^.]+)\.[A-Za-z0-9_-]+(\.opt-\d)?\.pyc$")  # Python's own name for a compiled file


def compiled(top, name, root):
    """Whether top/name is a file Python compiled from a source beside its __pycache__ folder (stem.<tag>.pyc next to
    stem.py), in a folder that really is inside the plugin's own (root): the host sets those aside before each start, so
    none is ever read, and they are not part of the fingerprint. Anything else in a __pycache__, and every compiled file
    reached through a link to another folder (which the host doesn't touch), counts."""
    m = PYC.match(name)
    if Path(top).name != "__pycache__" or m is None or not (Path(top).parent / f"{m['stem']}.py").is_file():
        return False
    try:
        return Path(top).resolve().is_relative_to(Path(root).resolve())
    except OSError:
        return False


def skipped(name, names):
    """What Finder writes into a folder it opens, never a change of the plugin's: .DS_Store, and ._x beside its x
    (a ._x alone is a file of the plugin's, and counts)."""
    return name == ".DS_Store" or (name.startswith("._") and name[2:] in names)
MAX_FILES = 5000  # a plugin's folder holds its code, not its data
KINDS = {"action": 120.0, "job": 900.0}  # an action's and a job's time limit (the host's, never the plugin's)
QUICK_S = 15.0  # status and check
KEYS = {"id", "name", "version", "waudio_api", "description", "private", "run", "uses", "devices", "actions",
        "settings", "extension"}
ACTION_KEYS = {"id", "label", "kind", "audible", "changes_state"}
ACTION_OPTIONAL = {"remember"}  # the label of the Allow dialog's third button: "Allow, and remember this site"
SETTING_TYPES = {"string": str, "number": (int, float), "boolean": bool}
SETTING_KEYS = {"type", "title", "default", "enum", "format"}
FORMATS = {"hosts"}  # a string setting drawn as an editor: "hosts" = none ("") / all ("*") / a list of web hosts


class ManifestError(ValueError):
    pass


@dataclass
class Action:
    id: str
    label: str
    kind: str
    audible: bool
    changes_state: bool
    remember: str = ""  # the Allow dialog's remember button ("": none)

    @property
    def limit_s(self):
        return KINDS[self.kind]


@dataclass
class Manifest:
    folder: Path
    id: str
    name: str
    version: str
    waudio_api: str
    description: str
    private: bool
    run: list
    required: list
    optional: list
    devices: list
    actions: dict = field(default_factory=dict)  # id -> Action
    settings: dict = field(default_factory=dict)
    extension: str = ""  # its part.json, inside its folder ("": no extension part)
    part: object = None  # its checked extension part (part.Part), or None

    @property
    def uses(self):
        return self.required + [u for u in self.optional if u not in self.required]

    def fits_api(self, api=API):
        return api_in_range(api, self.waudio_api)

    def fingerprint(self):
        """A hash of every file in the plugin's folder, names and contents, the files behind links included: any change
        means a new approval. Read anew each time (at a scan and before its process starts). Its __pycache__ folders
        files Python compiles from its sources are left out (compiled()): Python writes them when the plugin's code is
        run or imported another way, and the host never lets them be read (see the host's start)."""
        h = hashlib.sha256()
        files = []
        for top, dirs, names in os.walk(self.folder, followlinks=True):
            dirs.sort()
            files += [Path(top) / n for n in sorted(names) if not skipped(n, names)
                      and not compiled(top, n, self.folder)]
            if len(files) > MAX_FILES:
                raise ManifestError(f"{self.folder.name}: over {MAX_FILES} files (keep data in WAUDIO_PLUGIN_DATA)")
        for p in files:
            h.update(str(p.relative_to(self.folder)).encode() + b"\0")
            try:
                if not stat.S_ISREG(os.stat(p).st_mode):  # a pipe or a device is never read (it could hang the scan)
                    h.update(b"\0not a file")
                    continue
                f_hash = hashlib.sha256()
                with open(p, "rb") as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        f_hash.update(block)
                h.update(f_hash.digest())
            except OSError:  # a broken link or an unreadable file: counted as such
                h.update(b"\0unreadable")
        return h.hexdigest()

    def defaults(self):
        return {k: v.get("default") for k, v in self.settings.items() if "default" in v}


def fits(value, kind):
    """Is value a setting of type kind (a bool is never a number)?"""
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, SETTING_TYPES[kind])


def check_settings(schema, values):
    """The owner's values for a plugin's settings, checked against its schema. -> the full set (defaults filled in),
    or ManifestError naming the wrong one."""
    if not isinstance(values, dict):
        raise ManifestError("settings are {key: value}")
    unknown = sorted(set(values) - set(schema))
    if unknown:
        raise ManifestError(f"no setting {', '.join(unknown)} (known: {', '.join(sorted(schema)) or 'none'})")
    out = {k: v.get("default") for k, v in schema.items() if "default" in v}
    for k, val in values.items():
        s = schema[k]
        if not fits(val, s["type"]) or ("enum" in s and val not in s["enum"]):
            raise ManifestError(f"{s.get('title', k)}: {val!r} isn't a {s['type']}"
                                + (f" from {', '.join(map(str, s['enum']))}" if "enum" in s else ""))
        out[k] = val
    return out


def api_in_range(api, spec):
    """Is guideline version api inside a range like ">=1,<2" or "1"?"""
    for part in [p.strip() for p in spec.split(",") if p.strip()]:
        m = re.match(r"^(>=|<=|>|<|==)?\s*(\d+)$", part)
        if not m:
            return False
        op, n = m.group(1) or "==", int(m.group(2))
        if not {">=": api >= n, "<=": api <= n, ">": api > n, "<": api < n, "==": api == n}[op]:
            return False
    return True


def load(folder):
    """folder/waudio-plugin.json -> Manifest, or ManifestError naming what is wrong."""
    folder = Path(folder)
    path = folder / FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"{folder.name}: no {FILE}") from None
    except (ValueError, UnicodeDecodeError) as e:
        raise ManifestError(f"{folder.name}: {FILE} isn't valid JSON ({e})") from None
    return parse(data, folder)


def parse(data, folder):
    where = Path(folder).name
    if not isinstance(data, dict):
        raise ManifestError(f"{where}: the manifest must be a JSON object")
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise ManifestError(f"{where}: unknown key {', '.join(unknown)} (known: {', '.join(sorted(KEYS))})")
    missing = sorted({"id", "name", "version", "waudio_api", "description", "private"} - set(data)
                     | ({"run"} - set(data) if "extension" not in data else set()))
    if missing:
        raise ManifestError(f"{where}: missing {', '.join(missing)}")

    strings = {}
    if (Path(folder) / STRINGS).exists():
        try:
            strings = json.loads((Path(folder) / STRINGS).read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as e:
            raise ManifestError(f"{where}: {STRINGS} isn't valid JSON ({type(e).__name__})") from None
        if not isinstance(strings, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in strings.items()):
            raise ManifestError(f"{where}: {STRINGS} is {{\"key\": \"text\"}}")

    def shown(v, what, most):
        """A text the owner sees: as written, or "@key" from strings.json."""
        if isinstance(v, str) and v.startswith("@"):
            if v[1:] not in strings:
                raise ManifestError(f"{where}: {what} names {v}, which {STRINGS} doesn't have")
            v = strings[v[1:]]
        if not isinstance(v, str) or not v.strip() or len(v) > most:
            raise ManifestError(f"{where}: {what} must be text (1 to {most} characters)")
        return v.strip()

    def text(key, most=200):
        v = data.get(key)
        if not isinstance(v, str) or not v.strip() or len(v) > most:
            raise ManifestError(f"{where}: {key} must be text (1 to {most} characters)")
        return v.strip()

    pid = text("id", 41)
    if not ID.match(pid):
        raise ManifestError(f"{where}: id {pid!r}: 2 to 41 lower-case letters, digits, . and - (it never changes)")
    version = text("version", 32)
    if not VERSION.match(version):
        raise ManifestError(f"{where}: version {data['version']!r} must be MAJOR.MINOR.PATCH")
    spec = text("waudio_api", 32)
    parts = [p.strip() for p in spec.split(",")]
    if not parts or not all(re.match(r"^(>=|<=|>|<|==)?\s*\d+$", p) for p in parts):
        raise ManifestError(f"{where}: waudio_api {spec!r} must look like \">=1,<2\"")
    run = data.get("run", [])
    if ("run" in data or "extension" not in data) and (
            not isinstance(run, list) or not run or not all(isinstance(c, str) and c for c in run)):
        raise ManifestError(f"{where}: run must be a list: the program and its arguments")
    private = data["private"]
    if not isinstance(private, bool):
        raise ManifestError(f"{where}: private must be true or false")
    uses = data.get("uses", {})
    if not isinstance(uses, dict) or set(uses) - {"required", "optional"}:
        raise ManifestError(f"{where}: uses must be {{\"required\": [...], \"optional\": [...]}}")
    required, optional = uses.get("required", []), uses.get("optional", [])
    for name, lst in (("required", required), ("optional", optional)):
        if not isinstance(lst, list) or any(not isinstance(u, str) or u not in USES for u in lst):
            raise ManifestError(f"{where}: uses.{name} may hold only {', '.join(USES)}")
    devices = data.get("devices", [])
    if not isinstance(devices, list) or not all(isinstance(d, str) and DEVICES.match(d) for d in devices):
        raise ManifestError(f"{where}: devices may hold only mic, speaker, airplay, bluetooth, serial, board:<id> "
                            f"(never a coarse \"audio\")")
    actions = {}
    if not isinstance(data.get("actions", []), list):
        raise ManifestError(f"{where}: actions must be a list of {{{', '.join(sorted(ACTION_KEYS))}}}")
    if data.get("actions") and not run:
        raise ManifestError(f"{where}: actions need a process to run them (run)")
    for a in data.get("actions", []):
        if not isinstance(a, dict) or set(a) - ACTION_KEYS - ACTION_OPTIONAL:
            raise ManifestError(f"{where}: an action has only {', '.join(sorted(ACTION_KEYS | ACTION_OPTIONAL))}")
        if set(ACTION_KEYS) - set(a):
            raise ManifestError(f"{where}: action {a.get('id')!r} needs {', '.join(sorted(ACTION_KEYS - set(a)))} "
                                f"(its flags too: the owner's settings decide from them)")
        if not isinstance(a["id"], str) or not ACTION_ID.match(a["id"]) or a["id"] in actions:
            raise ManifestError(f"{where}: action id {a['id']!r}: lower-case letters, digits, _ and -, each once")
        if not isinstance(a["kind"], str) or a["kind"] not in KINDS:
            raise ManifestError(f"{where}: action {a['id']}: kind {a['kind']!r} is action or job (its time limit "
                                f"is the host's: {', '.join(f'{k} {v:g} s' for k, v in KINDS.items())})")
        if not all(isinstance(a[k], bool) for k in ("audible", "changes_state")):
            raise ManifestError(f"{where}: action {a['id']}: audible and changes_state are true or false")
        if "remember" in a and not a["changes_state"]:
            raise ManifestError(f"{where}: action {a['id']}: remember is for an action that changes something (only "
                                f"those ask the owner)")
        if "remember" in a and isinstance(a["remember"], str) and \
                " ".join(a["remember"].split()).casefold() in ("allow", "allow once", "deny", "ok", "cancel"):
            raise ManifestError(f"{where}: action {a['id']}: remember {a['remember']!r} reads like the dialog's own "
                                f"buttons (Deny, Allow once); say what is remembered, e.g. \"Allow, and remember this site\"")
        actions[a["id"]] = Action(a["id"], shown(a["label"], f"action {a['id']}'s label", 80), a["kind"], a["audible"],
                                  a["changes_state"],
                                  shown(a["remember"], f"action {a['id']}'s remember", 40) if "remember" in a else "")
    settings = data.get("settings", {})
    if not isinstance(settings, dict):
        raise ManifestError(f"{where}: settings must be {{\"key\": {{\"type\", \"title\", \"default\"}}}}")
    settings = dict(settings)
    for k, v in list(settings.items()):
        if not isinstance(v, dict) or set(v) - SETTING_KEYS or not isinstance(v.get("type"), str) \
                or v["type"] not in SETTING_TYPES:
            raise ManifestError(f"{where}: setting {k!r}: type (string, number, boolean), title, default, enum, format")
        if "enum" in v and (not isinstance(v["enum"], list) or not v["enum"]
                            or not all(fits(x, v["type"]) for x in v["enum"])):
            raise ManifestError(f"{where}: setting {k!r}: enum is a list of {v['type']} values")
        if "default" in v and (not fits(v["default"], v["type"]) or ("enum" in v and v["default"] not in v["enum"])):
            raise ManifestError(f"{where}: setting {k!r}: its default isn't a {v['type']}"
                                + (" from its enum" if "enum" in v else ""))
        if "format" in v and (v["type"] != "string" or v["format"] not in FORMATS or "enum" in v):
            raise ManifestError(f"{where}: setting {k!r}: format is one of {', '.join(sorted(FORMATS))}, "
                                "for a string setting without an enum")
        if "title" in v:
            v = {**v, "title": shown(v["title"], f"setting {k!r}'s title", 80)}
            settings[k] = v
    extension, part = "", None
    if "extension" in data:
        from . import part as parts
        extension = data["extension"]
        try:
            extension = parts._path(where, folder, extension, "extension", {".json"}, own=False)
            part = parts.load(pid, Path(folder) / extension)
        except parts.PartError as e:
            raise ManifestError(str(e)) from None
        if part.native and not run:
            raise ManifestError(f"{where}: its part's native messages need a process to answer them (run)")
    return Manifest(Path(folder), pid, shown(data["name"], "name", 80), version, spec,
                    shown(data["description"], "description", 300), private,
                    list(run), list(required), list(optional), list(devices), actions, dict(settings),
                    extension, part)
