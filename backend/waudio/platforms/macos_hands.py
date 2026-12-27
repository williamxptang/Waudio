"""mac-driver's hands on macOS: the pointer and the keyboard (the other parts import mac_driver/hands.py). Every event
is made from a private event source, carries OWN_EVENT (so the owner's own hand can be told apart) and leaves through
`_post`. stopped() is looked at before each one and during every wait, and whatever happens no button or key stays down.
"""
import os
import threading
import time
import unicodedata

import Quartz
from AppKit import NSFileManager, NSWorkspace, NSWorkspaceOpenConfiguration
from Foundation import NSURL, NSDictionary

from .. import NAME
from ..mac_driver import TOUCHES, Trouble, Unclear
from . import macos as mac

MOVE_STEPS, STEP_S = 6, 0.02  # a move takes about 0.12 s
CLICK_S = 0.02                # a button stays down this long
PIECE = 20                    # characters typed between two looks at stopped()
APPS_KEPT_S = 300             # the list of installed apps is read again after this
APP_FOLDERS = ("/Applications", "/System/Applications", "~/Applications", "/System/Library/CoreServices/Finder.app")

MODIFIERS = {"cmd": (55, Quartz.kCGEventFlagMaskCommand), "shift": (56, Quartz.kCGEventFlagMaskShift),
             "alt": (58, Quartz.kCGEventFlagMaskAlternate), "ctrl": (59, Quartz.kCGEventFlagMaskControl),
             "fn": (63, Quartz.kCGEventFlagMaskSecondaryFn)}
SAME = {"command": "cmd", "option": "alt", "control": "ctrl", "escape": "esc", "enter": "return", "backspace": "delete",
        "plus": "=", "minus": "-"}
_FN = Quartz.kCGEventFlagMaskSecondaryFn  # a real keyboard sends it with these keys; some shortcuts need it
_ARROW = _FN | Quartz.kCGEventFlagMaskNumericPad
KEYS = {"return": (36, 0), "tab": (48, 0), "space": (49, 0), "delete": (51, 0), "esc": (53, 0), "forwarddelete": (117, _FN),
        "left": (123, _ARROW), "right": (124, _ARROW), "down": (125, _ARROW), "up": (126, _ARROW),
        "home": (115, _FN), "end": (119, _FN), "pageup": (116, _FN), "pagedown": (121, _FN),
        **{f"f{i}": (vk, _FN) for i, vk in enumerate((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111), 1)}}
QWERTY = {**dict(zip("asdfhgzxcv", range(10))), **dict(zip("bqweryt", range(11, 18))),
          **dict(zip("123465=97-80]ou[ip", range(18, 36))), **dict(zip("lj'k;\\,/nm.", range(37, 48))), "`": 50}
SCROLL = {"up": (3, 0), "down": (-3, 0), "left": (0, 3), "right": (0, -3)}  # lines down the page, lines across

_sleep = time.sleep  # (a test replaces these four: nothing is posted or opened in one)


def _post(event):
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _pointer():
    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return p.x, p.y


def _wait(done, most_s, halt):
    """Wait for done in short steps, so that a stop is heard at once; give up after most_s."""
    end = time.monotonic() + most_s
    while not done.wait(0.02) and time.monotonic() < end:
        if halt():
            raise _Stopped


def _launch(path, halt):
    failed, done = [], threading.Event()

    def after(app, error):
        if error:
            failed.append(error)
        done.set()

    NSWorkspace.sharedWorkspace().openApplicationAtURL_configuration_completionHandler_(
        NSURL.fileURLWithPath_(path), NSWorkspaceOpenConfiguration.configuration(), after)
    _wait(done, 3, halt)
    if failed:
        raise Trouble("That app wouldn't open.")


def _key_code(char, halt):
    """Where char is on the keyboard in use (macOS wants the layout asked on the main thread)."""
    found, done = [QWERTY[char]], threading.Event()

    def ask():
        try:
            with mac._ask_input_source:
                found[0] = mac._lookup_paste_key(char, QWERTY[char])
        finally:
            done.set()

    if threading.current_thread() is threading.main_thread():
        ask()
    else:
        mac.run_on_main(ask)
        _wait(done, 0.5, halt)
    return found[0]


