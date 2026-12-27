#!/usr/bin/env python3
"""mac-driver's hands against a recorder, so nothing is posted or opened: the order of the events, the tag on each, no
button or key left down after a stop at any point or a release() from another thread, text typed whole (Chinese, emoji),
keys by name, and apps by the names the owner says.

  python3 backend/tests/test_mac_driver_hands.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import plistlib, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Quartz


def refuse(*a):
    raise AssertionError("a check tried to post a real event")


Quartz.CGEventPost = refuse  # before anything else
from waudio.mac_driver import Command, Control, Screen, Trouble, hands as door
from waudio.platforms import macos_hands as module
from waudio.platforms.macos_hands import find_app
import waudio.platforms.macos as mac

LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP = 1, 2, 3, 4
MOVED, DRAGGED, KEY_DOWN, KEY_UP, FLAGS, WHEEL = 5, 6, 10, 11, 12, 22
CMD, SHIFT = Quartz.kCGEventFlagMaskCommand, Quartz.kCGEventFlagMaskShift
MODIFIER_BITS = CMD | SHIFT | Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskControl

events, typed, opened, clipboard = [], [], [], []


def record(e):
    kind = Quartz.CGEventGetType(e)
    at = Quartz.CGEventGetLocation(e)
    number = lambda field: Quartz.CGEventGetIntegerValueField(e, field)
    events.append({"kind": kind, "at": (round(at.x), round(at.y)), "flags": Quartz.CGEventGetFlags(e),
                   "code": number(Quartz.kCGKeyboardEventKeycode), "clicks": number(Quartz.kCGMouseEventClickState),
                   "tag": number(Quartz.kCGEventSourceUserData),
                   "lines": (number(Quartz.kCGScrollWheelEventDeltaAxis1), number(Quartz.kCGScrollWheelEventDeltaAxis2))})


real_launch, real_installed = module._launch, module._installed
module._post, module._sleep, module._pointer = record, lambda s: None, lambda: (0.0, 0.0)
module._launch = lambda path, halt: opened.append(path)
module._installed = lambda: []
Hands = door.Hands
assert Hands is module.Hands
mac.permissions = lambda: {"accessibility": True}
mac.run_on_main = lambda fn: fn()
mac._lookup_paste_key = lambda char, qwerty: 99 if char == "z" else qwerty  # a layout with z elsewhere
mac.type_text = lambda text: typed.append(text)
mac.clipboard_save = lambda: "the owner's clipboard"
mac.clipboard_restore = lambda saved, count: clipboard.append((saved, count))
mac.restore_delay = lambda: 0

screen = Screen(1, frame=(100, 50, 800, 600), controls=(Control(1, "button", "A", frame=(200, 100, 40, 20)),
                                                        Control(2, "row", "B", frame=(400, 300, 100, 40))))
hands = Hands()
never = lambda: False
finished = []  # what do() answered: False when it was stopped before its end


def run(command, stopped=never, on=screen):
    events.clear()
    finished.append(hands.do(command, on, stopped))
    assert all(e["tag"] == mac.OWN_EVENT for e in events), "an event without our tag"
    assert not hands._held, hands._held
    return events


def kinds(es):
    return [e["kind"] for e in es]


def nothing_down(es):
    """Every button and key that went down came up again, and the last event leaves no modifier on."""
    down = {}
    for e in es:  # may be empty: the stop came before the first event
        k = e["kind"]
        if k in (LEFT_DOWN, RIGHT_DOWN):
            down["button", k] = True
        elif k in (LEFT_UP, RIGHT_UP):
            assert down.pop(("button", k - 1), None), "a button came up that wasn't down"
        elif k == KEY_DOWN:
            down["key", e["code"]] = True
        elif k == KEY_UP:
            assert down.pop(("key", e["code"]), None), "a key came up that wasn't down"
        elif k == FLAGS:
            if down.pop(("mod", e["code"]), None) is None:
                down["mod", e["code"]] = True
    assert not down, down
    assert not es or es[-1]["flags"] & MODIFIER_BITS == 0, "a modifier stayed on"


# click: the pointer moves there in a few steps, then down and up in the middle of the control
es = run(Command("click", target=1))
assert kinds(es) == [MOVED] * 6 + [LEFT_DOWN, LEFT_UP], kinds(es)
assert [e["at"] for e in es[-3:]] == [(220, 110)] * 3 and es[0]["at"] != (220, 110) and es[-1]["clicks"] == 1, es[-3:]
es = run(Command("double", target=1))
assert kinds(es)[6:] == [LEFT_DOWN, LEFT_UP] * 2 and [e["clicks"] for e in es[6:]] == [1, 1, 2, 2], es[6:]
assert kinds(run(Command("right", target=1)))[6:] == [RIGHT_DOWN, RIGHT_UP]
assert kinds(run(Command("move", target=2))) == [MOVED] * 6 and events[-1]["at"] == (450, 320)

# a place in the picture, 0-1000 across and down the window; kept inside it
assert run(Command("click", place=(500, 250)))[-1]["at"] == (500, 200)
assert run(Command("click", place=(5000, -3)))[-1]["at"] == (899, 50)

es = run(Command("drag", target=1, to=2))
k = kinds(es)
assert k[:7] == [MOVED] * 6 + [LEFT_DOWN] and k[-1] == LEFT_UP and set(k[7:-1]) == {DRAGGED} and len(k) - 8 >= 10, k
assert es[-1]["at"] == es[-2]["at"] == (450, 320)

es = run(Command("scroll", text="down", amount=3))
assert kinds(es) == [WHEEL] * 3 and [e["lines"] for e in es] == [(-3, 0)] * 3, es
assert run(Command("scroll", text="up"))[0]["lines"] == (3, 0) and run(Command("scroll", text="left"))[0]["lines"] == (0, 3)
es = run(Command("scroll", text="right", target=2))
assert kinds(es) == [MOVED] * 6 + [WHEEL] and es[-1]["lines"] == (0, -3) and es[-1]["at"] == (450, 320), es

# keys: modifiers really held, let go in reverse; the letter's place comes from the keyboard in use
es = run(Command("press", keys=("cmd", "shift", "n")))
assert [(e["kind"], e["code"]) for e in es] == [(FLAGS, 55), (FLAGS, 56), (KEY_DOWN, 45), (KEY_UP, 45), (FLAGS, 56), (FLAGS, 55)], es
assert [e["flags"] & MODIFIER_BITS for e in es] == [CMD, CMD | SHIFT, CMD | SHIFT, CMD | SHIFT, CMD, 0], es
assert run(Command("press", keys=("command", "z")))[1]["code"] == 99
for said, code in (("Return", 36), ("enter", 36), ("esc", 53), ("tab", 48), ("space", 49), ("delete", 51),
                   ("forward delete", 117), ("forward_delete", 117), ("Page Down", 121), ("home", 115), ("end", 119),
                   ("up", 126), ("left", 123), ("F1", 122), ("f12", 111), ("-", 27), ("/", 44), ("7", 26)):
    es = run(Command("press", keys=(said,)))
    assert [(e["kind"], e["code"]) for e in es] == [(KEY_DOWN, code), (KEY_UP, code)], (said, es)
for said in ("option", "alt", "ctrl", "fn"):
    nothing_down(run(Command("press", keys=(said, "a"))))
assert run(Command("press", keys=("up",)))[0]["flags"] & Quartz.kCGEventFlagMaskSecondaryFn

# what can't be done says so, before anything is touched
for bad in (Command("press", keys=("cmd", "banana")), Command("press"), Command("click", target=9), Command("click"),
            Command("scroll", text="sideways"), Command("drag", target=1)):
    events.clear()
    try:
        hands.do(bad, screen, never)
        raise AssertionError(f"{bad} was accepted")
    except Trouble:
        pass
    assert not [e for e in events if e["kind"] != MOVED] and not hands._held, (bad, events)
for name in ("point", "say", "wait", "done"):
    assert run(Command(name, target=1)) == []
mac.permissions = lambda: {"accessibility": False}
try:
    hands.do(Command("click", target=1), screen, never)
    raise AssertionError("clicked without permission")
except Trouble as e:
    assert "permission" in str(e)
mac.permissions = lambda: {"accessibility": True}

# a stop at every possible point: a clean start of the whole thing, nothing left down, nothing sent after it
COMMANDS = [Command("click", target=1), Command("double", target=1), Command("right", target=1), Command("move", target=2),
            Command("drag", target=1, to=2), Command("scroll", text="down", target=2, amount=4),
            Command("press", keys=("cmd", "shift", "tab", "n"))]
assert COMMANDS, "nothing to stop"
for command in COMMANDS:
    looks = []
    whole = list(run(command, stopped=lambda: looks.append(1) and False))
    assert len(looks) > 2, command
    for k in range(len(looks)):
        seen = []
        es = run(command, stopped=lambda: seen.append(1) or len(seen) > k)
        assert finished[-1] is (len(seen) <= k), (command, k, "says whether it got to its end")
        nothing_down(es)
        assert len(es) < len(whole) or kinds(es) == kinds(whole), (command, k)
        back = [e for e in es[-2:] if command.name == "drag" and es[-1]["at"] == whole[6]["at"] and e["kind"] == DRAGGED]
        dropped = command.name == "drag" and len(es) < len(whole) and any(e["kind"] == LEFT_DOWN for e in es)
        assert not dropped or (back and es[-1]["kind"] == LEFT_UP), ("a stopped drag goes back where it was", k, es[-2:])
        # after the stop only releases: no new press, move or scroll
        assert -len(back) + sum(e["kind"] in (MOVED, DRAGGED, WHEEL, LEFT_DOWN, RIGHT_DOWN, KEY_DOWN) for e in es) <= max(k - 1, 0), (command, k)

# release() from another thread, in the middle of a drag and with keys down: everything lifts, nothing more goes down
whole_start = run(Command("drag", target=1, to=2))[6]["at"]
for command, after in ((Command("drag", target=1, to=2), lambda: any(e["kind"] == DRAGGED for e in events)),
                       (Command("press", keys=("cmd", "shift", "n")), lambda: len(events) >= 2)):
    released = []

    def let_go_once(seconds):
        if after() and not released:
            released.append(len(events))
            other = threading.Thread(target=hands.release)
            other.start()
            other.join(2)
            assert not other.is_alive() and not hands._held, "release() didn't let go"

    module._sleep = let_go_once
    es = run(command)
    module._sleep = lambda s: None
    assert released, command
    nothing_down(es)
    after_it = [e for e in es[released[0]:] if e["kind"] in (MOVED, DRAGGED, KEY_DOWN, LEFT_DOWN)]
    if command.name == "drag":
        assert after_it and after_it.pop(0)["at"] == whole_start, es  # only back to where it was
    assert not after_it, es
hands.release()  # with nothing held: nothing sent

# (as key events: the owner's clipboard isn't even read)
saves = []
mac.clipboard_save, mac.types_as_keys = lambda: saves.append(1) or "the owner's clipboard", lambda text: True
run(Command("type", text="hello"))
assert typed == ["hello"] and not saves, (typed, saves)
typed.clear()
# (a line further on goes through the clipboard: it was read before, and comes back)
mac.types_as_keys, plain = lambda text: "\n" not in text, mac.type_text
mac.type_text = lambda piece: typed.append(piece) or (None if "\n" not in piece else 7)
run(Command("type", text="call Ming tomorrow about the files\nthen the office"))
assert saves == [1] and clipboard == [("the owner's clipboard", 7)], (saves, clipboard)
typed.clear(); clipboard.clear()
mac.type_text, mac.types_as_keys = plain, lambda text: False
# typing: through the platform's own typing, whole and in order, a few characters between two looks
events.clear()
text = "明天给小明打电话，记得带上文件。🙂 Call Ming tomorrow about the files.\r\nthen 廣東話"
assert run(Command("type", text=text)) == []
assert "".join(typed) == text.replace("\r\n", "\n") and len(typed) > 1 and max(map(len, typed)) <= module.PIECE, typed
assert clipboard == [], "typed, so the clipboard is left alone"
typed.clear()
looks = []
run(Command("type", text=text), stopped=lambda: looks.append(1) or len(looks) > 2)
assert len(typed) == 1 and text.startswith(typed[0]), typed
# pasted (an input method): the owner's clipboard comes back, also after a stop
typed.clear()
mac.type_text = lambda piece: typed.append(piece) or len(typed)
run(Command("type", text=text))
assert clipboard == [("the owner's clipboard", len(typed))], clipboard
clipboard.clear()
typed.clear()
looks = []
run(Command("type", text=text), stopped=lambda: looks.append(1) or len(looks) > 2)
assert clipboard == [("the owner's clipboard", 1)], clipboard

# apps by the names the owner says
APPS = [("/A/Notes.app", ["Notes", "备忘录", "備忘錄"]), ("/A/Google Chrome.app", ["Google Chrome"]),
        ("/A/Visual Studio Code.app", ["Code", "Visual Studio Code"]), ("/A/Xcode.app", ["Xcode"]),
        ("/A/WeChat.app", ["WeChat", "微信"]), ("/A/Mail.app", ["Mail", "邮件"]), ("/A/Airmail.app", ["Airmail"]),
        ("/B/Notes.app", ["Notes"])]
for said, path in (("notes", "/A/Notes.app"), ("备忘录", "/A/Notes.app"), ("備忘錄", "/A/Notes.app"), ("备忘", "/A/Notes.app"),
                   ("微信", "/A/WeChat.app"), ("chrome", "/A/Google Chrome.app"), ("google chrome.app", "/A/Google Chrome.app"),
                   ("mail", "/A/Mail.app"), ("Code", "/A/Visual Studio Code.app"), ("vs", None), ("ode", None),
                   ("Photoshop", None), ("", None)):
    try:
        got = find_app(said, APPS)
    except Trouble as e:
        assert path is None, (said, e)
        continue
    assert got == path, (said, got)
try:
    find_app("ode", APPS)
except Trouble as e:
    assert "Visual" in str(e) or "Code" in str(e), e
    assert "Xcode" in str(e), e

# the names are read from the app's own files, in every language it brings
folder = Path(tempfile.mkdtemp())
contents = folder / "Maker" / "Paper.app" / "Contents"
(contents / "Resources" / "zh-Hans.lproj").mkdir(parents=True)
(contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "PaperKit"}))
(contents / "Resources" / "zh-Hans.lproj" / "InfoPlist.strings").write_text('"CFBundleDisplayName" = "纸张";\n', "utf-16")
(contents / "Resources" / "InfoPlist.loctable").write_bytes(plistlib.dumps({"zh_TW": {"CFBundleName": "紙張"}}, fmt=plistlib.FMT_BINARY))
installed = real_installed((str(folder),))
assert [p for p, _ in installed] == [str(contents.parent)], installed
assert {"Paper", "PaperKit", "纸张", "紙張"} <= set(installed[0][1]), installed
module._installed = lambda: APPS
hands = Hands()
run(Command("open", text="备忘录"))
assert opened == ["/A/Notes.app"], opened
run(Command("open", text="notes"), stopped=lambda: True)
looks = []
run(Command("open", text="notes"), stopped=lambda: looks.append(1) or len(looks) > 1)
assert opened == ["/A/Notes.app"], "opened after a stop"

# the app open would launch, by name and bundle id; and the caller's say on it, asked right before launching
module._installed = lambda: installed + APPS
(contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "PaperKit", "CFBundleIdentifier": "org.example.paper"}))
assert Hands().app("纸张") == ("Paper", "org.example.paper"), Hands().app("纸张")
for said in ("Photoshop", "ode"):
    try:
        Hands().app(said)
        raise AssertionError(f"{said!r} was found")
    except Trouble:
        pass
asked = []
opened.clear()
hands = Hands(allowed=lambda bundle: asked.append(bundle) or False)
try:
    run(Command("open", text="paper"))
    raise AssertionError("an app that isn't allowed was opened")
except Trouble as e:
    assert str(e) == "That app is one I don't touch.", e
assert asked == ["org.example.paper"] and not opened, (asked, opened)
hands = Hands(allowed=lambda bundle: True)
run(Command("open", text="paper"))
assert opened == [str(contents.parent)], opened


# nothing waits once a stop is said or release() is called: the app list still being read, a key's place never
# answered, a launch that never ends, and the app not having said what it may do
def quick(command, by_release=False):
    """Run a command that would wait for seconds; stop it after a moment."""
    stop = threading.Event()
    end = (lambda: (hands.release(), None)) if by_release else stop.set
    timer = threading.Timer(0.1, end)
    start = time.monotonic()
    timer.start()
    run(command, stopped=stop.is_set)
    took = time.monotonic() - start
    timer.join()
    assert took < 1.0, (command, took)  # each of these waits would take 1.5 s or more; room for a busy Mac


slow = threading.Event()
module._installed = lambda: slow.wait(5) and [] or []
hands = Hands()  # returns at once: the list is read behind it
opened.clear()
quick(Command("open", text="notes"))
quick(Command("open", text="notes"), by_release=True)
assert not opened
slow.set()

mac.run_on_main = lambda fn: None  # the main thread never answers
quick(Command("press", keys=("cmd", "n", "a", "b")))
quick(Command("press", keys=("cmd", "n", "a", "b")), by_release=True)
mac.run_on_main = lambda fn: fn()


class Silent:  # a workspace whose launch never calls back
    def openApplicationAtURL_configuration_completionHandler_(self, url, setup, done):
        opened.append(url)


real_workspace = module.NSWorkspace
module.NSWorkspace = type("Workspace", (), {"sharedWorkspace": staticmethod(Silent)})
module._launch, module._installed = real_launch, lambda: APPS
hands = Hands()
quick(Command("open", text="notes"))
assert len(opened) == 1
module.NSWorkspace = real_workspace

permissions = mac.permissions
mac.HOSTED = True
mac.permissions = lambda: time.sleep(3) or {"accessibility": True}  # as the real one does before the app's first report
mac._host_ready.clear()
start = time.monotonic()
run(Command("click", target=1))
assert time.monotonic() - start < 0.5, "waited for the app's report"
mac.HOSTED, mac.permissions = False, permissions

# imported where there is no Mac: no failure, and using it says so
linux = ("import sys; sys.platform = 'linux'\n"
         "from waudio.mac_driver import hands, Trouble\n"
         "h = hands.Hands(); h.release()\n"
         "try:\n    h.do(None, None, None)\nexcept Trouble:\n    print('said')\n")
got = subprocess.run([sys.executable, "-c", linux], capture_output=True, text=True, timeout=30,
                     cwd=Path(__file__).resolve().parents[1])
assert got.returncode == 0 and got.stdout == "said\n", got.stderr

print("OK: mac-driver's hands")
