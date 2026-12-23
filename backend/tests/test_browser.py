#!/usr/bin/env python3
"""The browser extension (browser/), in a throwaway headless Chrome (needs Google Chrome and node): it
loads, Chrome gives it the id install.sh registers, it reports Waudio's name and version, its scripts parse,
and its copy of the JS client is the client itself. Reading aloud: test_reader_page.py, test_reader_follow.py,
test_reader_change.py and test_reader_stop.py (browser/tools/reader-test.mjs in four runs, each within the fast set's time).

  python3 backend/tests/test_browser.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome
import json, os, re, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
import waudio


def profiles():
    """The throwaway Chrome profiles in the temp folder (chrome.mjs: launch)."""
    prefix = re.search(r"PROFILE_PREFIX = '([^']+)'", (ROOT / "browser" / "tools" / "chrome.mjs").read_text()).group(1)
    return {p.name for p in Path(os.environ.get("TEST_SCRATCH_ORIG_TMPDIR") or tempfile.gettempdir()).glob(prefix + "*")}


def loaded():
    p = subprocess.run(["node", str(ROOT / "browser" / "tools" / "load-test.mjs")], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


def the_extension_loads_with_the_id_install_sh_registers():
    before = profiles()
    ext = loaded()
    assert profiles() <= before, profiles() - before  # no profile of its own left in the system temp folder
    assert ext["name"] == f"{waudio.NAME} for Chrome" and ext["version"] == waudio.VERSION, ext
    home = Path(tempfile.mkdtemp())
    r = subprocess.run(["sh", str(ROOT / "packaging" / "chrome" / "install.sh")], env={**os.environ, "HOME": str(home)},
                       capture_output=True, text=True)
    reg = json.loads((home / f"Library/Application Support/Google/Chrome/NativeMessagingHosts/com.{waudio.NAME.lower()}.read.json").read_text())
    assert r.returncode == 0 and reg["allowed_origins"] == [f"chrome-extension://{ext['id']}/"], (r.stderr, reg, ext)


def its_client_is_the_api_client():
    """Chrome can't load files from outside the extension's folder, so it carries a copy: the same file."""
    assert (ROOT / "browser" / "waudio.js").read_text() == (ROOT / "clients" / "js" / "waudio.js").read_text()


def its_icons_are_the_apps():
    """browser/icons are what packaging/icon/make_icon.py draws now (chrome_icons): the app icon's ring,
    so the two can't drift apart. Remake them with that script after changing the app icon."""
    sys.path.insert(0, str(ROOT / "packaging" / "icon"))
    import make_icon
    from PIL import Image
    drawn = make_icon.chrome_icons()
    assert sorted(drawn) == [16, 32, 48, 128]
    for size, img in drawn.items():
        have = Image.open(ROOT / "browser" / "icons" / f"{size}.png").convert("RGBA")
        assert have.size == (size, size) and have.tobytes() == img.tobytes(), f"browser/icons/{size}.png is not make_icon.py's"


def every_script_parses():
    """A script that no longer parses (the page scripts, the popup, the drivers in tools/)."""
    scripts = [p for p in (ROOT / "browser").rglob("*") if p.suffix in (".js", ".mjs") and "_metadata" not in p.parts]
    found = {p.relative_to(ROOT / "browser").as_posix() for p in scripts}
    assert {"background.js", "waudio.js", "reader/extract.js", "reader/speak.js", "reader/reader.js", "popup/popup.js"} <= found, found
    bad = [(str(p.relative_to(ROOT)), r.stderr.strip()[:200]) for p in scripts
           if (r := subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)).returncode]
    assert not bad, bad


