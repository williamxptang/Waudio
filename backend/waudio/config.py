"""config.toml: read with tomllib, and single `key = value` lines rewritten in place (so the file keeps its
comments). The settings page writes through server/api.py. The file is the one the environment variable
WAUDIO_CONFIG names (the installed app sets it to its own folder's config.toml), else config.toml at the repo root.
It is yours and not in git; a fresh copy starts from config.example.toml (which lives beside the code)."""
import json, logging, os, re, shutil, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # the repo, or the installed app's Resources/app: the code's own root


def config_path(value):
    """The file WAUDIO_CONFIG names: stripped; empty is unset (the repo's file); relative is made absolute now (a
    later chdir must not move it); a folder means that folder's config.toml."""
    value = (value or "").strip()
    if not value:
        return ROOT / "config.toml"
    path = Path(value).expanduser()
    path = path if path.is_absolute() else Path.cwd() / path
    return path / "config.toml" if path.is_dir() else path


PATH = config_path(os.environ.get("WAUDIO_CONFIG"))
HEADER = r"\s*\[([\w.\- ]+)\]\s*(#.*)?$"  # a [section] line — not a line of a list that starts with "["
EXAMPLE = ROOT / "config.example.toml"


# A setting replaced by a newer one: (section, old key) -> (new key, old value -> new value). On load,
# the old line becomes the new one (your choice kept, its comment dropped) — before add_missing, so
# the default doesn't win.
RENAMED = {
    ("pill", "follow_pointer"): ("position", lambda on: "pointer" if on is True else "text"),  # 0.3.31
    ("pill", "size"): ("scale", lambda name: PILL_SCALES.get(name, 1.0)),  # 0.4.125: a slider, not three sizes
}
PILL_SCALES = {"small": 0.8, "medium": 1.0, "large": 1.25}  # the old sizes, as the pill's scale


# A setting moved to another section: (old section, key) -> new section. On load, its line goes to the
# new section with your value (dropped if that section has the key already) — before add_missing.
MOVED = {
    ("engine", "hide_unusable"): "ui",  # 0.4.18: one switch for every Model page
}


def load(path=None):
    path = path or PATH
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)  # WAUDIO_CONFIG may name a folder not made yet
        shutil.copy(EXAMPLE, path)  # first start of a fresh copy
        logging.getLogger("waudio").info(f"settings: {path} was not there, made from {EXAMPLE.name}")
    rename_old(path)
    move_old(path)
    upgrade_hub(path)
    upgrade_server_https(path)
    add_missing(path)
    with open(path, "rb") as f:
        return tomllib.load(f)


def add_missing(path=None, example=None):
    """Settings added in a newer version reach an older config.toml: each [section] or key that
    the example has and the file lacks is copied in (a new section whole, with its comments; a new
    key with its inline comment). Your values stay as they are."""
    path, example = path or PATH, example or EXAMPLE
    if not example.exists():
        return
    with open(path, "rb") as f:
        have = tomllib.load(f)
    sections, current = {}, None  # section -> [(key or None, line)] from the example, in order
    for line in example.read_text().splitlines(keepends=True):
        if m := re.match(HEADER, line):
            current = m.group(1).strip()
            sections[current] = []
        elif current and (m := re.match(r"\s*([A-Za-z_][\w-]*)\s*=", line)):
            sections[current].append((m.group(1), line))
        elif current:
            sections[current].append((None, line))  # comment or blank line
    text = path.read_text()
    added = []
    for section, lines in sections.items():
        if section in have and not isinstance(have[section], dict):
            continue  # yours is a plain value under that name: leave it
        if section not in have:
            body = "".join(l for _, l in lines).rstrip("\n")
            text = text.rstrip("\n") + f"\n\n[{section}]\n{body}\n"
            added.append(f"[{section}]")
            continue
        for key, line in lines:
            if key and key not in have[section]:
                text = _insert_into_section(text, section, line if line.endswith("\n") else line + "\n")
                added.append(f"[{section}] {key}")
    if added:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)  # all or nothing: a crash never leaves half a config.toml
    return added