def _keys(names, halt):
    """("cmd", "shift", "n") -> ([modifiers' (code, flag)], [(code, flags)]); all known, or Trouble before any is pressed."""
    held, pressed = [], []
    for said in names:
        name = said.strip().lower()
        if len(name) > 1:
            name = name.replace(" ", "").replace("_", "").replace("-", "")
        name = SAME.get(name, name)
        if name in MODIFIERS:
            if MODIFIERS[name] not in held:
                held.append(MODIFIERS[name])
        elif name in KEYS:
            pressed.append(KEYS[name])
        elif name in QWERTY:
            pressed.append((_key_code(name, halt), 0))
        else:
            raise Unclear(f"I don't know the key “{said}”.")
    if not held and not pressed:
        raise Unclear("There is no key to press.")
    return held, pressed


def _plain(name):
    name = unicodedata.normalize("NFKC", name).casefold().replace(" ", "")
    return name.removesuffix(".app")


def _names(path):
    """Every name an app goes by: its file, what Finder shows, and its names in every language it brings."""
    names = [os.path.basename(path).removesuffix(".app"), str(NSFileManager.defaultManager().displayNameAtPath_(path))]
    resources = os.path.join(path, "Contents", "Resources")
    tables = [os.path.join(path, "Contents", "Info.plist"), os.path.join(resources, "InfoPlist.loctable")]
    try:
        tables += [os.path.join(resources, d, "InfoPlist.strings") for d in os.listdir(resources) if d.endswith(".lproj")]
    except OSError:
        pass
    for table in tables:
        got = NSDictionary.dictionaryWithContentsOfFile_(table)
        if not got:
            continue
        for words in got.values() if table.endswith(".loctable") else [got]:
            for key in ("CFBundleDisplayName", "CFBundleName"):
                if hasattr(words, "get") and words.get(key):
                    names.append(str(words[key]))
    return list(dict.fromkeys(n.removesuffix(".app") for n in names if n))


def _installed(folders=APP_FOLDERS):
    """[(path, names)] of the apps in the usual folders and one folder down (Utilities, a maker's own folder)."""
    paths = []

    def scan(folder, depth):
        if folder.endswith(".app"):
            paths.append(folder)
            return
        try:
            inside = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            return
        for e in inside:
            if e.name.endswith(".app"):
                paths.append(e.path)
            elif depth and e.is_dir():
                scan(e.path, depth - 1)

    for folder in folders:
        scan(os.path.expanduser(folder), 1)
    return [(p, _names(p)) for p in paths if os.path.exists(p)]


def _bundle_id(path):
    info = NSDictionary.dictionaryWithContentsOfFile_(os.path.join(path, "Contents", "Info.plist"))
    return str((info or {}).get("CFBundleIdentifier") or "")


def find_app(said, apps):
    """The path of the app the owner named: an exact name first, else the only name that holds what was said."""
    want = _plain(said)
    hits = [a for a in apps if want in map(_plain, a[1])]
    if not hits and len(want) >= (3 if want.isascii() else 2):
        hits = [a for a in apps if any(want in _plain(n) for n in a[1])]
    if not hits:
        raise Unclear(f"I can't find an app called “{said}”.")
    if len({os.path.basename(path) for path, _ in hits}) > 1:  # (two copies of one app: the first will do)
        raise Unclear(f"More than one app matches “{said}”: " + ", ".join(names[0] for _, names in hits[:5]) + ".")
    return hits[0][0]


class _Stopped(Exception):
    pass


