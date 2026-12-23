"""Shared by the hub's page checks (test_hub_pages.py, test_hub_owner_pages.py and the test_hub_page_*.py files):
a scratch app on a temporary config,
a stand-in model server (its LLM on the GPU, with Lite and Fast), a copy of the example plugin, and drive(what): the page
driver frontend/tools/hub-pages.mjs in a headless Chrome (needs Google Chrome and node)."""
import json, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
shutil.copy(config.EXAMPLE, tmp)
config.PATH = tmp
from waudio import app as A  # noqa: E402  (after PATH is redirected)
data = Path(tempfile.mkdtemp())
A.osd.data_dir = lambda: data
A.osd.log_dir = lambda: data
KEYCHAIN = {}  # a stand-in keychain: the owner's own is never read or written by a check
A.osd.secret = lambda name: KEYCHAIN.get(name)
A.osd.has_secret = lambda name: name in KEYCHAIN
A.osd.set_secret = lambda name, value: (KEYCHAIN.__setitem__(name, value) if value else KEYCHAIN.pop(name, None)) or True
from modelserver_kit import free_port, wait_for  # noqa: E402
from hub_kit import server, stop_all  # noqa: E402
from plugin_kit import EXAMPLE, core_with_parts  # noqa: E402
from waudio.hub import app as hub_app  # noqa: E402
from waudio.plugins import app as plugin_app  # noqa: E402
from waudio.wbridge import Wbridge  # noqa: E402
from wbridge_kit import Standin  # noqa: E402
from waudio import browsers  # noqa: E402
_core = core_with_parts()
browsers.core_dir = lambda: _core  # (the public copy has no parts' runtime of its own)

p = server(llm_modes={"lite": (), "fast": ()})
plugins = Path(tempfile.mkdtemp())
shutil.copytree(EXAMPLE, plugins / "hello-hub")
# the example with a part for the browser extension: the approval says what the part adds (plan 8)
_m = json.loads((plugins / "hello-hub" / "waudio-plugin.json").read_text())
(plugins / "hello-hub" / "waudio-plugin.json").write_text(json.dumps({**_m, "extension": "extension/part.json"}))
(plugins / "hello-hub" / "extension").mkdir()
(plugins / "hello-hub" / "extension" / "tab.html").write_text("<p>Hello</p>")
(plugins / "hello-hub" / "extension" / "part.json").write_text(json.dumps(
    {"tab": {"label": "Hello", "page": "tab.html"}, "permissions": ["declarativeNetRequest", "declarativeNetRequestFeedback", "scripting", "storage", "tabs",
                                                    "webNavigation", "downloads", "alarms"],
     "host_permissions": ["<all_urls>"]}))
wb = Standin()  # the LLM page asks Wbridge's admin door, and the hub's LLM calls go to its pass-through: a stand-in (not running
# until a check starts it), never the owner's own Wbridge nor its ports
for key, value in (("port", free_port()), ("server_url", f"http://127.0.0.1:{p['relay'].port}"),
                   ("asr", ["server", "mac"]), ("wbridge_url", wb.route)):
    config.set_value("hub", key, value)
# a plugin that is only a part (no process of its own)
(plugins / "part-only").mkdir()
(plugins / "part-only" / "waudio-plugin.json").write_text(json.dumps(
    {"id": "examples.part-only", "name": "Part only", "version": "1.0.0", "waudio_api": ">=1,<2", "private": True,
     "description": "Only a part for the browser extension.", "uses": {"required": [], "optional": []}, "devices": [],
     "actions": [], "extension": "extension/part.json",
     "settings": {"sites": {"type": "string", "title": "Sites it may use", "default": "", "format": "hosts"}}}))
(plugins / "part-only" / "extension").mkdir()
(plugins / "part-only" / "extension" / "tab.html").write_text("<p>Part</p>")
(plugins / "part-only" / "extension" / "part.json").write_text(json.dumps({"tab": {"label": "Part", "page": "tab.html"}}))
config.set_value("plugins", "dirs", [str(plugins)])
a = A.App()
a.cfg = config.load()
a.wbridge = Wbridge(base=wb.base, folder=wb.folder, run=wb.runner, uid=501, poll_s=0.05)
a.hub = hub_app.start(a)
a.plugins = plugin_app.start(a)
assert wait_for(lambda: all(a.hub.router.status()[n]["state"] != "unknown" for n in ("server", "mac")), within=10)


def drive(what, when_ready=None, args=()):
    """What the page driver saw (its last line, JSON). when_ready: run when it prints READY (the page is where the
    check wants it), while it goes on watching the page. args: what the scenario takes (trust: the server's address)."""
    run = subprocess.Popen(["node", str(ROOT / "frontend" / "tools" / "hub-pages.mjs"), a.server.url(), what, *args],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    watchdog = threading.Timer(90, run.kill)  # a driver that hangs fails the check, never the whole run
    watchdog.start()
    try:
        lines = []
        for line in run.stdout:
            lines.append(line)
            if line.strip() == "READY" and when_ready:
                when_ready()
        run.wait(90)
        err = run.stderr.read()
    finally:
        watchdog.cancel()
        if run.poll() is None:
            run.kill()
    assert run.returncode == 0, err[-2000:]
    assert lines, "the driver printed nothing"
    return json.loads(lines[-1])


def close():
    a.plugins.close()
    a.hub.close()
    stop_all()