def rename_old(path):
    """RENAMED: each old key found in its section is rewritten as the new key with the converted value
    (left alone when the new key is already there: then only the old line goes)."""
    with open(path, "rb") as f:
        have = tomllib.load(f)
    lines, changed = path.read_text().splitlines(keepends=True), False
    for (section, old), (new, convert) in RENAMED.items():
        table = have.get(section)
        if not isinstance(table, dict) or old not in table:
            continue
        current = None
        for i, line in enumerate(lines):
            if m := re.match(HEADER, line):
                current = m.group(1).strip()
            elif current == section and re.match(rf"\s*{re.escape(old)}\s*=", line):
                lines[i] = "" if new in table else f"{new} = {toml_value(convert(table[old]))}\n"
                changed = True
    if changed:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(lines))
        os.replace(tmp, path)


OLD_SERVER = "pc" + "02"  # the model server's backend before 0.6.56 (spelt in pieces: the old name never ships whole)


def upgrade_hub(path):
    """[hub] before 0.6.56 -> now, once, keeping the owner's choices: the old server key becomes server_url and the old
    backend name "server" in every route (in [hub] and its sub-tables, a list over several lines too); deepseek_url
    just goes (the hub's own LLM providers are retired: Wbridge serves the LLM). Line by line, before add_missing, so the
    defaults don't win."""
    with open(path, "rb") as f:
        hub = tomllib.load(f).get("hub")
    old_url = OLD_SERVER + "_url"
    if not isinstance(hub, dict):
        return
    if not ({old_url, "deepseek_url"} & set(hub) or _old_routes(hub)):
        return
    lines, out, current = path.read_text().splitlines(keepends=True), [], None
    for line in lines:
        if m := re.match(HEADER, line):
            current = m.group(1).strip()
        elif current == "hub" and re.match(rf"\s*{old_url}\s*=", line):
            if "server_url" not in hub:
                out.append(f"server_url = {toml_value(hub[old_url])}\n")
            continue
        elif current == "hub" and re.match(r"\s*deepseek_url\s*=", line):
            continue
        if current == "hub" or (current or "").startswith("hub."):
            for q in "\"'":  # either quote
                line = line.replace(f"{q}{OLD_SERVER}{q}", f"{q}server{q}").replace(f"{q}{OLD_SERVER}:", f"{q}server:")
        out.append(line)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(out))
    os.replace(tmp, path)


def upgrade_server_https(path):
    """[hub] before 0.6.70 -> now, once: the model server speaks https only (its own certificate), so a server_url
    that said http:// to another machine says https:// (the same host and port); the owner then trusts its
    certificate on the Hub page (server_cert_sha256, empty until then: nothing is sent to it before). Written whole;
    a value it can't rewrite leaves the file as it was."""
    with open(path, "rb") as f:
        hub = tomllib.load(f).get("hub")
    url = hub.get("server_url") if isinstance(hub, dict) else None
    if not isinstance(url, str) or not url.lower().startswith("http://"):
        return
    from urllib.parse import urlsplit
    if urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1"):  # this Mac itself: http stays
        return
    try:
        text = replace_value(path.read_text(), "hub", "server_url", "https://" + url[len("http://"):], path)
    except KeyError:
        logging.getLogger("waudio").warning("config.toml [hub]: server_url says http://, and the model server speaks "
                                            "https only: change it by hand")
        return
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _old_routes(hub):
    lists = [hub.get(k) for k in ("asr", "tts", "ocr")]  # (the retired llm and llm_profiles are never read: they may be anything)
    return any(isinstance(r, str) and (r == OLD_SERVER or r.startswith(OLD_SERVER + ":"))
               for v in lists if isinstance(v, list) for r in v)


