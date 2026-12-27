"""mac-driver's eyes, the app's side: each request goes to the app (packaging/macos/MacDriver.swift, which holds the
permissions) as a line `WAUDIO_DRIVER {json}`, and its answer comes back as `WAUDIO_SEEN {json}`, matched by its id.
What comes back names what is on the screen: it is checked whole, never logged, never written to disk.
"""
import base64
import itertools
import json
import math
import threading
from dataclasses import replace

from .. import NAME, platforms as osd
from . import Around, Control, Screen

LOOK_S, PICTURE_S, ASK_S, NEAR_S = 0.5, 1.0, 0.5, 0.3  # how long an answer may take
MOST, WALK_MS = 120, 250                  # a look's most controls and longest walk
ROLES = ("button", "field", "text", "link", "row", "checkbox", "radio", "tab", "menu", "menu item", "slider", "image", "other")
NAME_MAX = 400  # judged whole; the model is shown the first 80 characters
OWNER = ("moved", "clicked", "scrolled")
NOT_HOSTED = f"This only works in the {NAME} app."
LATE = "Reading the window took too long."
GARBLED = "The window couldn't be read."
TROUBLES = {"no_access": f"{NAME} needs your permission to use other apps. Allow it in Settings → Permissions.",
            "app_refused": f"macOS doesn't let {NAME} use this app yet. Allow it in System Settings → Privacy & Security."}


def _kind(value, kind):
    if not isinstance(value, kind):
        raise ValueError(f"not a {kind.__name__}")
    return value


def _frame(value):
    if len(_kind(value, list)) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in value):
        raise ValueError("not a frame")
    return tuple(float(v) for v in value)


def _words(value):
    return " ".join(_kind(value, str).split())[:NAME_MAX]


def _control(n, got):
    _kind(got, dict)
    if got["role"] not in ROLES:
        raise ValueError("not a role")
    secure = _kind(got["secure"], bool)
    return Control(n=n, role=got["role"], name=_words(got["name"]), value="" if secure else _words(got["value"]),
                   frame=_frame(got["frame"]), enabled=_kind(got["enabled"], bool), secure=secure, also=_words(got["also"]),
                   focused=_kind(got["focused"], bool), key=str(_kind(got["n"], int)))


def _screen(ident, got):
    """An answer to a look -> Screen; anything of the wrong shape is trouble."""
    try:
        if "trouble" in got:
            return Screen(ident, trouble=TROUBLES.get(got["trouble"], GARBLED))
        s = _kind(got["screen"], dict)
        picture = base64.b64decode(s["picture"], validate=True) if "picture" in s else None
        return Screen(ident, app=_words(s["app"]), bundle=_kind(s["bundle"], str), window=_words(s["window"]),
                      site=_kind(s["site"], str), frame=_frame(s["frame"]),
                      controls=tuple(_control(n, c) for n, c in enumerate(_kind(s["controls"], list), 1)),
                      more=_kind(s["more"], bool), picture=picture, locked=_kind(s["locked"], bool),
                      secure_input=_kind(s["secure_input"], bool), mouse=_frame([*s["mouse"], 0, 0])[:2])
    except (KeyError, TypeError, ValueError):
        return Screen(ident, trouble=GARBLED)


class Eyes:
    leave = ()  # parts of bundle ids: apps a look changes nothing in

    def __init__(self):
        self._ids = itertools.count(1)
        self._waiting = {}  # id -> [answered, the answer]
        self._lock = threading.Lock()
        self._on_owner = None
        osd.HOST_HEARD["WAUDIO_SEEN"] = self._seen

    def _seen(self, line):
        """One answer, on the thread that reads the app: quick, and it never raises."""
        try:
            got = json.loads(line)
            if "owner" in got:
                if self._on_owner and got["owner"] in OWNER:
                    self._on_owner(got["owner"])
                return
            with self._lock:
                waiter = self._waiting.pop(got["id"], None)  # a late or second answer finds nobody
        except Exception:  # garbled (never logged: it may hold what is on the screen)
            return
        if waiter:
            waiter[1] = got
            waiter[0].set()

    def _send(self, do, ident=None, **more):
        osd.say("WAUDIO_DRIVER " + json.dumps({"id": ident or next(self._ids), "do": do, **more}))

    def _ask(self, do, wait_s, ident=None, **more):
        """Send one request and wait for its answer; None when there is none in time."""
        if not osd.HOSTED:
            return None
        ident = ident or next(self._ids)
        waiter = [threading.Event(), None]
        with self._lock:
            self._waiting[ident] = waiter
        try:
            if do in ("look", "check", "near"):  # the app drops one that has waited longer than we do
                more["wait"] = int(wait_s * 1000)
            self._send(do, ident, **more)
            waiter[0].wait(wait_s)
        finally:
            with self._lock:
                self._waiting.pop(ident, None)
        return waiter[1]

    def look(self, picture=False):
        ident = next(self._ids)
        if not osd.HOSTED:
            return Screen(ident, trouble=NOT_HOSTED)
        got = self._ask("look", PICTURE_S if picture else LOOK_S, ident, picture=bool(picture), most=MOST, ms=WALK_MS,
                        leave=list(self.leave))
        return Screen(ident, trouble=LATE) if got is None else _screen(ident, got)

    def check(self, screen, control):
        if not control.key:
            return None
        got = self._ask("check", ASK_S, look=screen.id, n=int(control.key))
        try:
            return replace(control, frame=_frame(got["control"]["frame"]))
        except (KeyError, TypeError, ValueError):  # gone, or no answer
            return None

    def near(self, screen, place):
        """What the app sees around a place in this look's picture -> Around, or None when it can't tell in time."""
        got = self._ask("near", NEAR_S, look=screen.id, x=float(place[0]), y=float(place[1]))
        try:
            got = got["near"]
            size = _frame([0, 0, *got["size"]])[2:]
            if min(size) < 1:
                return None
            return Around(size, tuple((_words(t["said"]), _frame(t["box"])) for t in _kind(got["text"], list)),
                          tuple(_frame(b) for b in _kind(got["shapes"], list)))
        except (KeyError, TypeError, ValueError):
            return None

    def show(self, frame, label, tone, seconds=6):
        if osd.HOSTED:
            self._send("show", **({} if frame is None else {"frame": list(frame), "label": label, "tone": tone, "seconds": seconds}))

    def watch(self, on_owner):
        self._on_owner = on_owner
        if osd.HOSTED:
            self._send("watch", on=on_owner is not None)

    def picture_allowed(self):
        got = self._ask("state", ASK_S)
        allowed = got.get("picture_allowed") if got else None
        return allowed if isinstance(allowed, bool) else None

    def ask_picture(self):
        """Make macOS ask for Screen Recording: only for the owner's own click in Settings."""
        if osd.HOSTED:
            self._send("ask_picture")
