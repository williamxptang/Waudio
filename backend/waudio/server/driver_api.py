"""The settings page's calls for mac-driver and the language model this Mac runs, mixed into api.Api; and the checks
of their two settings sections, [llm] and [mac_driver].

    GET  driver/models          [llm] models_dir and the language models found there (mac_driver/models.py)
    POST driver/models/pick     native folder picker -> sets [llm] models_dir -> the models found
    POST driver/load            load the model, off the request (the state says "loading", then any problem)
    POST driver/unload          free its memory (not while mac-driver runs)
    POST driver/toggle          start mac-driver (only when it is switched on), or stop it
    POST driver/ask-picture     make macOS ask for Screen Recording: only ever the owner's click
"""
import logging, plistlib, re, threading
from pathlib import Path

from .. import platforms as osd
from ..input.shortcut import ShortcutError, check

log = logging.getLogger("waudio")

ROUTES = {
    ("GET", "driver/models"): "driver_models", ("POST", "driver/models/pick"): "driver_pick_models_dir",
    ("POST", "driver/load"): "driver_load", ("POST", "driver/unload"): "driver_unload",
    ("POST", "driver/toggle"): "driver_toggle", ("POST", "driver/ask-picture"): "driver_ask_picture",
}

IDLE_MINUTES = (0, 1, 2, 5, 10, 15, 30, 60, 180)  # "Unload when idle", as the Model pages offer it
APP_FOLDERS = ("/Applications", "/System/Applications", "/System/Applications/Utilities", "~/Applications")
BUNDLE_ID = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+")
HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)*")
# the three shortcuts, by where each is saved, as a clash names it
SHORTCUTS = {"shortcut": "dictation", "read": "read-aloud", "mac_driver": "mac-driver"}
_loading = threading.Lock()  # held while the model loads: a second click starts no second load


class DriverApi:
    def driver_models(self):
        from ..mac_driver import models
        root = self.app.cfg["llm"]["models_dir"]
        return {"dir": root, "found": Path(root).expanduser().is_dir(), "models": models.scan(root)}

    def driver_pick_models_dir(self):
        path = osd.pick_folder(self.app.cfg["llm"]["models_dir"], "Choose the folder that holds your language models")
        if path:
            self.set_setting("llm", "models_dir", path)
        return self.driver_models()

    def driver_load(self):
        if self.app.llm is None:
            raise ValueError("A part of mac-driver is missing")
        if _loading.acquire(blocking=False):
            threading.Thread(target=self._load_model, daemon=True).start()
        return {}

    def _load_model(self):
        try:
            self.app.llm.load()
        except Exception as e:  # the model's own state says what went wrong
            log.warning(f"the language model didn't load: {e}")
        finally:
            _loading.release()

    def driver_unload(self):
        if self.app.llm is None:
            raise ValueError("A part of mac-driver is missing")
        if self.app.driver.running:
            raise ValueError("mac-driver is using the model: stop it first")
        self.app.llm.unload()
        return {}

    def driver_toggle(self):
        if not self.app.driver.running and not self.app.cfg["mac_driver"]["on"]:
            raise ValueError("mac-driver is switched off: switch it on first")
        self.app.driver.toggle()
        return {}

    def driver_ask_picture(self):
        self.app.driver.ask_picture()
        return {}


def clash(cfg, section, keys):
    """Raise when `keys`, about to be saved as [section]'s shortcut, is one of the other two."""
    for other, name in SHORTCUTS.items():
        if other == section or other == "mac_driver" and not cfg[other]["on"]:  # (off: its shortcut does nothing)
            continue
        try:
            taken = check((cfg.get(other) or {}).get("keys", ""))[0]
        except ShortcutError:
            continue  # an unusable shortcut in the file can't clash
        if keys == taken:
            raise ValueError(f"that is the {name} shortcut")