def move_old(path):
    """MOVED: each key found in its old section goes to its new one, value kept (only the old line goes
    when the new section has the key already). A missing new section is added at the end."""
    with open(path, "rb") as f:
        have = tomllib.load(f)
    text, changed = path.read_text(), False
    for (old, key), new in MOVED.items():
        if not isinstance(have.get(old), dict) or key not in have[old]:
            continue
        lines, current = text.splitlines(keepends=True), None
        for i, line in enumerate(lines):
            if m := re.match(HEADER, line):
                current = m.group(1).strip()
            elif current == old and re.match(rf"\s*{re.escape(key)}\s*=", line):
                lines[i] = ""
        text = "".join(lines)
        if key not in (have.get(new) or {}):
            line = f"{key} = {toml_value(have[old][key])}\n"
            if isinstance(have.get(new), dict):
                text = _insert_into_section(text, new, line)
            else:
                text = text.rstrip("\n") + f"\n\n[{new}]\n{line}"
        changed = True
    if changed:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)


def _insert_into_section(text, section, line):
    """Put line at the end of [section]'s key lines (before the next section)."""
    lines = text.splitlines(keepends=True)
    current, last = None, None
    for i, l in enumerate(lines):
        if m := re.match(HEADER, l):
            current = m.group(1).strip()
            if current == section:
                last = i
        elif current == section and l.strip() and not l.lstrip().startswith("#"):
            last = i
    if last is None:
        return text
    if not lines[last].endswith("\n"):
        lines[last] += "\n"
    lines.insert(last + 1, line)
    return "".join(lines)


def toml_value(value):
    """value as TOML: true/false, a string, a number, an array, or an inline table ({ "fast" = ["server:qwen4"] })."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(str(k), ensure_ascii=False)} = {toml_value(v)}" for k, v in value.items()) \
            + " }" if value else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _open(text):
    """How many brackets text leaves open (quoted strings aside): a value goes on to the next line while above 0."""
    depth, quote, escaped = 0, None, False
    for ch in text:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "#":  # a comment: the rest of the line doesn't count
            break
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth


def _comment(text):
    """text's trailing comment ("# …", quoted strings aside), or ""."""
    quote, escaped = None, False
    for i, ch in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "#":
            return text[i:].rstrip("\r\n")
        elif ch in "\"'":
            quote = ch
    return ""


def set_value(section, key, value, path=None):
    """Replace `key = ...` inside [section], keeping a trailing comment at its column."""
    path = path or PATH  # read at call time, so tests can point PATH at a copy
    path.write_text(replace_value(path.read_text(), section, key, value, path))


def replace_value(text, section, key, value, where="config.toml"):
    """text with `key = ...` inside [section] replaced (the key bare or in quotes; a value over several lines replaced
    whole, its last line's comment kept), or KeyError."""
    lines = text.splitlines(keepends=True)
    k = re.escape(key)
    current = None
    for i, line in enumerate(lines):
        if m := re.match(HEADER, line):
            current = m.group(1).strip()
            continue
        m = re.match(rf"""(\s*(?:{k}|"{k}"|'{k}')\s*=\s*)(\S.*?)??(\s+#.*?)?(\r?\n)?$""", line)
        if current == section and m:
            end = i  # a value written over several lines (an array or a table): every line of it is replaced
            depth = _open(m.group(2) or "")
            while depth > 0 and end + 1 < len(lines):
                end += 1
                depth += _open(lines[end])
            if end > i:  # on one line now, the last line's comment kept
                head, comment = m.group(1), _comment(lines[end])
                lines[i:end + 1] = [head + toml_value(value) + (f"  {comment}" if comment else "") + "\n"]
                return "".join(lines)
            head, old, comment, nl = m.group(1), m.group(2) or "", m.group(3) or "", m.group(4) or ""
            new = head + toml_value(value)
            if comment:
                column = len(head) + len(old) + len(comment) - len(comment.lstrip())
                new = new.ljust(column - 1) + " " + comment.lstrip()
            lines[i] = new + nl
            return "".join(lines)
    raise KeyError(f"[{section}] {key} not found in {where}")
