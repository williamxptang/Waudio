"""Waudio for Chrome, assembled (plan 8; docs/plugins.md, "An extension part"). A Chrome extension can't load code
from outside its own folder, so the extension Chrome loads is a copy: Waudio's core (browser/), with each approved,
switched-on plugin's part added under plugins/<id>/, their manifests merged, and two generated files that tell core
what was added (plugins.js for the service worker, parts.json for the popup's tabs).

A part that asks for what the merge can't do is refused with the reason, and the copy is built without it: Chrome's rule
budgets over all parts, a clash of names. Nothing is rebuilt when nothing changed (the stamp), so the extension reloads
only when a part really did.

    python -m waudio.plugins.assemble --out DIR [PLUGIN_FOLDER ...]   (for a plugin's own tests: no approval asked)
"""
import hashlib, json, os, shutil, stat, subprocess, sys, tempfile, time
from pathlib import Path

from .. import NAME
from .manifest import ManifestError, load
from .part import SKIPPED as SKIP  # not the extension's (a part's own files may not be there: part.py refuses them)

STAMP = "assembly.json"  # in the assembled folder: what it was built from (and the parts refused, with why)
MOST_FILES = 20000  # files in a part (links followed, as the plugin's fingerprint follows them)
MOST_RULESETS = 50  # Chrome: MAX_NUMBER_OF_ENABLED_STATIC_RULESETS
MOST_ALL_RULESETS = 100  # MAX_NUMBER_OF_STATIC_RULESETS
MOST_STATIC = 30000  # GUARANTEED_MINIMUM_STATIC_RULES: what an extension always gets (beyond it, a shared pool)
MOST_REGEX = 1000  # MAX_NUMBER_OF_REGEX_RULES: the extension's enabled static rule sets together
MOST_DYNAMIC = 30000  # MAX_NUMBER_OF_DYNAMIC_RULES, all parts' ranges together
MOST_SESSION = 5000  # MAX_NUMBER_OF_SESSION_RULES
TRASH = (["trash"], ["gio", "trash"])


class Refused(ValueError):
    pass


class Changed(RuntimeError):
    """A part's files changed between the check of its approval and their copy: nothing is built."""


def _files(folder):
    """Every plain file under folder (sorted, relative), the ones that aren't the extension's left out. A link is
    followed only to a place inside folder: nothing from outside it ever enters Waudio for Chrome (the owner can't see
    where a link leads); pipes and devices are never read."""
    out = []
    root = Path(folder).resolve()
    inside = lambda p: Path(os.path.realpath(p)).is_relative_to(root)
    for top, dirs, names in os.walk(folder, followlinks=True):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("._") and inside(Path(top, d)))
        for n in sorted(names):
            f = Path(top, n)
            if n in SKIP or n.startswith("._") or not inside(f):
                continue
            try:
                if not stat.S_ISREG(os.stat(f).st_mode):
                    continue
            except OSError:
                continue
            out.append(f.relative_to(folder))
        if len(out) > MOST_FILES:
            raise Refused(f"over {MOST_FILES} files")
    return out


def part_hash(folder):
    """What the copy of a part's folder holds: checked against the files as they were when its approval was."""
    h = hashlib.sha256()
    _hash_tree(folder, h)
    return h.hexdigest()


def _hash_tree(folder, h):
    for rel in _files(folder):
        h.update(str(rel).encode() + b"\0" + hashlib.sha256((Path(folder) / rel).read_bytes()).digest())