class Hands:
    def __init__(self, allowed=None):
        """allowed(bundle id) -> may `open` launch this app; asked right before it does."""
        self._allowed = allowed
        self._lock = threading.Lock()
        self._dragged_from = None  # where the drag under way began
        self._held = {}  # what is down now, oldest first: ("key", code) -> flag, ("button", button) -> where
        self._releases = 0
        self._source = None
        self._apps, self._apps_at, self._apps_read = [], 0.0, threading.Event()
        self._read_apps()

    def do(self, command, screen, stopped):
        """-> False when it was stopped before its end: some of it may be done."""
        if command.name not in TOUCHES:  # point, say, wait, done
            return True
        unheard = mac.HOSTED and not mac._host_ready.is_set()  # the app hasn't said yet: asking would wait for it
        if not unheard and mac.permissions().get("accessibility") is False:
            raise Trouble(f"{NAME} needs your permission to use other apps. Allow it in Settings → Permissions.")
        releases = self._releases

        def halt():  # also after release() from another thread
            return stopped() or releases != self._releases

        if halt():
            return False
        if self._source is None:
            self._source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
        try:
            getattr(self, "_" + command.name)(command, screen, halt)
            return True
        except _Stopped:
            return False
        finally:
            with self._lock:
                self._let_go()

    def release(self):
        with self._lock:
            self._releases += 1
            self._let_go()

    # ---------- events ----------

    def _flags(self):
        flags = 0
        for (kind, _), flag in self._held.items():
            if kind == "key":
                flags |= flag
        return flags

    def _send(self, event, flags=0):
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGEventSourceUserData, mac.OWN_EVENT)
        _post(event)

    def _key(self, code, down, flags):
        self._send(Quartz.CGEventCreateKeyboardEvent(self._source, code, down), flags)

    def _mouse(self, kind, at, button=Quartz.kCGMouseButtonLeft, clicks=0):
        event = Quartz.CGEventCreateMouseEvent(self._source, kind, at, button)
        if clicks:
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, clicks)
        self._send(event, self._flags())

    def _go(self, halt):
        if halt():
            raise _Stopped

    def _key_down(self, halt, code, flag, extra=0):
        with self._lock:
            self._go(halt)
            self._held["key", code] = flag
            self._key(code, True, self._flags() | extra)

    def _key_up(self, code, extra=0):
        with self._lock:
            if self._held.pop(("key", code), None) is not None:  # release() may have been first
                self._key(code, False, self._flags() | extra)

    def _button_down(self, halt, at, button, clicks=1):
        down = Quartz.kCGEventRightMouseDown if button == Quartz.kCGMouseButtonRight else Quartz.kCGEventLeftMouseDown
        with self._lock:
            self._go(halt)
            self._held["button", button] = (at, clicks)
            self._mouse(down, at, button, clicks)

    def _button_up(self, button):
        up = Quartz.kCGEventRightMouseUp if button == Quartz.kCGMouseButtonRight else Quartz.kCGEventLeftMouseUp
        with self._lock:
            held = self._held.pop(("button", button), None)
            if held:
                self._mouse(up, held[0], button, held[1])

    def _let_go(self):
        """Lift everything that is down, newest first (the lock is held)."""
        for kind, what in reversed(list(self._held)):
            value = self._held.pop((kind, what))
            if kind == "key":
                self._key(what, False, self._flags())
            else:
                up = Quartz.kCGEventRightMouseUp if what == Quartz.kCGMouseButtonRight else Quartz.kCGEventLeftMouseUp
                at = value[0]
                if self._dragged_from:  # stopped half way: back where it was, not dropped on what lies under it
                    at = self._dragged_from
                    self._mouse(Quartz.kCGEventLeftMouseDragged, at)
                self._mouse(up, at, what, value[1])

    def _walk(self, halt, start, end, kind, steps):
        """The pointer from start to end in small steps (with the button down: a drag)."""
        for i in range(1, steps + 1):
            at = (start[0] + (end[0] - start[0]) * i / steps, start[1] + (end[1] - start[1]) * i / steps)
            with self._lock:
                self._go(halt)
                if kind == Quartz.kCGEventLeftMouseDragged:
                    self._held["button", Quartz.kCGMouseButtonLeft] = (at, 1)
                self._mouse(kind, at)
            _sleep(STEP_S)

    def _move_to(self, halt, at):
        self._walk(halt, _pointer(), at, Quartz.kCGEventMouseMoved, MOVE_STEPS)

    def _spot(self, screen, target, place):
        """A control's middle, or a place in the picture (0-1000) inside the window -> screen points."""
        if target is not None:
            control = screen.control(target)
            if control is None:
                raise Trouble(f"There is no number {target} on the screen.")
            x, y, w, h = control.frame
            return x + w / 2, y + h / 2
        if place is None:
            raise Trouble("I don't know where to do that.")
        x, y, w, h = screen.frame
        if w <= 0 or h <= 0:
            raise Trouble("There's no window to point into.")
        return tuple(start + min(max(p, 0) / 1000 * size, size - 1) for start, size, p in ((x, w, place[0]), (y, h, place[1])))

    # ---------- the commands ----------

    def _press_button(self, halt, at, button=Quartz.kCGMouseButtonLeft, times=1):
        self._move_to(halt, at)
        for click in range(1, times + 1):
            self._button_down(halt, at, button, click)
            _sleep(CLICK_S)
            self._button_up(button)
            _sleep(CLICK_S)

    def _click(self, command, screen, halt):
        self._press_button(halt, self._spot(screen, command.target, command.place))

    def _double(self, command, screen, halt):
        self._press_button(halt, self._spot(screen, command.target, command.place), times=2)

    def _right(self, command, screen, halt):
        self._press_button(halt, self._spot(screen, command.target, command.place), Quartz.kCGMouseButtonRight)

    def _move(self, command, screen, halt):
        self._move_to(halt, self._spot(screen, command.target, command.place))

    def _drag(self, command, screen, halt):
        start = self._spot(screen, command.target, command.place)
        end = self._spot(screen, command.to, command.to_place)
        self._move_to(halt, start)
        self._dragged_from = start
        try:
            self._button_down(halt, start, Quartz.kCGMouseButtonLeft)
            _sleep(CLICK_S)
            steps = min(max(int(max(abs(end[0] - start[0]), abs(end[1] - start[1])) / 20), 10), 40)
            self._walk(halt, start, end, Quartz.kCGEventLeftMouseDragged, steps)
            _sleep(CLICK_S)
            self._button_up(Quartz.kCGMouseButtonLeft)
        except BaseException:
            with self._lock:
                self._let_go()
            raise
        finally:
            self._dragged_from = None

    def _scroll(self, command, screen, halt):
        if command.text not in SCROLL:
            raise Trouble("I can scroll up, down, left or right.")
        at = None
        if command.target is not None or command.place is not None:
            at = self._spot(screen, command.target, command.place)
            self._move_to(halt, at)
        down, across = SCROLL[command.text]
        for _ in range(min(max(command.amount, 1), 50)):
            event = Quartz.CGEventCreateScrollWheelEvent(self._source, Quartz.kCGScrollEventUnitLine, 2, down, across)
            if at:
                Quartz.CGEventSetLocation(event, at)
            with self._lock:
                self._go(halt)
                self._send(event)
            _sleep(STEP_S)

    def _press(self, command, screen, halt):
        held, pressed = _keys(command.keys, halt)
        for code, flag in held:
            self._key_down(halt, code, flag)
            _sleep(0.01)
        for code, extra in pressed:
            self._key_down(halt, code, 0, extra)
            _sleep(0.01)
            self._key_up(code, extra)
        _sleep(0.01)  # do()'s end lifts the modifiers, last pressed first

    def _type(self, command, screen, halt):
        """Through the platform's own typing (input methods, Chinese), a few characters at a time."""
        text = command.text.replace("\r\n", "\n")
        pieces = [text[i:i + PIECE] for i in range(0, len(text), PIECE)]
        # the owner's clipboard is read only when some of it goes through there
        saved, ours = None if all(mac.types_as_keys(p) for p in pieces) else mac.clipboard_save(), None
        try:
            for piece in pieces:
                self._go(halt)
                count = mac.type_text(piece)
                ours = ours if count is None else count
                _sleep(0.01)
        finally:
            if ours is not None:  # it went through the clipboard: put the owner's back
                _sleep(mac.restore_delay())
                mac.clipboard_restore(saved, ours)

    def _read_apps(self):
        """The installed apps, read in the background (the list in hand is used meanwhile)."""
        self._apps_at = time.monotonic()

        def read():
            try:
                self._apps = _installed()
            finally:
                self._apps_read.set()

        threading.Thread(target=read, daemon=True, name="mac-driver-apps").start()

    def _find(self, said, halt):
        if time.monotonic() - self._apps_at > APPS_KEPT_S:
            self._read_apps()
        _wait(self._apps_read, 10, halt)  # only the very first list is waited for
        return find_app(said, self._apps)

    def app(self, name):
        """(the name Finder shows, the bundle id) of the app `open` would launch; Trouble when none or several."""
        releases = self._releases
        try:
            path = self._find(name, lambda: releases != self._releases)
        except _Stopped:
            raise Trouble("Stopped.") from None
        shown = str(NSFileManager.defaultManager().displayNameAtPath_(path))
        return shown.removesuffix(".app"), _bundle_id(path)

    def _open(self, command, screen, halt):
        path = self._find(command.text, halt)
        if self._allowed is not None and not self._allowed(_bundle_id(path)):
            raise Trouble("That app is one I don't touch.")
        self._go(halt)
        _launch(path, halt)
