"""A plugin's extension part (docs/plugins.md, "An extension part"; plan 8): what it adds to Waudio for Chrome, read
from its part.json and checked whole before anything of it is assembled. A mistake is refused with a reason that names
it, and so is an unknown key (a typo never passes silently).

Waudio for Chrome is one extension. Its core (browser/) holds Waudio's own tabs; each approved, switched-on plugin's
part is added to an assembled copy (assemble.py): its popup tab, one background module, its content scripts, its rule
sets, its pages. A part runs inside the one extension with all of its combined permissions: there is no browser sandbox
between parts, so the guard is the owner's approval of exactly this code (the plugin's fingerprint covers the part)."""
import json, re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .. import NAME

FILE = "part.json"
KEYS = {"tab", "background", "content_scripts", "rules", "dynamic_rules", "session_rules", "permissions",
        "host_permissions", "web_accessible_resources", "inbound", "native"}
TAB_KEYS = {"label", "page"}
SCRIPT_KEYS = {"js", "css", "matches", "exclude_matches", "world", "run_at", "all_frames", "match_about_blank"}
RULE_KEYS = {"id", "path", "enabled"}
WAR_KEYS = {"resources", "matches"}
RULE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PERMISSION = re.compile(r"^[a-zA-Z][a-zA-Z.]{1,60}$")
# what a part may never add: the extension's own identity and entry points are core's alone (a second background or
# popup, another key or name), and these permissions have no place in Waudio for Chrome
# names the assembled copy leaves out (assemble.py): a part's file there would be missing from Waudio for Chrome
SKIPPED = {"_metadata", "test-out", "tools", "node_modules", "__pycache__", ".DS_Store", "package.json", "README.md"}
REFUSED_PERMISSIONS = {"background", "nativeMessaging"}  # a part's native messages go over core's one link (native)
HOST_PERMISSION = re.compile(r"^(<all_urls>|(\*|https?|wss?|file|ftp)://[^\s]+/[^\s]*)$")
MATCH = HOST_PERMISSION
MOST_DYNAMIC = 30000  # Chrome's MAX_NUMBER_OF_DYNAMIC_RULES (all parts together: the assembler checks the sum)
MOST_SESSION = 5000  # Chrome's MAX_NUMBER_OF_SESSION_RULES
MOST_ITEMS = 200  # content scripts, rule sets, resources: a part is a handful of each
LISTENERS = ("runtime.onMessage", "runtime.onConnect", "onMessageExternal", "onConnectExternal",
             "onUserScriptMessage", "onUserScriptConnect")  # how a part could hear others, when it said it won't


class PartError(ValueError):
    pass


@dataclass
class Part:
    plugin: str  # the plugin's id: its files go to plugins/<id>/ in the assembled extension
    folder: Path  # the part's own folder (where part.json is); every path below is inside it
    tab: dict = None  # {"label", "page"} or None
    background: str = None
    content_scripts: list = field(default_factory=list)
    rules: list = field(default_factory=list)  # [{"id", "path", "enabled"}]
    dynamic_rules: int = 0
    session_rules: int = 0
    permissions: list = field(default_factory=list)
    host_permissions: list = field(default_factory=list)
    web_accessible_resources: list = field(default_factory=list)
    inbound: str = "messages"
    native: bool = False

    def adds(self):
        """What it adds to the one extension, in the words the owner reads at approval."""
        out = list(self.permissions) + [("all sites" if h == "<all_urls>" else h) for h in self.host_permissions]
        if self.tab:
            out.append(f"a tab “{self.tab['label']}”")
        if self.content_scripts:
            out.append(f"{len(self.content_scripts)} page script set(s)")
        if self.rules:
            out.append(f"{len(self.rules)} rule set(s)")
        if self.native:
            out.append("messages with its own process")
        return out