def _rules(part, rid_path):
    """-> (count, regex count) of a rule set file, or Refused."""
    try:
        rules = json.loads((part.folder / rid_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"its rule set {rid_path} can't be read ({type(e).__name__})") from None
    if not isinstance(rules, list):
        raise Refused(f"its rule set {rid_path} isn't a list of rules")
    if not all(isinstance(r, dict) and isinstance(r.get("condition"), dict) for r in rules):
        raise Refused(f"its rule set {rid_path} has a rule that isn't one (Chrome would refuse the whole extension)")
    return len(rules), sum(1 for r in rules if "regexFilter" in r["condition"])


def _prefixed(pid, path):
    return f"plugins/{pid}/{path}"


def plan(core, parts):
    """core: Waudio for Chrome's own folder; parts: [(plugin id, plugin name, Part)] in the owner's order. -> (manifest,
    [entry for plugins.js and parts.json], {plugin id: why refused}). A part is refused alone: the others go on."""
    manifest = json.loads((Path(core) / "manifest.json").read_text(encoding="utf-8"))
    core_sets = manifest.get("declarative_net_request", {}).get("rule_resources", [])
    enabled = sum(1 for r in core_sets if r.get("enabled"))
    every = len(core_sets)
    static = regex = 0
    for r in core_sets:
        if r.get("enabled"):
            try:
                rules = json.loads((Path(core) / r["path"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            static += len(rules)
            regex += sum(1 for x in rules if isinstance(x, dict) and isinstance(x.get("condition"), dict)
                         and "regexFilter" in x["condition"])
    dynamic_next, session_next = 1, 1
    taken = {r.get("id") for r in core_sets}
    perms = set(manifest.get("permissions", []))
    hosts = set(manifest.get("host_permissions", []))
    scripts = list(manifest.get("content_scripts", []))
    war = list(manifest.get("web_accessible_resources", []))
    sets = list(core_sets)
    entries, refused = [], {}
    for pid, name, part, *_ in parts:
        try:
            counts = [(r, *_rules(part, r["path"])) for r in part.rules]
            add_enabled = sum(1 for r, _, _ in counts if r["enabled"])
            add_static = sum(n for r, n, _ in counts if r["enabled"])
            add_regex = sum(rx for r, _, rx in counts if r["enabled"])
            if regex + add_regex > MOST_REGEX:
                raise Refused(f"with it the extension would have {regex + add_regex} regex rules on, over Chrome's "
                              f"{MOST_REGEX}")
            if enabled + add_enabled > MOST_RULESETS or every + len(counts) > MOST_ALL_RULESETS:
                raise Refused(f"with it the extension would have over {MOST_RULESETS} rule sets on "
                              f"(or {MOST_ALL_RULESETS} in all), Chrome's limit")
            if static + add_static > MOST_STATIC:
                raise Refused(f"with it the extension would have {static + add_static} rules on, over the "
                              f"{MOST_STATIC} Chrome always gives")
            if dynamic_next - 1 + part.dynamic_rules > MOST_DYNAMIC:
                raise Refused(f"its {part.dynamic_rules} dynamic rule ids don't fit Chrome's {MOST_DYNAMIC} with the "
                              f"other parts'")
            if session_next - 1 + part.session_rules > MOST_SESSION:
                raise Refused(f"its {part.session_rules} session rule ids don't fit Chrome's {MOST_SESSION} with the "
                              f"other parts'")
            ids = [f"{pid}/{r['id']}" for r in part.rules]
            if set(ids) & taken:
                raise Refused(f"a rule set id is taken: {sorted(set(ids) & taken)[0]}")
        except Refused as e:
            refused[pid] = str(e)
            continue
        enabled, every, static, regex = enabled + add_enabled, every + len(counts), static + add_static, regex + add_regex
        taken |= set(ids)
        sets += [{"id": f"{pid}/{r['id']}", "enabled": r["enabled"], "path": _prefixed(pid, r["path"])}
                 for r in part.rules]
        perms |= set(part.permissions)
        hosts |= set(part.host_permissions)
        for s in part.content_scripts:
            scripts.append({**s, **{k: [_prefixed(pid, f) for f in s[k]] for k in ("js", "css") if k in s}})
        war += [{"resources": [_prefixed(pid, f) for f in w["resources"]], "matches": w["matches"]}
                for w in part.web_accessible_resources]
        dyn = {"first": dynamic_next, "last": dynamic_next + part.dynamic_rules - 1} if part.dynamic_rules else None
        ses = {"first": session_next, "last": session_next + part.session_rules - 1} if part.session_rules else None
        dynamic_next += part.dynamic_rules
        session_next += part.session_rules
        entries.append({"id": pid, "name": name,
                        "tab": {"label": part.tab["label"], "page": _prefixed(pid, part.tab["page"])} if part.tab else None,
                        "background": _prefixed(pid, part.background) if part.background else None,
                        "inbound": part.inbound, "native": part.native, "dynamic": dyn, "session": ses,
                        "rulesets": {r["id"]: f"{pid}/{r['id']}" for r in part.rules}})
    if any(e["native"] for e in entries):
        perms.add("nativeMessaging")
    if sets or any(e["dynamic"] or e["session"] for e in entries):  # rules need it (Waudio's own folder has none)
        perms.add("declarativeNetRequest")
    manifest["permissions"] = sorted(perms, key=lambda p: (p not in manifest.get("permissions", []), p))
    if hosts:
        manifest["host_permissions"] = sorted(hosts)
    if sets:
        manifest.setdefault("declarative_net_request", {})["rule_resources"] = sets
    if scripts:
        manifest["content_scripts"] = scripts
    if war:
        manifest["web_accessible_resources"] = war
    return manifest, entries, refused


def plugins_js(entries, stamp):
    """The service worker's list of parts: static imports (a service worker can't import() at run time)."""
    lines = [f"// Generated by {NAME}'s assembler (backend/waudio/plugins/assemble.py): the parts in this copy of",
             f"// {NAME} for Chrome, in the owner's order. Never edited by hand.", ""]
    mods = {}
    for i, e in enumerate(entries):
        if e["background"]:
            mods[e["id"]] = f"p{i}"
            lines.append(f"import * as p{i} from {json.dumps('./' + e['background'])};")
    lines += ["", f"export const ASSEMBLY = {json.dumps(stamp)};", "export const parts = ["]
    for e in entries:
        meta = {k: v for k, v in e.items() if k != "background"}
        lines.append(f"  {{ ...{json.dumps(meta)}, module: {mods.get(e['id'], 'null')} }},")
    lines += ["];", ""]
    return "\n".join(lines)


def stamp_of(core, parts):
    """What a build would be made from: core's files and each part's files, ids and order."""
    h = hashlib.sha256()
    _hash_tree(core, h)
    for pid, name, part, *_ in parts:
        h.update(f"\0part\0{pid}\0{name}\0".encode())
        _hash_tree(part.folder, h)
    return h.hexdigest()[:16]


def built(out):
    try:
        return json.loads((Path(out) / STAMP).read_text())
    except (OSError, ValueError):
        return None


def _trash(path, aside):
    for cmd in TRASH:
        if shutil.which(cmd[0]):
            if subprocess.run([*cmd, str(path)], capture_output=True, timeout=60).returncode == 0:
                return
    Path(aside).mkdir(parents=True, exist_ok=True)  # no Trash on this system: kept aside, never deleted outright
    path.rename(Path(aside) / f"{path.name}-{time.time_ns()}")


def assemble(core, parts, out):
    """Build the copy at out (replacing it whole, the old one to the Trash), unless it is already what these parts
    make. parts: [(plugin id, name, Part[, hash])]; with a hash (part_hash, taken when the plugin's approval was
    checked) the copy of that part must hold just those files, or nothing is built (Changed). -> {"changed": bool,
    "stamp", "parts": [ids], "refused": {id: why}}."""
    core, out = Path(core), Path(out)
    stamp = stamp_of(core, parts)
    was = built(out)
    if was and was.get("stamp") == stamp and (out / "manifest.json").is_file():
        return {"changed": False, "stamp": stamp, "parts": was.get("parts", []), "refused": was.get("refused", {})}
    manifest, entries, refused = plan(core, parts)
    out.parent.mkdir(parents=True, exist_ok=True)
    new = Path(tempfile.mkdtemp(prefix=f".{out.name}-new-", dir=out.parent))
    try:
        for rel in _files(core):
            (new / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(core / rel, new / rel)
        kept = {e["id"] for e in entries}
        for pid, _, part, *expect in parts:
            if pid in kept:
                for rel in _files(part.folder):
                    (new / "plugins" / pid / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(part.folder / rel, new / "plugins" / pid / rel)
                if expect and expect[0] and part_hash(new / "plugins" / pid) != expect[0]:
                    raise Changed(f"{pid}'s files changed since its approval was checked")
        (new / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        (new / "plugins.js").write_text(plugins_js(entries, stamp))
        (new / "parts.json").write_text(json.dumps([{"id": e["id"], "name": e["name"], "tab": e["tab"]}
                                                    for e in entries], indent=1) + "\n")
        (new / STAMP).write_text(json.dumps({"stamp": stamp, "parts": [e["id"] for e in entries], "refused": refused,
                                             "at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1) + "\n")
        old = None
        if out.exists():
            old = out.with_name(f".{out.name}-old-{time.time_ns()}")
            out.rename(old)
        try:
            new.rename(out)
        except OSError:
            if old is not None:
                old.rename(out)  # the copy that was there stays
            raise
        new = None
        if old is not None:
            try:
                _trash(old, out.parent / ".old")
            except (OSError, subprocess.SubprocessError) as e:  # the new copy is in place: it still counts
                print(f"assemble: the old copy {old} stays ({type(e).__name__})", file=sys.stderr)
    finally:
        if new is not None and new.exists():
            try:
                _trash(new, out.parent / ".old")
            except (OSError, subprocess.SubprocessError):
                pass
    return {"changed": True, "stamp": stamp, "parts": [e["id"] for e in entries], "refused": refused}


def main(argv):
    """For a plugin's own tests: core plus the named plugin folders' parts, no approval asked (never the owner's
    copy: --out must be a folder of the test's)."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m waudio.plugins.assemble")
    ap.add_argument("--out", required=True)
    ap.add_argument("--core", default=str(Path(__file__).resolve().parents[3] / "browser"))
    ap.add_argument("plugins", nargs="*")
    a = ap.parse_args(argv)
    parts = []
    for folder in a.plugins:
        try:
            m = load(folder)
        except ManifestError as e:
            print(e, file=sys.stderr)
            return 2
        if m.part is None:
            print(f"{m.id} has no extension part", file=sys.stderr)
            return 2
        parts.append((m.id, m.name, m.part))
    r = assemble(a.core, parts, a.out)
    print(json.dumps(r))
    return 1 if r["refused"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
