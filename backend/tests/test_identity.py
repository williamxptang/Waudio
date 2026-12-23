#!/usr/bin/env python3
"""The app's name and bundle id are written in one place, backend/waudio/__init__.py, and its
version in VERSION: no copy of them (or of the old name) in the code anywhere else in the repo. Comments, docstrings
and the .md files are prose and may say the name; strings, plists and scripts may not. One exception: the model
server's contract (backend/waudio/modelserver/contract.json, and the hub's copy, hub/server_contract.json) writes its
header names out as fixed strings, so a renamed app or server keeps the names its callers know; only those lines, and
nothing else in those files.

  python3 backend/tests/test_identity.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import ast, re, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
import waudio

HOME = ROOT / "backend" / "waudio" / "__init__.py"
VERSION_FILE = ROOT / "VERSION"  # the version's own home (test_version.py)
WORDS = [waudio.NAME, waudio.VERSION, waudio.BUNDLE_ID, waudio.OLD_NAME, waudio.OLD_BUNDLE_ID, waudio.OLD_CHROME_HOST, waudio.OLD_PACKAGE]
# The only copies allowed: files that must work on their own, away from the repo (the API's clients).
# Each is one line (file, its pattern, what it must hold) and must hold exactly what the source says.
CHECKED_COPIES = [
    ("clients/python/waudio_client.py", r'^APP = "([^"]*)"', waudio.NAME),
    ("clients/python/waudio_client.py", r'^APP_GROUP = "([^"]*)"', waudio.APP_GROUP),
    ("clients/js/waudio.js", r'^  const APP = "([^"]*)";', waudio.NAME),
    ("clients/js/waudio.js", r'^  const HOST = "([^"]*)";', f"com.{waudio.NAME.lower()}.read"),  # install.sh's HOST_ID
    ("browser/waudio.js", r'^  const APP = "([^"]*)";', waudio.NAME),  # the extension's copy of the JS client (test_browser.py)
    ("browser/waudio.js", r'^  const HOST = "([^"]*)";', f"com.{waudio.NAME.lower()}.read"),
    ("browser/core/parts.js", r"^export const HOST = '([^']*)';", f"com.{waudio.NAME.lower()}.read"),  # the parts' link
    ("browser/manifest.json", r'^  "name": "([^"]*) for Chrome",', waudio.NAME),  # Chrome reads only its manifest
    ("browser/manifest.json", r'^  "version": "([^"]*)",', waudio.VERSION),
    ("publish/overlay/browser/manifest.json", r'^  "name": "([^"]*) for Chrome",', waudio.NAME),  # the public extension's
]


def python_strings(text):
    """Every string in the code that isn't a docstring, with its line."""
    tree = ast.parse(text)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def code_lines(path, text):
    """(line number, the line without its comment) for scripts, Swift, JS, HTML, plists, TOML."""
    if path.suffix == ".html":
        text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group().count("\n"), text, flags=re.S)
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if path.suffix in (".js", ".mjs", ".swift", ".css"):
            line = re.sub(r"(^|[^:])//.*$", r"\1", line)
        elif path.suffix in (".sh", ".toml", "") or path.name.endswith(".py.in"):
            line = re.sub(r"(^|\s)#.*$", "", line)
        out.append((i, line))
    return out


# The model server's contract: its header names are fixed strings that stay when the app is renamed (contract.py).
# Only a header's own "name" line may hold the name: that line whole, and only for the three headers named; anything else
# there (another word on the line, another header, another line) is a copy as usual.
CONTRACT = "backend/waudio/modelserver/contract.json"
CONTRACTS = (CONTRACT, "backend/waudio/hub/server_contract.json")  # the server's contract and the hub's copy
FIXED_NAME = re.compile(r'      "name": "X-' + re.escape(waudio.NAME) + r'-(Wait|Priority|State)",')


def fixed_lines(rel, text):
    """The line numbers of the contract's fixed header names (none in any other file)."""
    if rel not in CONTRACTS:
        return set()
    return {i for i, line in enumerate(text.splitlines(), 1) if FIXED_NAME.fullmatch(line)}


