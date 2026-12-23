#!/usr/bin/env python3
"""Waudio for Safari: its socket code (packaging/macos/APISocket.swift, compiled with swiftc and
run against the real API socket with a fake app), and a full build_app.sh into a temporary folder:
the extension is inside the app, a Safari web extension in the app group, named "… for Safari",
carrying browser/'s reader, and signed sandboxed. The same build (ad-hoc signed, into a temporary folder: never ~/Applications) must hold the
app's own code, Resources/app (VERSION, backend/waudio, frontend, browser; no __pycache__, tests or tools), need no checkout, and the
engine's Python, run outside the repo with that backend on its path, finds its package, frontend, settings default and version in it. Safari itself can't be driven from a test: switch
it on once in Safari → Settings → Extensions.

  python3 backend/tests/test_safari.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, swiftc, trash
import json, os, plistlib, socket, subprocess, sys, tempfile, threading, time
from project import installed_python
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
import waudio
from waudio.server.waudio_api import MAX_REQUEST, ApiSocket

MAIN = r"""
import Foundation
let args = CommandLine.arguments
let request = try! JSONSerialization.jsonObject(with: Data(args[2].utf8)) as! [String: Any]
let answer = APISocket.ask(request, at: args[1], app: "TheApp")
print(String(data: try! JSONSerialization.data(withJSONObject: answer, options: [.sortedKeys]), encoding: .utf8)!)
"""


class Reader:
    active = False
    def stop(self): pass


class App:
    cfg = {"read": {"voices_dir": "", "voice": ""}}
    reader = Reader()
    def __init__(self): self.asked = []
    def read_text(self, text, voice=None): self.asked.append(text)


def the_socket_code_passes_requests_on():
    work = Path(tempfile.mkdtemp())  # the run's temp folder (a socket path fits: at most 104 bytes)
    (work / "main.swift").write_text(MAIN)
    built = subprocess.run(["swiftc", "-o", str(work / "ask"), str(ROOT / "packaging" / "macos" / "APISocket.swift"), str(work / "main.swift")],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    app = App()
    api = ApiSocket(app, work / "group")
    api.start()
    try:
        ask = lambda path, req: json.loads(subprocess.run([str(work / "ask"), str(path), json.dumps(req)], capture_output=True, text=True, timeout=20).stdout)
        hi = ask(work / "group" / "waudio.sock", {"cmd": "hello"})
        assert hi["ok"] and hi["app"] == waudio.NAME and hi["version"] == waudio.VERSION, hi
        assert ask(work / "group" / "waudio.sock", {"cmd": "read", "text": "From Safari."}) == {"ok": True} and app.asked == ["From Safari."]
        assert ask(work / "group" / "waudio.sock", {"cmd": "nope"}) == {"error": "unknown command", "ok": False}
        assert ask(work / "nowhere.sock", {"cmd": "hello"}) == {"error": "TheApp isn't running", "ok": False}
    finally:
        api.close()


def a_picture_gets_the_longer_wait():
    """An app that takes 2 s to answer, the socket code told to wait 1 s: "hello" goes unanswered (the wait is real),
    "ocr" (a page reader may have to load first) is answered."""
    work = Path(tempfile.mkdtemp())
    (work / "main.swift").write_text(MAIN.replace('app: "TheApp")', 'app: "TheApp", wait: 1)'))
    built = subprocess.run(["swiftc", "-o", str(work / "ask"), str(ROOT / "packaging" / "macos" / "APISocket.swift"), str(work / "main.swift")],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    path = str(work / "slow.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    data += conn.recv(65536)
                time.sleep(2)
                try:
                    conn.sendall(json.dumps({"ok": True, "cmd": json.loads(data)["cmd"]}).encode() + b"\n")
                except OSError:
                    pass  # gave up waiting
    threading.Thread(target=serve, daemon=True).start()
    try:
        ask = lambda req: json.loads(subprocess.run([str(work / "ask"), path, json.dumps(req)], capture_output=True, text=True, timeout=20).stdout)
        assert ask({"cmd": "hello"})["ok"] is False
        assert ask({"cmd": "ocr", "image": "x"}) == {"cmd": "ocr", "ok": True}
    finally:
        srv.close()


def the_background_runs_on_safaris_api():
    """Safari has no chrome.downloads, webRequest or webNavigation: background.js (and core/parts.js) must still load, and
    read aloud must still reach the app (browser/tools/safari-api-test.mjs)."""
    p = subprocess.run(["node", str(ROOT / "browser" / "tools" / "safari-api-test.mjs")], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "safari api: ok" in p.stdout, p.stdout + p.stderr


def a_request_the_app_refuses_is_answered():
    """Over the API's limit (MAX_REQUEST) the app answers and hangs up: the socket code must not die of it (SIGPIPE)."""
    work = Path(tempfile.mkdtemp())
    big = MAX_REQUEST + 1_000_000
    (work / "main.swift").write_text(MAIN.replace('Data(args[2].utf8)', 'Data((args[2] == "BIG" ? "{\\"cmd\\": \\"read\\", \\"text\\": \\"" + String(repeating: "x", count: ' + str(big) + ') + "\\"}" : args[2]).utf8)'))
    built = subprocess.run(["swiftc", "-o", str(work / "ask"), str(ROOT / "packaging" / "macos" / "APISocket.swift"), str(work / "main.swift")],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    api = ApiSocket(App(), work / "group")
    api.start()
    try:
        p = subprocess.run([str(work / "ask"), str(work / "group" / "waudio.sock"), "BIG"], capture_output=True, text=True, timeout=30)
        assert p.returncode == 0 and json.loads(p.stdout)["ok"] is False, (p.returncode, p.stdout[:200], p.stderr[:200])
    finally:
        api.close()


def the_app_carries_the_extension():
    leftovers = lambda: set(Path(tempfile.gettempdir()).glob("waudio-entitlements*"))
    before = leftovers()
    out = Path(tempfile.mkdtemp()) / f"{waudio.NAME}.app"
    assert not str(out).startswith(str(Path.home() / "Applications")), out  # never the installed app
    r = subprocess.run(["bash", str(ROOT / "packaging" / "macos" / "build_app.sh")], env={**scratch.stand_in_trash(), "OUT": str(out), "PYTHON": installed_python(), "SIGN_ID": "-"},  # the env these tests run in (its Trash: the run's), never the run's own copy of Python: the app keeps its path
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert "settings:" not in r.stdout, "another OUT never touches the installed app's settings"
    python = plistlib.loads((out / "Contents" / "Info.plist").read_bytes())["WAPython"]
    assert python == installed_python() and ".python" not in Path(python).parts, python  # never a run's copy
    ext = out / "Contents" / "PlugIns" / f"{waudio.NAME} for Safari.appex"
    info = plistlib.loads((ext / "Contents" / "Info.plist").read_bytes())
    assert info["NSExtension"]["NSExtensionPointIdentifier"] == "com.apple.Safari.web-extension", info
    assert info["CFBundleIdentifier"] == f"{waudio.BUNDLE_ID}.safari" and info["HostAppGroup"] == waudio.APP_GROUP and info["HostAppName"] == waudio.NAME
    assert info["CFBundleShortVersionString"] == waudio.VERSION and (ext / "Contents" / "MacOS" / info["CFBundleExecutable"]).is_file()
    manifest = json.loads((ext / "Contents" / "Resources" / "manifest.json").read_text())
    assert manifest["name"] == f"{waudio.NAME} for Safari" and "key" not in manifest and "nativeMessaging" in manifest["permissions"], manifest["name"]
    for f in ("reader/reader.js", "reader/speak.js", "reader/extract.js", "waudio.js", "popup/popup.html", "background.js", "icons/16.png"):
        assert (ext / "Contents" / "Resources" / f).is_file(), f
    assert not (ext / "Contents" / "Resources" / "tools").exists()
    chromium = out / "Contents" / "Resources" / "browser"  # the copy Chrome loads (Permissions → Browsers → Set up)
    assert json.loads((chromium / "manifest.json").read_text())["name"] == f"{waudio.NAME} for Chrome" and not (chromium / "tools").exists()
    ents = subprocess.run(["codesign", "-d", "--entitlements", "-", "--xml", str(ext)], capture_output=True).stdout
    ents = plistlib.loads(ents[ents.index(b"<?xml"):])
    assert ents.get("com.apple.security.app-sandbox") is True and ents.get("com.apple.security.application-groups") == [waudio.APP_GROUP], ents
    app_ents = subprocess.run(["codesign", "-d", "--entitlements", "-", "--xml", str(out)], capture_output=True).stdout
    app_ents = plistlib.loads(app_ents[app_ents.index(b"<?xml"):])
    assert app_ents.get("com.apple.security.application-groups") == [waudio.APP_GROUP] and "com.apple.security.app-sandbox" not in app_ents, app_ents
    v = subprocess.run(["codesign", "--verify", "--strict", "--deep", str(out)], capture_output=True, text=True)
    assert v.returncode == 0, v.stderr
    assert leftovers() <= before, leftovers() - before  # the signing files went to the (run's) Trash
    return out


def the_build_seeds_the_installed_apps_settings_once():
    """build_app.sh's last block (cut out and run on a stand-in HOME): the default OUT gets the checkout's config.toml
    when the app has none, never over an existing one, nothing for another OUT; without a checkout file it says the app
    starts from the example."""
    script = (ROOT / "packaging" / "macos" / "build_app.sh").read_text()
    block = script[script.index("# the installed app's settings"):]
    def run(home, project, out=None):
        env = {"HOME": str(home), "PROJECT": str(project), "NAME": waudio.NAME, "PATH": os.environ["PATH"]}
        env["OUT"] = out or f"{home}/Applications/{waudio.NAME}.app"
        return subprocess.run(["bash", "-c", block], env=env, capture_output=True, text=True, timeout=20)
    root = Path(tempfile.mkdtemp())
    home, project = root / "home", root / "project"
    home.mkdir(); project.mkdir()
    settings = home / "Library" / "Application Support" / waudio.NAME / "config.toml"
    r = run(home, project)  # no checkout file: nothing made, and it says where the app starts from
    assert r.returncode == 0 and not settings.exists() and "config.example.toml" in r.stdout, (r.stdout, r.stderr)
    (project / "config.toml").write_text("mine = 1\n")
    r = run(home, project, out=str(root / "elsewhere" / f"{waudio.NAME}.app"))  # a test's OUT: never
    assert not settings.exists() and r.stdout == "", (r.stdout, r.stderr)
    r = run(home, project)
    assert settings.read_text() == "mine = 1\n" and str(project / "config.toml") in r.stdout, (r.stdout, r.stderr)
    settings.write_text("edited = 2\n"); (project / "config.toml").write_text("mine = 3\n")
    r = run(home, project)  # never over an existing file
    assert settings.read_text() == "edited = 2\n" and "kept" in r.stdout, (r.stdout, r.stderr)
    # ad-hoc signing of the installed app: a warning that every rebuild asks for the permissions again (its line, run alone)
    warn = next(l for l in script.splitlines() if "signing ad-hoc" in l)
    for sign, out, said in (("-", "$HOME/Applications/$NAME.app", True), ("-", "/tmp/x/$NAME.app", False), ("ID", "$HOME/Applications/$NAME.app", False)):
        w = subprocess.run(["bash", "-c", warn], env={"HOME": "/h", "NAME": waudio.NAME, "SIGN_ID": sign, "OUT": out.replace("$HOME", "/h").replace("$NAME", waudio.NAME), "PATH": os.environ["PATH"]},
                           capture_output=True, text=True, timeout=20)
        assert ("macOS asks for the permissions again" in w.stderr) == said, (sign, out, w.stderr)


the_socket_code_passes_requests_on()
a_picture_gets_the_longer_wait()
the_background_runs_on_safaris_api()
a_request_the_app_refuses_is_answered()
the_build_seeds_the_installed_apps_settings_once()
IN_BUNDLE = r"""
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import json, os
import waudio, waudio.config, waudio.browsers, waudio.server.server as server
from waudio.worker import client as wc
from waudio.modelserver.worker import client as mc
print(json.dumps({"cwd": os.getcwd(), "package": waudio.__file__, "version": waudio.VERSION,
                  "frontend": str(server.FRONTEND), "config": str(waudio.config.PATH), "example": str(waudio.config.EXAMPLE),
                  "repo": str(waudio.browsers.REPO), "worker": str(wc.BACKEND), "models": str(mc.BACKEND)}))
"""


def the_app_holds_its_own_code(out):
    app = out / "Contents" / "Resources" / "app"
    assert (app / "VERSION").read_text().split("\n", 1)[0] == waudio.VERSION
    for f in ("backend/waudio/__init__.py", "backend/waudio/__main__.py", "backend/waudio/config.py", "frontend/index.html",
              "browser/manifest.json", "config.example.toml", "clients/python/waudio_client.py", "packaging/chrome/waudio_native.py",
              "backend/waudio/modelserver/contract.json"):
        assert (app / f).is_file(), f
    junk = [str(p.relative_to(app)) for p in app.rglob("*") if p.name == "__pycache__" or p.suffix == ".pyc"
            or p.name in ("tests", "test-out", "tools", "_metadata")]
    assert not junk, junk[:10]


def the_app_needs_no_checkout(out):
    info = plistlib.loads((out / "Contents" / "Info.plist").read_bytes())
    assert "WAProject" not in info, "the host no longer reads a project folder"
    host = (out / "Contents" / "MacOS" / waudio.NAME).read_bytes()
    assert b"WAProject" not in host and b"Contents/Resources/app/backend" in host, "the host runs the bundle's code"
    for key, value in info.items():
        if key != "WASource":  # the checkout it was built from: information only
            assert str(ROOT) not in str(value), (key, value)
    source = (ROOT / "packaging" / "macos" / "Host.swift").read_text()
    for needed in ('env["WAUDIO_CONFIG"]', 'env["PYTHONPYCACHEPREFIX"]', "Library/Application Support/", "Library/Caches/"):
        assert needed in source, needed  # (short strings sit in the binary's code, not greppable there)
    assert "WAProject" not in source


def the_engine_finds_everything_inside_the_app(out):
    app = (out / "Contents" / "Resources" / "app").resolve()
    work = Path(tempfile.mkdtemp())  # outside the repo
    r = subprocess.run([installed_python(), "-I", "-c", IN_BUNDLE, str(app / "backend")], cwd=work,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert Path(got["cwd"]).resolve() == work.resolve()
    assert Path(got["package"]) == app / "backend" / "waudio" / "__init__.py", got["package"]
    assert Path(got["frontend"]) == app / "frontend", got["frontend"]
    assert Path(got["config"]) == app / "config.toml", got["config"]  # the default, when WAUDIO_CONFIG is unset
    assert Path(got["example"]) == app / "config.example.toml" and got["version"] == waudio.VERSION
    assert [Path(got[k]) for k in ("repo", "worker", "models")] == [app, app / "backend", app / "backend"], got
    assert not list(app.rglob("__pycache__")), "running the engine wrote into the app"
    v = subprocess.run(["codesign", "--verify", "--strict", "--deep", str(out)], capture_output=True, text=True)
    assert v.returncode == 0, v.stderr


built = the_app_carries_the_extension()
the_app_holds_its_own_code(built)
the_app_needs_no_checkout(built)
the_engine_finds_everything_inside_the_app(built)
print("safari checks: ok")