def _path(where, folder, value, what, suffixes=None, own=True):
    """A file of the part's, named by a path inside its folder (never outside it; never part.json itself, own: a
    file of the part's rather than the manifest's pointer to its part.json)."""
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise PartError(f"{where}: {what} must be a path inside the part's folder")
    p = PurePosixPath(value)
    if ".." in p.parts or p.parts[0] in ("", ".") or (own and p.name == FILE):
        raise PartError(f"{where}: {what} {value!r} must be a path inside the part's folder")
    if own and (set(p.parts) & SKIPPED or any(x.startswith("._") for x in p.parts)):
        raise PartError(f"{where}: {what} {value!r} is in a folder or file the extension leaves out "
                        f"({', '.join(sorted(SKIPPED))})")
    real = (Path(folder) / p)
    try:
        inside = real.resolve().is_relative_to(Path(folder).resolve())
    except OSError:
        inside = False
    if not inside:
        raise PartError(f"{where}: {what} {value!r} leads outside the part's folder")
    if not real.is_file():
        raise PartError(f"{where}: {what} {value!r} isn't a file in the part's folder")
    if suffixes and p.suffix not in suffixes:
        raise PartError(f"{where}: {what} {value!r} must be a {' or '.join(suffixes)} file")
    return str(p)


def _list(where, data, key, check):
    v = data.get(key, [])
    if not isinstance(v, list) or len(v) > MOST_ITEMS:
        raise PartError(f"{where}: {key} must be a list (at most {MOST_ITEMS})")
    return [check(x) for x in v]


def _strings(where, v, what, pattern=None):
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
        raise PartError(f"{where}: {what} must be a list of text")
    if pattern is not None:
        bad = [x for x in v if not pattern.match(x)]
        if bad:
            raise PartError(f"{where}: {what}: {bad[0]!r} isn't one")
    return list(v)


def load(plugin, path):
    """The plugin's part.json (path: inside the plugin's folder) -> Part, or PartError naming what is wrong."""
    path = Path(path)
    where = f"{plugin}'s {FILE}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PartError(f"{plugin}: its manifest names {path.name}, which isn't there") from None
    except (ValueError, UnicodeDecodeError) as e:
        raise PartError(f"{where} isn't valid JSON ({e})") from None
    return parse(plugin, path.parent, data)