def validate(cfg, section, key, value):
    """[llm] and [mac_driver] -> the value to save, or ValueError with the reason."""
    match section, key:
        case ("llm", "fast_reading") | ("mac_driver", "on" | "show_only" | "pictures"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} is true or false")
            if key == "on" and value:  # an older setting may hold mac-driver's shortcut
                clash(cfg, "mac_driver", check(cfg["mac_driver"]["keys"])[0])
        case "llm", "models_dir":
            if not isinstance(value, str) or not value.strip() or not Path(value).expanduser().is_dir():
                raise ValueError(f"no folder at {value!r}")
        case "llm", "model":
            from ..mac_driver import models
            if not isinstance(value, str):
                raise ValueError("no model chosen")
            wanted = Path(value).expanduser()
            found = next((m for m in models.scan(cfg["llm"]["models_dir"]) if Path(m["path"]).expanduser() == wanted), None)
            if found is None:
                raise ValueError(f"no language model at {value}")
            if found["why"]:
                raise ValueError(f"can't run this model here: {found['why']}")
        case "llm", "unload_after_minutes":
            if isinstance(value, bool) or value not in IDLE_MINUTES:
                raise ValueError("unload after one of " + ", ".join(map(str, IDLE_MINUTES)) + " minutes")
            value = int(value)
        case "mac_driver", "keys":
            if not isinstance(value, str):
                raise ValueError("a shortcut is text")
            value = check(value)[0]
            clash(cfg, "mac_driver", value)
        case "mac_driver", "never_apps":
            value = _cleaned(value, _app)
        case "mac_driver", "never_sites":
            value = _cleaned(value, _site)
        case "mac_driver", "ask_words":
            value = _cleaned(value, lambda word: word[:60])
        case _:
            from ..mac_driver.options import OPTIONS, allowed
            if section != "llm" or key not in OPTIONS:
                raise ValueError(f"[{section}] {key} can't be changed from the settings page")
            usual, choices = OPTIONS[key]
            if not allowed(key, value):
                raise ValueError(f"{key} is " + ("from {} to {}".format(*choices) if isinstance(choices, tuple)
                                                 else "one of " + ", ".join(map(str, choices))))
            value = type(usual)(value)
    return value


def _cleaned(value, clean):
    """A list the owner typed: each entry trimmed and made `clean`, empty ones and doubles dropped."""
    if not isinstance(value, list) or len(value) > 200 or not all(isinstance(v, str) for v in value):
        raise ValueError("a list of words")
    out = {}
    for entry in filter(None, (v.strip() for v in value)):
        entry = clean(entry)
        out.setdefault(entry.casefold(), entry)
    return list(out.values())


def _app(entry):
    """An app, by its name or its id -> its id as the app itself spells it (what mac-driver compares); the id of an
    app that isn't here is kept as typed."""
    name = entry.removesuffix(".app").casefold()
    for app in _apps():
        if app.stem.casefold() == name and (found := _id(app)):
            return found
    if BUNDLE_ID.fullmatch(entry) and not entry.endswith(".app"):
        return next((found for app in _apps() if (found := _id(app)).casefold() == entry.casefold()), entry)
    raise ValueError(f"no app called “{entry}” on this Mac")


def _apps():
    for folder in APP_FOLDERS:
        yield from sorted(Path(folder).expanduser().glob("*.app"))


def _id(app):
    """An app's bundle id, "" when it can't be read."""
    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            return str(plistlib.load(f)["CFBundleIdentifier"])
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        return ""


def _site(entry):
    """A site or a page's address -> its host name, a non-ASCII one in its punycode form (as a browser has it)."""
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", entry.lower())
    host = re.split(r"[/?#]", host)[0].split("@")[-1]
    host = re.sub(r":\d+$", "", host).removeprefix("*.").rstrip(".")
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        host = ""
    if not HOST.fullmatch(host) or ("." not in host and host != "localhost"):
        raise ValueError(f"“{entry}” is not a web site, such as example.com")
    return host
