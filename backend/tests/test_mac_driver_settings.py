#!/usr/bin/env python3
"""mac-driver's settings and calls (server/driver_api.py): [llm] and [mac_driver] saved when good, refused with why when
not (the three shortcuts never the same, lists cleaned), and each driver/… call reaching the app, a load off the request.
On a temporary config; the model folder's scan (mac_driver/models.py), the model and the driver are stand-ins.

  python3 backend/tests/test_mac_driver_settings.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import logging, plistlib, shutil, sys, tempfile, threading, types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
shutil.copy(config.EXAMPLE, tmp)
config.PATH = tmp
from waudio import app as A  # noqa: E402  (after PATH is redirected)
from waudio.server import driver_api  # noqa: E402
from waudio.server.api import Api  # noqa: E402
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.permissions = lambda: {"accessibility": True, "microphone": True}
A.osd.login_item = lambda enable=None: False

models_dir = Path(tempfile.mkdtemp())
FOUND = [{"path": str(models_dir / "good"), "name": "good", "size_gb": 20.0, "model_type": "qwen4", "why": ""},
         {"path": str(models_dir / "bad"), "name": "bad", "size_gb": 3.0, "model_type": "other", "why": "Not one it can run."}]
scanned = []
sys.modules["waudio.mac_driver.models"] = types.SimpleNamespace(scan=lambda root: scanned.append(root) or FOUND)

apps = Path(tempfile.mkdtemp())
(apps / "Post Box.app" / "Contents").mkdir(parents=True)
(apps / "Post Box.app" / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.postbox"}))
driver_api.APP_FOLDERS = (str(apps),)

a = A.App()
a.start_keyboard = a.send_pill_style = a.refresh = lambda *x: None  # no real key listener, no pill
api = Api(a)


def set_(section, key, value):
    code, out = api.call("POST", "settings", {"section": section, "key": key, "value": value})
    return code, out.get("error")


def saved(section, key, value, becomes=None):
    code, why = set_(section, key, value)
    assert code == 200, (section, key, value, why)
    want = value if becomes is None else becomes
    assert a.cfg[section][key] == want == config.load(tmp)[section][key], (section, key, a.cfg[section][key], want)


def refused(section, key, value, says=""):
    before = a.cfg.get(section, {}).get(key)
    code, why = set_(section, key, value)
    assert code == 400 and says in why, (section, key, value, code, why)
    assert a.cfg.get(section, {}).get(key) == before == config.load(tmp).get(section, {}).get(key), (section, key, value)


saved("llm", "models_dir", str(models_dir))
refused("llm", "models_dir", str(models_dir / "nowhere"), "no folder")
refused("llm", "models_dir", "", "no folder")
saved("llm", "model", str(models_dir / "good"))
refused("llm", "model", str(models_dir / "bad"), "Not one it can run.")
refused("llm", "model", str(models_dir / "absent"), "no language model")
for key in ("fast_reading",):
    saved("llm", key, False)
    refused("llm", key, "yes", "true or false")
for key in ("on", "show_only", "pictures"):
    saved("mac_driver", key, not a.cfg["mac_driver"][key])
    refused("mac_driver", key, 1, "true or false")
for minutes in (0, 30, 180):
    saved("llm", "unload_after_minutes", minutes)
for bad in (7, -1, True, "30", 30.5):
    refused("llm", "unload_after_minutes", bad, "unload after")
for key, good, bad in (("thinking", ("low", "xhigh", "off"), (True, "medium", None)), ("temperature", (0.7, 2.0, 0.0), (-0.1, 2.1, True, "1", float("nan"))),
                       ("top_p", (0.05, 1.0), (0, 1.5)), ("top_k", (20, 0), (7, False)), ("answer_tokens", (4000, 300), (0, 5000)),
                       ("context_tokens", (64000, 9000), (100, "9000")), ("draft", ("off", "4", "auto"), (4, "9", None)),
                       ("compress_bits", (8, 0), (6, False)), ("cache_gb", (32, 8), (0, 64)), ("fast_reading_from", (1024, 128), (0, [128]))):
    for value in good:
        saved("llm", key, value)
    for value in bad:
        refused("llm", key, value, f"{key} is ")
saved("llm", "temperature", 1, 1.0)
assert type(a.cfg["llm"]["temperature"]) is float, "a whole number stays what the file calls it"
saved("llm", "temperature", 0.0)
from waudio.mac_driver.options import OPTIONS, option  # noqa: E402
fresh = config.load(config.EXAMPLE)["llm"]
assert {k: fresh[k] for k in OPTIONS} == {k: usual for k, (usual, _) in OPTIONS.items()} == {k: option({}, k) for k in OPTIONS}, fresh
refused("llm", "port", 1, "can't be changed")
refused("mac_driver", "secret", 1, "can't be changed")

# the three shortcuts are never the same, whichever is changed (spelled another way too)
dictate, read = a.cfg["shortcut"]["keys"], a.cfg["read"]["keys"]
saved("mac_driver", "keys", "Ctrl+Alt+G", "ctrl+alt+g")
refused("mac_driver", "keys", "g", "modifier")
refused("mac_driver", "keys", 5, "text")
refused("mac_driver", "keys", dictate, "the dictation shortcut")
refused("mac_driver", "keys", read, "the read-aloud shortcut")
refused("shortcut", "keys", "alt+ctrl+g", "the mac-driver shortcut")
refused("read", "keys", "alt+ctrl+g", "the mac-driver shortcut")
a.cfg["mac_driver"]["on"] = False  # off: its shortcut does nothing, so it takes none away
saved("read", "keys", "alt+ctrl+g", "ctrl+alt+g")
a.cfg["mac_driver"]["on"] = True
saved("shortcut", "keys", "alt+j")
saved("read", "keys", "alt+k")
a.cfg["mac_driver"].update(keys="alt+k", on=False)  # a file written by hand
config.set_value("mac_driver", "keys", "alt+k")
config.set_value("mac_driver", "on", False)
refused("mac_driver", "on", True, "the read-aloud shortcut")

# lists: trimmed, no doubles; an app by name or id; a site as its host name
saved("mac_driver", "never_apps", [" post box ", "com.example.postbox", "com.apple.mail", ""],
      ["com.example.postbox", "com.apple.mail"])
refused("mac_driver", "never_apps", ["No Such App"], "no app called")
logged = []
keep = logging.Handler()
keep.emit = lambda record: logged.append(record.getMessage())
logger = logging.getLogger("waudio")
level = logger.level
logger.addHandler(keep); logger.setLevel(logging.INFO)
saved("mac_driver", "ask_words", ["frobnicate"])
logger.removeHandler(keep); logger.setLevel(level)
assert logged and not any("frobnicate" in line for line in logged), logged
refused("mac_driver", "never_apps", ["Gone.app"], "no app called")
saved("mac_driver", "never_apps", ["COM.Example.PostBox", "Org.Unknown.App"], ["com.example.postbox", "Org.Unknown.App"])
saved("mac_driver", "never_sites", ["https://me@Bank.Example.com:443/a?b", "*.shop.example", "bank.example.com.", "localhost"],
      ["bank.example.com", "shop.example", "localhost"])
saved("mac_driver", "never_sites", ["https://Bücher.example/x", "例子.中国"],
      ["xn--bcher-kva.example", "xn--fsqu00a.xn--fiqs8s"])
for bad in ("com", "two words", "http://", "ü" * 70 + ".example"):
    refused("mac_driver", "never_sites", [bad], "not a web site")
saved("mac_driver", "ask_words", ["  Pay ", "pay", "", "送出", "x" * 90], ["Pay", "送出", "x" * 60])
refused("mac_driver", "ask_words", "pay", "a list")
refused("mac_driver", "ask_words", [1], "a list")


# the calls
class Model:
    loaded = loading = False
    def __init__(self):
        self.go, self.done, self.calls = threading.Event(), threading.Event(), []

    def snapshot(self):
        return {}

    def load(self):
        assert self.go.wait(10)
        self.calls.append("load")
        self.done.set()
        raise RuntimeError("no room")

    def unload(self):
        self.calls.append("unload")


a.llm = model = Model()
a.driver = types.SimpleNamespace(running=False, snapshot=lambda: {}, toggle=lambda: model.calls.append("toggle"), ask_picture=lambda: model.calls.append("ask"))

code, out = api.call("GET", "driver/models", {})
assert code == 200 and out == {"dir": str(models_dir), "found": True, "models": FOUND} and scanned[-1] == str(models_dir), out
A.osd.pick_folder = lambda start, prompt: None  # cancelled
assert api.call("POST", "driver/models/pick", {})[1]["dir"] == str(models_dir)
other = tempfile.mkdtemp()
A.osd.pick_folder = lambda start, prompt: other
assert api.call("POST", "driver/models/pick", {})[1]["dir"] == other and config.load(tmp)["llm"]["models_dir"] == other

before = set(threading.enumerate())
assert api.call("POST", "driver/load", {}) == (200, {}) and not model.done.is_set(), "the request doesn't wait for the load"
assert api.call("POST", "driver/load", {}) == (200, {})  # a second click while it loads
loads = set(threading.enumerate()) - before
assert len(loads) == 1, f"two quick clicks: one load, not {len(loads)}"
model.go.set()
for t in loads:
    t.join(10)
assert model.calls == ["load"], model.calls
keep, a.llm = a.llm, None  # its part missing: said, not an error of ours
for path in ("load", "unload"):
    code, out = api.call("POST", f"driver/{path}", {})
    assert code == 400 and "missing" in out["error"], (path, code, out)
a.llm = keep
for path in ("unload", "ask-picture"):
    assert api.call("POST", f"driver/{path}", {}) == (200, {}), path
a.cfg["mac_driver"]["on"] = False
code, out = api.call("POST", "driver/toggle", {})
assert code == 400 and "switched off" in out["error"], ("no start while off", code, out)
a.driver.running = True  # stopping is always allowed
assert api.call("POST", "driver/toggle", {}) == (200, {})
code, out = api.call("POST", "driver/unload", {})
assert code == 400 and "stop it first" in out["error"], ("no unload while it runs", code, out)
a.driver.running, a.cfg["mac_driver"]["on"] = False, True
assert api.call("POST", "driver/toggle", {}) == (200, {})
assert model.calls == ["load", "unload", "ask", "toggle", "toggle"], model.calls

FOUND.clear()  # no models in the folder; then no folder
assert api.call("GET", "driver/models", {})[1] == {"dir": other, "found": True, "models": []}
a.cfg["llm"]["models_dir"] = str(Path(other) / "gone")
out = api.call("GET", "driver/models", {})[1]
assert out["found"] is False and out["models"] == [], out
a.server.stop()
print("mac-driver settings checks: ok")