def waudio_for_chrome_runs_its_plugins_parts():
    """Plan 8: Waudio for Chrome assembled with two stand-in parts, in a test Chrome with Waudio's real helper and the
    app's link (a stand-in app on its own socket): the parts' tabs follow Waudio's own in the owner's order, a part's
    tab is its own page in a frame that talks to its background; each part's storage keys, rule ids and alarms are its
    own, a part with inbound "none" hears nothing; a download is named by the part that claimed it (the later claim
    alone); messages go both ways over the link, one over 1 MB in pieces; the app's reload takes the running extension down
    (Chrome then loads the new copy; a headless Chrome doesn't bring a DevTools-loaded extension back)."""
    if not (ROOT / "browser" / "core" / "parts.js").exists():  # the public copy: no parts' runtime, nothing to run
        print("browser: plugin parts not checked (this copy has no browser/core)")
        return
    import socket, threading, time
    from waudio.plugins.assemble import assemble
    from waudio.plugins.link import Links
    from waudio.plugins.manifest import load
    tmp = Path(tempfile.mkdtemp())
    fake = {"waudio-plugin.json": {"id": "tests.fake", "name": "Fake", "version": "1.0.0", "waudio_api": ">=1,<2",
                                   "description": "A stand-in part.", "private": True, "run": ["python3", "never.py"],
                                   "extension": "extension/part.json"},
            "extension/part.json": {"tab": {"label": "Fake", "page": "tab.html"}, "background": "bg.js",
                                    "rules": [{"id": "block", "path": "block.json", "enabled": True}],
                                    "dynamic_rules": 3, "session_rules": 1, "native": True,
                                    "permissions": ["declarativeNetRequest", "downloads", "alarms", "scripting"],
                                    "host_permissions": ["<all_urls>"]},
            "extension/block.json": [{"id": 1, "action": {"type": "block"},
                                      "condition": {"urlFilter": "||blocked.example", "resourceTypes": ["image"]}}],
            "extension/tab.html": '<!doctype html><script src="/core/part-page.js"></script><p id="t">fake tab</p>'
                                  '<div style="height:900px">a tall page</div>'
                                  '<script src="tab.js"></script>',
            "extension/tab.js": "part.badge('7'); part.storage.set({ fromTab: part.tab });\n"
                                "part.send({ ask: 'hi' }).then(r => { document.getElementById('t').textContent = "
                                "'answer:' + r.said; });\n",
            "extension/inject.js": "document.title + ' / injected'",
            "extension/bg.js": "export function start(ctx) {\n"
                               "  const seen = globalThis.__fake = { native: [], filenames: 0 };\n"
                               "  globalThis.__fakeCtx = ctx;\n"
                               "  ctx.onMessage(m => (m.ask ? { said: m.ask + ' back' } : m.claimAll ? (ctx.downloads.claim({}), 'claimed') : undefined));\n"
                               "  ctx.storage.set({ k: 1 });\n"
                               "  ctx.native.onMessage(b => { seen.native.push(b.big ? { bigLength: b.big.length } : b);"
                               " if (b.ping) ctx.native.send({ pong: b.ping }); });\n"
                               "  globalThis.__inject = tabId => chrome.scripting.executeScript({ target: { tabId }, files: [ctx.path('inject.js')] })"
                               ".then(r => r[0].result, e => String(e.message));\n"
                               "  ctx.onFilename(item => { seen.filenames++; return item.url.startsWith('blob:') ? undefined"
                               " : { filename: 'fake-' + item.id + '.bin' }; });\n"
                               "}\n"}
    other = {"waudio-plugin.json": {"id": "tests.other", "name": "Other", "version": "1.0.0", "waudio_api": ">=1,<2",
                                    "description": "Another.", "private": True, "extension": "extension/part.json"},
             "extension/part.json": {"tab": {"label": "Other", "page": "tab.html"}, "background": "bg.js",
                                     "dynamic_rules": 2, "inbound": "none"},
             "extension/tab.html": "<p>other</p>",
             "extension/bg.js": "export function start(ctx) {\n  globalThis.__otherCtx = ctx;\n"
                                "  ctx.onMessage(() => ({ heard: true }));  // inbound none: never called\n"
                                "  ctx.onFilename(item => { globalThis.__other = (globalThis.__other || 0) + 1;"
                                " return { filename: 'other-' + item.id + '.bin' }; });\n}\n"}
    parts = []
    for files in (fake, other):
        folder = tmp / files["waudio-plugin.json"]["id"]
        for name, body in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(body if isinstance(body, str) else json.dumps(body))
        m = load(folder)
        parts.append((m.id, m.name, m.part))
    built = assemble(ROOT / "browser", parts, tmp / "extension")
    assert built["parts"] == ["tests.fake", "tests.other"] and not built["refused"], built

    sock_path = tmp / "w.sock"  # the stand-in app: its link, as the app's socket gives it
    back, reloads = [], []
    links = Links(lambda env, link: back.append(env))
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            line = b""
            while not line.endswith(b"\n"):
                part = conn.recv(1)
                if not part:
                    break
                line += part
            if json.loads(line or b"{}").get("cmd") == "link":
                threading.Thread(target=links.attach, args=(conn,), daemon=True).start()
            else:
                conn.close()

    def app():  # once linked: a ping and a message over Chrome's 1 MB; the part's "reload now" gets a reload
        end = time.monotonic() + 140
        while time.monotonic() < end and not any(l["assembly"] for l in links.status()):
            time.sleep(0.1)
        links.send("plugin:tests.fake", {"ping": 1})
        links.send("plugin:tests.fake", {"big": "y" * 1_500_000})
        # a stale piece (an app restarted: its ids begin again), then a real two-piece message under the same id: only
        # the real one's pieces are joined
        whole = json.dumps({"ch": "plugin:tests.fake", "id": "w1", "body": {"joined": 1}})
        line = links.links[0]["out"]  # (straight onto the link's line: the helper passes small envelopes on whole)
        line.put(({"ch": "plugin:tests.fake", "id": "w1", "part": 0, "of": 3, "chunk": "stale"}, 0))
        line.put(({"ch": "plugin:tests.fake", "id": "w1", "part": 0, "of": 2, "chunk": whole[:20]}, 0))
        line.put(({"ch": "plugin:tests.fake", "id": "w1", "part": 1, "of": 2, "chunk": whole[20:]}, 0))
        while time.monotonic() < end and not any(e.get("body", {}).get("reloadNow") for e in back):
            time.sleep(0.1)
        reloads.append(links.send("core", {"cmd": "reload"}))

    threading.Thread(target=serve, daemon=True).start()
    threading.Thread(target=app, daemon=True).start()
    p = subprocess.run(["node", str(ROOT / "browser" / "tools" / "parts-test.mjs"), str(tmp / "extension"),
                        str(sock_path)], capture_output=True, text=True, timeout=150)
    srv.close()
    links.close()
    assert p.returncode == 0, p.stderr[-3000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["linked"], out
    assert out["tabs"][:2] == ["Read aloud", "OCR"] and out["tabs"][-2:] == ["Fake (7)", "Other"], out["tabs"]
    assert out["frame"] == "answer:hi back" and out["frameHeight"].endswith("px"), out
    assert int(out["frameHeight"][:-2]) >= 900 and out["frameScrolls"] is False, out  # one scroll bar: the popup's
    assert out["toNone"] == "no answer" and out["started"] == {"tests.fake": "ok", "tests.other": "ok"}, out
    assert out["keys"] == ["plugin:tests.fake:fromTab", "plugin:tests.fake:k"] and isinstance(out["fromTab"], int), out
    assert "tests.fake/block" in out["rulesets"], out["rulesets"]
    assert out["ranges"] == {"fake": {"first": 1, "last": 3}, "other": {"first": 4, "last": 5},
                             "fakeSession": {"first": 1, "last": 1}}, out["ranges"]
    assert out["ownRule"] == "added" and "outside its range" in out["otherRule"] and "outside" in out["sessionRule"], out
    assert "part:tests.fake:tick" in out["alarms"], out["alarms"]
    assert out["injected"] == "page / injected", out["injected"]  # ctx.path: its own file, injected by its own call
    assert [n.split("-")[0] for n in out["downloads"]] == ["fake", "other", "other"], out["downloads"]
    assert out["asked"] == {"fake": 1, "other": 2}, out["asked"]  # the exact claim: the later origin claim not asked
    assert out["popupClosed"], out  # part.close() from a part's frame closed the popup
    assert out["native"] == [{"ping": 1}, {"bigLength": 1_500_000}, {"joined": 1}], out["native"]
    assert {"ch": "plugin:tests.fake", "body": {"pong": 1}} in [{k: e[k] for k in ("ch", "body")} for e in back], back
    assert out["beforeReload"] >= 1 and out["markHeld"] and reloads == [1], (out, back, reloads)
    assert out["reloaded"], (out, back, reloads)  # the reload took the marked worker down (gone, or a new one)


def a_test_chrome_never_asks_for_the_owners_keychain():
    """Every test Chrome runs with a mock keychain and basic password storage, whatever its caller passes: without
    them Chrome for Testing asks macOS for "Chromium Safe Storage" with a password dialog on the owner's screen."""
    script = ("import { launch } from " + json.dumps((ROOT / "browser" / "tools" / "chrome.mjs").as_uri()) + ";\n"
              "const c = await launch([]);\n"
              "try { const t = await c.open('chrome://version');\n"
              "  console.log(await c.until(() => c.evaluate(t, \"document.getElementById('command_line')?.textContent || ''\"), 8000)); }\n"
              "finally { await c.close(); }\n")
    p = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr[-2000:]
    line = p.stdout.strip()
    assert "--headless" in line, line  # (the page did show the command line)
    assert "--use-mock-keychain" in line and "--password-store=basic" in line, line


def core_keeps_no_rules_of_its_own():
    """Waudio for Chrome's own code adds no dynamic or session rules: every rule id belongs to a part's range, so a
    part's rules and core's can never replace each other's (only the part runtime touches them, for the parts)."""
    found = [f"{f.relative_to(ROOT)}: {n}" for f in (ROOT / "browser").rglob("*.js")
             if "tools" not in f.relative_to(ROOT / "browser").parts and f.name != "parts.js"
             for n, line in enumerate(f.read_text().splitlines(), 1)
             if "updateDynamicRules" in line or "updateSessionRules" in line]
    assert not found, found


def the_tests_chrome_is_chrome_for_testing():
    """The tests' Chrome, with no $CHROME: the newest Chrome for Testing (puppeteer's cache first, then agent-browser's),
    the same from the runner and from chrome.mjs; with none, no Chrome at all (the checks are skipped), never the
    owner's own Google Chrome. (A made-up home folder.)"""
    import tempfile, sys
    sys.path.insert(0, str(ROOT / "backend" / "tests"))
    from run import test_chrome
    cft = "Google Chrome for Testing"
    home = Path(tempfile.mkdtemp())
    def chrome(folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / cft).write_text("")
        return str(folder / cft)
    old = chrome(home / ".cache/puppeteer/chrome/mac_arm-147.0.7727.9/chrome-mac-arm64" / f"{cft}.app/Contents/MacOS")
    new = chrome(home / ".cache/puppeteer/chrome/mac_arm-148.0.7778.167/chrome-mac-arm64" / f"{cft}.app/Contents/MacOS")
    other = chrome(home / ".agent-browser/browsers/chrome-149.0.1.1" / f"{cft}.app/Contents/MacOS")
    js = lambda h: subprocess.run(["node", "--input-type=module", "-e", "import { testChrome } from " + json.dumps(
        (ROOT / "browser" / "tools" / "chrome.mjs").as_uri()) + "; console.log(testChrome(" + json.dumps(str(h)) + "))"],
        capture_output=True, text=True, timeout=30).stdout.strip()
    assert test_chrome(home) == new == js(home), (test_chrome(home), js(home))  # the newest, puppeteer's first
    assert old != new and other
    empty = Path(tempfile.mkdtemp())
    assert test_chrome(empty) == "" == js(empty), (test_chrome(empty), js(empty))  # none: never the owner's Chrome
    (Path(new)).unlink()
    assert test_chrome(home) == old == js(home)
    for f in (old,):
        Path(f).unlink()
    assert test_chrome(home) == other == js(home)  # agent-browser's when puppeteer has none


the_tests_chrome_is_chrome_for_testing()
core_keeps_no_rules_of_its_own()
a_test_chrome_never_asks_for_the_owners_keychain()
the_extension_loads_with_the_id_install_sh_registers()
its_client_is_the_api_client()
its_icons_are_the_apps()
every_script_parses()
waudio_for_chrome_runs_its_plugins_parts()
print("browser checks: ok")