def parse(plugin, folder, data):
    where = f"{plugin}'s {FILE}"
    if not isinstance(data, dict):
        raise PartError(f"{where} must be a JSON object")
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise PartError(f"{where}: unknown key {', '.join(unknown)} (a part adds only {', '.join(sorted(KEYS))}; "
                        f"the extension's background, popup, key and name are {NAME}'s)")
    part = Part(plugin, Path(folder))
    if "tab" in data:
        t = data["tab"]
        if not isinstance(t, dict) or set(t) != TAB_KEYS:
            raise PartError(f"{where}: tab is {{\"label\", \"page\"}}")
        if not isinstance(t["label"], str) or not t["label"].strip() or len(t["label"]) > 24:
            raise PartError(f"{where}: the tab's label is text (1 to 24 characters)")
        part.tab = {"label": t["label"].strip(), "page": _path(where, folder, t["page"], "the tab's page", {".html"})}
    if "background" in data:
        part.background = _path(where, folder, data["background"], "background", {".js", ".mjs"})

    def script(s):
        if not isinstance(s, dict) or set(s) - SCRIPT_KEYS or "matches" not in s or not (s.get("js") or s.get("css")):
            raise PartError(f"{where}: a content script has matches and js or css ({', '.join(sorted(SCRIPT_KEYS))})")
        out = {"matches": _strings(where, s["matches"], "a content script's matches", MATCH)}
        for k in ("js", "css"):
            if k in s:
                files = _strings(where, s[k], f"a content script's {k}")
                out[k] = [_path(where, folder, f, f"content script {k}", {f".{k}"} if k == "css" else {".js"})
                          for f in files]
        if "exclude_matches" in s:
            out["exclude_matches"] = _strings(where, s["exclude_matches"], "exclude_matches", MATCH)
        if "world" in s:
            if s["world"] not in ("ISOLATED", "MAIN"):
                raise PartError(f"{where}: a content script's world is ISOLATED or MAIN")
            out["world"] = s["world"]
        if "run_at" in s:
            if s["run_at"] not in ("document_start", "document_end", "document_idle"):
                raise PartError(f"{where}: run_at is document_start, document_end or document_idle")
            out["run_at"] = s["run_at"]
        for k in ("all_frames", "match_about_blank"):
            if k in s:
                if not isinstance(s[k], bool):
                    raise PartError(f"{where}: {k} is true or false")
                out[k] = s[k]
        return out

    part.content_scripts = _list(where, data, "content_scripts", script)
    seen = set()

    def ruleset(r):
        if not isinstance(r, dict) or set(r) != RULE_KEYS:
            raise PartError(f"{where}: a rule set is {{\"id\", \"path\", \"enabled\"}}")
        if not isinstance(r["id"], str) or not RULE_ID.match(r["id"]) or r["id"] in seen:
            raise PartError(f"{where}: rule set id {r['id']!r}: lower-case letters, digits, _ and -, each once")
        if not isinstance(r["enabled"], bool):
            raise PartError(f"{where}: rule set {r['id']}: enabled is true or false")
        seen.add(r["id"])
        return {"id": r["id"], "path": _path(where, folder, r["path"], f"rule set {r['id']}", {".json"}),
                "enabled": r["enabled"]}

    part.rules = _list(where, data, "rules", ruleset)
    for key, most in (("dynamic_rules", MOST_DYNAMIC), ("session_rules", MOST_SESSION)):
        v = data.get(key, 0)
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= most:
            raise PartError(f"{where}: {key} is how many rule ids it needs: 0 to {most}")
        setattr(part, key, v)
    if "permissions" in data:
        perms = _strings(where, data["permissions"], "permissions", PERMISSION)
        bad = sorted(set(perms) & REFUSED_PERMISSIONS)
        if bad:
            raise PartError(f"{where}: a part can't ask for {', '.join(bad)} (its messages with its own process go "
                            f"over {NAME}'s link: \"native\": true)")
        part.permissions = sorted(set(perms))
    if "host_permissions" in data:
        part.host_permissions = sorted(set(_strings(where, data["host_permissions"], "host_permissions",
                                                    HOST_PERMISSION)))

    def resource(w):
        if not isinstance(w, dict) or set(w) != WAR_KEYS:
            raise PartError(f"{where}: web_accessible_resources are [{{\"resources\", \"matches\"}}]")
        files = _strings(where, w["resources"], "resources")
        return {"resources": [_path(where, folder, f, "a web-accessible resource") for f in files],
                "matches": _strings(where, w["matches"], "a resource's matches", MATCH)}

    part.web_accessible_resources = _list(where, data, "web_accessible_resources", resource)
    inbound = data.get("inbound", "messages")
    if inbound not in ("messages", "none"):
        raise PartError(f"{where}: inbound is \"messages\" or \"none\"")
    part.inbound = inbound
    if inbound == "none":  # nothing may reach it: so its code adds no listener of its own (read, never run)
        for f in sorted(Path(folder).rglob("*")):
            if f.suffix in (".js", ".mjs") and f.is_file():
                text = f.read_text(encoding="utf-8", errors="replace")
                hit = next((w for w in LISTENERS if w in text), None)
                if hit:
                    raise PartError(f"{where}: inbound is \"none\", but {f.relative_to(folder)} listens with {hit}")
    native = data.get("native", False)
    if not isinstance(native, bool):
        raise PartError(f"{where}: native is true or false")
    part.native = native
    if not (part.tab or part.background or part.content_scripts or part.rules):
        raise PartError(f"{where}: a part adds a tab, a background module, content scripts or rule sets")
    if (part.dynamic_rules or part.session_rules or part.native or part.inbound == "none") and not part.background:
        raise PartError(f"{where}: rule ids, native messages and inbound need a background module")
    return part