def copies():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    found = []
    checked = 0
    for rel in filter(None, files):
        path = ROOT / rel
        if path in (HOME, VERSION_FILE) or path.name in ("LICENSE", "NOTICE") or path.suffix in (".md", ".png", ".icns", ".woff2", ".ttf", ".onnx") or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        checked += 1
        lines = python_strings(text) if path.suffix == ".py" else code_lines(path, text)
        allowed = copy_lines(rel, text) | fixed_lines(rel, text)  # a checked copy's own line, the contract's names
        lines = [(n, s) for n, s in lines if n not in allowed]
        found += [f"{rel}:{n}: {w!r}" for n, s in lines for w in WORDS if written(w, s)]
    return checked, found


# The version counts only as a version of its own: not a dependency's floor that happens to be the same
# number ("sounddevice>=0.5.5" when the app is at 0.5.5), nor part of a longer number ("10.5.5", "0.5.50").
VERSION_ALONE = re.compile(r"(?<![\w.<>=~!])" + re.escape(waudio.VERSION) + r"(?![\w.])")


def written(word, line):
    return bool(VERSION_ALONE.search(line)) if word == waudio.VERSION else word in line


def copy_lines(rel, text):
    """The line numbers of the file's checked copies (each pattern matching one line only)."""
    out = set()
    for f, pattern, _ in CHECKED_COPIES:
        hits = [i for i, line in enumerate(text.splitlines(), 1) if re.match(pattern, line)]
        if f == rel and len(hits) == 1:
            out.add(hits[0])
    return out


def checked_copies_match_the_source():
    assert CHECKED_COPIES
    for rel, pattern, want in CHECKED_COPIES:
        if rel.startswith("publish/") and not (ROOT / rel).exists():
            continue  # the public copy has no publish/ folder (it is what publish/ makes)
        if rel.startswith("browser/core/") and not (ROOT / "publish").exists():
            continue  # nor the plugin parts' runtime (publish/export.py leaves it out)
        values = [m.group(1) for line in (ROOT / rel).read_text().splitlines() if (m := re.match(pattern, line))]
        assert values == [want], f"{rel}: {values} should be [{want!r}]"


def nothing_but_init_names_the_app():
    checked, found = copies()
    assert checked > 50, checked  # the scan read the repo, not an empty list
    assert not found, "written out outside backend/waudio/__init__.py:\n  " + "\n  ".join(found)


def the_scan_finds_a_copy():
    """A name in a string is found, the same name in a comment or docstring is not."""
    code = f'"""{waudio.NAME} docs."""\nx = "{waudio.NAME} app"  # {waudio.NAME}\n'
    assert [s for _, s in python_strings(code) if waudio.NAME in s] == [f"{waudio.NAME} app"]
    js = Path("x.js")
    assert [l for _, l in code_lines(js, f'const a = "{waudio.NAME}"; // {waudio.NAME}\n// {waudio.NAME}') if waudio.NAME in l] \
        == [f'const a = "{waudio.NAME}"; ']


def only_the_contracts_header_names_may_spell_the_name():
    """The contract's header lines are let through; the same name elsewhere in it, or in another file, is not."""
    head = f'      "name": "X-{waudio.NAME}-Wait",'
    text = "\n".join([head,
                      f'    "about": "the {waudio.NAME} server",',  # another line
                      f'      "name": "X-{waudio.NAME}-Wait", "means": "{waudio.NAME}",',  # more on the line
                      f'      "name": "X-{waudio.NAME}-Other",'])  # another header
    assert fixed_lines(CONTRACT, text) == {1}
    assert fixed_lines("backend/waudio/other.json", text) == set()
    for rel in CONTRACTS:
        real = (ROOT / rel).read_text()
        assert len(fixed_lines(rel, real)) == 3, f"{rel}: the contract's three fixed header names (wait, priority, state)"


the_scan_finds_a_copy()
only_the_contracts_header_names_may_spell_the_name()
checked_copies_match_the_source()
nothing_but_init_names_the_app()
print("identity checks: ok")
