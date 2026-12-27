#!/usr/bin/env python3
"""mac-driver's eyes: the lines to the app and its answers (late, twice, garbled, never: against a stand-in app), and
MacDriver.swift's own rules (which roles count, naming, reading order, frames, the owner's hand), compiled on their own
and type-checked with Host.swift as the build compiles them. Nothing reads the screen or asks macOS for anything.

  python3 backend/tests/test_mac_driver_eyes.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: swiftc
import base64, json, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio import platforms as osd
from waudio.mac_driver import Around, eyes as eyes_module
from waudio.mac_driver.eyes import Eyes
import waudio.platforms.macos as mac

CONTROL = {"n": 1, "role": "button", "name": "Send\n  now", "value": "", "frame": [10, 20, 30, 40], "enabled": True,
           "secure": False, "focused": False, "also": "Send the\n message"}
SCREEN = {"app": "Notes", "bundle": "com.apple.Notes", "window": "All", "site": "", "frame": [0, 0, 800, 600],
          "controls": [CONTROL, {**CONTROL, "n": 2, "role": "field", "value": "hunter2", "secure": True}],
          "more": True, "locked": False, "secure_input": False, "mouse": [12.5, 25]}


def heard(body):
    mac._host_line("WAUDIO_SEEN " + (body if isinstance(body, str) else json.dumps(body)) + "\n")  # as the app's lines arrive


sent, answer = [], None  # answer(request): what the stand-in app does with a line


def app(line):
    assert line.startswith("WAUDIO_DRIVER ") and "\n" not in line, line
    sent.append(json.loads(line.split(" ", 1)[1]))
    if answer:
        answer(sent[-1])


osd.say = app
osd.HOSTED = False
eyes = Eyes()
lost = eyes.look()
assert "app" in lost.trouble and not sent and eyes.picture_allowed() is None, lost

osd.HOSTED = True
answer = lambda q: heard({"id": q["id"], "screen": SCREEN})
screen = eyes.look()
assert screen.trouble == "" and screen.app == "Notes" and screen.more and screen.picture is None, screen
assert screen.frame == (0, 0, 800, 600) and screen.id == sent[-1]["id"], screen
assert [c.n for c in screen.controls] == [1, 2] and screen.control(1).name == "Send now", screen.controls
assert screen.control(2).secure and screen.control(2).value == "", "a password field's value got through"
assert screen.mouse == (12.5, 25) and screen.under_mouse().n == 1, screen.mouse
assert sent[-1] == {"id": sent[-1]["id"], "do": "look", "picture": False, "most": 120, "ms": 250, "wait": 500, "leave": []}, sent[-1]
assert eyes.look().id > screen.id
assert screen.control(1).also == "Send the message"
keep, SCREEN["controls"] = SCREEN["controls"], [{**CONTROL, "name": "News " * 30 + "Delete account"}]
assert eyes.look().control(1).name.endswith("Delete account"), "the rules judge the whole name"
SCREEN["controls"] = keep

answer = lambda q: heard({"id": q["id"], "screen": {**SCREEN, "picture": base64.b64encode(b"jpeg").decode()}})
assert eyes.look(picture=True).picture == b"jpeg" and sent[-1]["picture"] is True

# from another thread, a moment later: still the answer
answer = lambda q: threading.Timer(0.05, heard, ({"id": q["id"], "screen": SCREEN},)).start()
assert eyes.look().app == "Notes"

# twice: the second finds nobody; an answer to an old request is not taken for this one
def twice(q):
    heard({"id": q["id"] - 1, "screen": {**SCREEN, "app": "Old"}})
    heard({"id": q["id"], "screen": SCREEN})
    heard({"id": q["id"], "screen": {**SCREEN, "app": "Again"}})


answer = twice
assert eyes.look().app == "Notes" and not eyes._waiting

# never, and late: trouble at the deadline (longer with a picture), and the late one is dropped
late = []
answer = lambda q: late.append(q["id"])
for picture, least, most in ((False, eyes_module.LOOK_S, 0.9), (True, eyes_module.PICTURE_S, 1.5)):
    start = time.monotonic()
    got = eyes.look(picture=picture)
    took = time.monotonic() - start
    assert got.trouble == eyes_module.LATE and least <= took < most, (got.trouble, took)
    assert sent[-1]["wait"] == int(least * 1000), sent[-1]
    heard({"id": late[-1], "screen": {**SCREEN, "app": "Late"}})
assert not eyes._waiting
# a late answer is nobody's: not the next request's, whether it came before it or while it waits
answer = None
assert eyes.look().trouble == eyes_module.LATE, "a kept late answer was handed to the next look"
answer = lambda q: heard({"id": late[-1], "screen": {**SCREEN, "app": "Late"}, "control": {"frame": [9, 9, 9, 9]}})
assert eyes.look().trouble == eyes_module.LATE, "a late answer was handed to another look"
assert eyes.check(screen, screen.control(1)) is None, "a late answer was handed to a check"

# garbled: never an error on the reading thread, and a wrong shape is trouble, not a guess
for junk in ("", "not json", "[1]", "null", '{"id": [1]}', '{"screen": {}}', '"owner"'):
    heard(junk)
wrong = [{"screen": "x"}, {"screen": {**SCREEN, "frame": [1, 2]}}, {"screen": {**SCREEN, "controls": [{"n": 1}]}},
         {"screen": {**SCREEN, "controls": [{**CONTROL, "role": "wizard"}]}}, {"screen": {**SCREEN, "more": "no"}}, {"screen": {**SCREEN, "mouse": [1]}}, {"screen": {**SCREEN, "mouse": None}},
         {"screen": {**SCREEN, "frame": [0, 0, float("nan"), 1]}}, {"screen": {**SCREEN, "picture": "@@@"}}, {}]
assert wrong, "no wrong shapes"
for body in wrong:
    answer = lambda q, body=body: heard({"id": q["id"], **body})
    got = eyes.look()
    assert got.trouble == eyes_module.GARBLED and got.controls == (), (body, got)
for code in ("no_access", "app_refused"):
    answer = lambda q, code=code: heard({"id": q["id"], "trouble": code})
    assert eyes.look().trouble == eyes_module.TROUBLES[code]

# check: the control at its new place, or None
answer = lambda q: heard({"id": q["id"], "control": {"frame": [11, 22, 30, 40]}})
now = eyes.check(screen, screen.control(2))
assert now.frame == (11, 22, 30, 40) and now.n == 2 and now.name == screen.control(2).name, now
assert sent[-1]["do"] == "check" and sent[-1]["look"] == screen.id and sent[-1]["n"] == 2, sent[-1]
for gone in (lambda q: heard({"id": q["id"], "control": None}), lambda q: heard({"id": q["id"], "control": {"frame": 3}}), None):
    answer = gone
    assert eyes.check(screen, screen.control(1)) is None

# what lies around a spot of a look's picture; anything of the wrong shape, or no answer in time, is None
near = {"size": [1280, 800], "text": [{"said": " Save\n As", "box": [10, 20, 30, 14]}], "shapes": [[1, 2, 3, 4]]}
answer = lambda q: heard({"id": q["id"], "near": near})
assert eyes.near(screen, (413, 562.5)) == Around((1280, 800), (("Save As", (10, 20, 30, 14)),), ((1, 2, 3, 4),))
assert sent[-1] == {"id": sent[-1]["id"], "do": "near", "look": screen.id, "x": 413.0, "y": 562.5, "wait": 300}, sent[-1]
for body in (None, 3, {}, {**near, "size": [0, 800]}, {**near, "size": [1]}, {**near, "text": [{"said": 1, "box": [1, 2, 3, 4]}]},
             {**near, "text": [{"said": "a"}]}, {**near, "shapes": [[1, 2, 3]]}, {**near, "shapes": None}):
    answer = lambda q, body=body: heard({"id": q["id"], "near": body})
    assert eyes.near(screen, (1, 1)) is None, body
answer = None
start = time.monotonic()
assert eyes.near(screen, (1, 1)) is None and time.monotonic() - start < 0.6, "it waits too long"

# the ring, the owner's hand, the picture permission
answer = None
eyes.show((1, 2, 3, 4), "Send", "ask")
assert sent[-1] == {"id": sent[-1]["id"], "do": "show", "frame": [1, 2, 3, 4], "label": "Send", "tone": "ask", "seconds": 6}, sent[-1]
eyes.show(None, "", "")
assert sent[-1] == {"id": sent[-1]["id"], "do": "show"}, sent[-1]
did = []
eyes.watch(did.append)
assert sent[-1]["do"] == "watch" and sent[-1]["on"] is True
for what in ("moved", "clicked", "scrolled", "sneezed"):
    heard({"owner": what})
assert did == ["moved", "clicked", "scrolled"], did
eyes.watch(None)
heard({"owner": "moved"})
assert sent[-1]["on"] is False and len(did) == 3
answer = lambda q: heard({"id": q["id"], "picture_allowed": False})
assert eyes.picture_allowed() is False and sent[-1]["do"] == "state"
answer = None
assert eyes.picture_allowed() is None
eyes.ask_picture()
assert sent[-1]["do"] == "ask_picture"
assert [s["id"] for s in sent] == sorted({s["id"] for s in sent}), "ids not counting up"

# ---------- the app's side, compiled ----------
build = Path(tempfile.mkdtemp())
driver = ROOT / "packaging" / "macos" / "MacDriver.swift"
shutil.copy(ROOT / "packaging" / "macos" / "Host.swift", build / "main.swift")  # as build_app.sh does
got = subprocess.run(["swiftc", "-typecheck", str(build / "main.swift"), str(driver)], capture_output=True, text=True)
assert got.returncode == 0 and "warning" not in got.stderr, got.stderr

CHECKS = r"""
import AppKit
typealias M = MacDriver
var failed: [String] = []
func check(_ ok: Bool, _ what: String) { if !ok { failed.append(what) } }
func box(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> CGRect { CGRect(x: x, y: y, width: w, height: h) }

check(M.request("{\"id\": 3, \"do\": \"look\"}")?.what == "look", "a request is read")
let old = M.request("{\"id\": 3, \"do\": \"look\", \"wait\": 500}")!
check(!old.tooOld(now: old.at + 0.49) && old.tooOld(now: old.at + 0.51), "dropped once the backend has given up")
check(!M.request("{\"id\": 3, \"do\": \"show\"}")!.tooOld(now: .greatestFiniteMagnitude), "no wait, never dropped")
let time = M.Budget(seconds: 60), none = M.Budget(seconds: 0)
check(time.left() && !time.ran, "time left, nothing left out")
check(!none.left() && none.ran, "out of time, and it says so")
check(M.settled(.success) && M.settled(.attributeUnsupported) && !M.settled(.cannotComplete) && !M.settled(.apiDisabled),
      "a switch that didn't take is asked again")
check(M.stillBuilding(first: true, web: true, found: 3), "a browser just asked, showing nothing: look again")
check(!M.stillBuilding(first: false, web: true, found: 3) && !M.stillBuilding(first: true, web: false, found: 3)
      && !M.stillBuilding(first: true, web: true, found: 40), "else what is there is what there is")
check(M.request("{\"do\": \"look\"}") == nil && M.request("nonsense") == nil && M.request("[1]") == nil, "junk is no request")
check(M.line(["id": 1, "control": NSNull()]) == "{\"control\":null,\"id\":1}", "an answer is one line")

let roles: [(String, String?, String?)] = [
    ("AXButton", nil, "button"), ("AXTextField", nil, "field"), ("AXTextArea", nil, "text"), ("AXLink", nil, "link"),
    ("AXCheckBox", "AXSwitch", "checkbox"), ("AXRadioButton", nil, "radio"), ("AXRadioButton", "AXTabButton", "tab"),
    ("AXMenuItem", nil, "menu item"), ("AXPopUpButton", nil, "menu"), ("AXSlider", nil, "slider"), ("AXRow", nil, "row"),
    ("AXImage", nil, "image"), ("AXColorWell", nil, "other"), ("AXGroup", nil, nil), ("AXStaticText", nil, nil),
    ("AXWindow", nil, nil), ("AXScrollBar", nil, nil), ("AXTextField", "AXSecureTextField", "field")]
for (role, sub, want) in roles {
    check(M.word(role, sub, selectable: true, pressable: true) == want, "\(role) \(sub ?? "") -> \(want ?? "nothing")")
    print("role", M.word(role, sub, selectable: true, pressable: true) ?? "button")
}
check(M.word("AXRow", nil, selectable: false, pressable: true) == nil, "a row that can't be selected")
check(M.word("AXImage", nil, selectable: true, pressable: false) == nil, "a picture that does nothing")
check(M.isSecure("AXSecureTextField", nil) && !M.isSecure("AXTextField", nil), "password fields are known")

check(M.oneLine("  a\n\tb   c ") == "a b c", "one line")
check(M.oneLine(String(repeating: "字", count: 500)).count == 400, "400 characters: judged whole")
MacDriver().end()  // the backend gone with nothing open: returns at once
check(M.also("Delete all mail", "OK") == "Delete all mail" && M.also(" OK ", "OK") == "" && M.also(nil, "OK") == "",
      "what a control says besides its name")
check(M.leftAlone("com.apple.Terminal", ["bank", "terminal"]) && M.leftAlone("com.tencent.xinWeChat", ["wechat"])
      && !M.leftAlone("com.google.Chrome", ["bank", "terminal", ""]) && !M.leftAlone("com.google.Chrome", []), "left alone")
check(M.name("", " Back ", "v") == "Back" && M.name("Title", "d", "v") == "Title" && M.name("", "", "v") == "v", "name order")
check(M.shown("checkbox", NSNumber(value: 1)) == "on" && M.shown("tab", NSNumber(value: 0)) == "off", "on and off")
check(M.shown("slider", NSNumber(value: 0.5)) == "0.5" && M.shown("field", "a\nb") == "a b" && M.shown("button", nil) == "", "values")

check(M.visible(box(10, 10, 20, 20), in: box(0, 0, 100, 100)), "inside")
check(!M.visible(box(10, 110, 20, 20), in: box(0, 0, 100, 100)) && !M.visible(box(10, 10, 0, 20), in: box(0, 0, 100, 100)),
      "scrolled away or empty")
check(M.visible(box(10, 900, 20, 20), in: .infinite), "a menu hangs outside its window")

let frames = [box(200, 100, 40, 20), box(10, 104, 40, 20), box(10, 10, 40, 20), box(10, 300, 40, 20)]
check(M.readingOrder(frames, onTop: [false, false, false, false]) == [2, 1, 0, 3], "top to bottom, left to right")
check(M.readingOrder(frames, onTop: [false, false, false, true]) == [3, 2, 1, 0], "what is on top comes first")

let field = box(100, 100, 200, 24)
let texts: [(frame: CGRect, text: String)] = [(box(40, 104, 50, 16), "Name"), (box(100, 70, 60, 16), "Above"),
                                              (box(330, 104, 60, 16), "After"), (box(40, 400, 50, 16), "Far")]
check(M.neighbour(field, "field", texts) == "Name", "the text beside names a field")
check(M.neighbour(field, "field", [texts[1], texts[3]]) == "Above", "else the one above")
check(M.neighbour(field, "field", [texts[2], texts[3]]) == "", "not one after it, or far away")
check(M.neighbour(box(100, 100, 16, 16), "checkbox", [(box(122, 100, 60, 16), "Wrap")]) == "Wrap", "a checkbox's text follows it")
check(M.neighbour(field, "link", texts) == "" && M.neighbour(field, "button", texts) == "", "buttons and links keep their own")

check(M.stillThere(field, field.offsetBy(dx: 99, dy: 11)), "moved a little")
check(!M.stillThere(field, field.offsetBy(dx: 101, dy: 0)) && !M.stillThere(field, field.offsetBy(dx: 0, dy: 13))
      && !M.stillThere(field, .zero), "moved by half its size, or gone")

check(M.host(URL(string: "https://Bank.Example.com/a?token=1")) == "bank.example.com", "only the host name")
check(M.host(URL(string: "file:///tmp/a")) == "" && M.host(nil) == "", "no host")
check(M.isChromium("com.google.Chrome.canary") && !M.isChromium("com.apple.Safari"), "Chromium browsers")

let windows: [[String: Any]] = [(1, 70, 1.0, box(0, 0, 50, 50)), (2, 80, 0.0, box(0, 0, 800, 600)), (3, 90, 1.0, box(100, 100, 50, 50)),
                                (4, 60, 1.0, box(0, 0, 800, 600))].map { (n: Int, pid: Int, alpha: Double, frame: CGRect) in
    ["kCGWindowNumber": n, "kCGWindowOwnerPID": pid, "kCGWindowAlpha": alpha, "kCGWindowBounds": frame.dictionaryRepresentation] }
check(M.topWindow(CGPoint(x: 120, y: 120), windows, []) == 90, "a window over the point")
check(M.topWindow(CGPoint(x: 120, y: 120), windows, [3]) == 60, "the pill lets clicks through")
check(M.topWindow(CGPoint(x: 300, y: 300), windows, []) == 60, "an invisible one covers nothing")
check(M.topWindow(CGPoint(x: 900, y: 900), windows, []) == nil, "no window there")
check(M.bestWindow(box(0, 25, 800, 600), [box(0, 25, 400, 300), box(1, 25, 800, 600)]) == 1, "the window that was read")
check(M.bestWindow(box(0, 25, 800, 600), [box(0, 25, 400, 300)]) == nil && M.bestWindow(box(0, 0, 1, 1), []) == nil, "none close")
check(M.pictureSize(CGSize(width: 1600, height: 1000), scale: 2) == CGSize(width: 1280, height: 800), "1280 on the long side")
check(M.pictureSize(CGSize(width: 300, height: 200), scale: 2) == CGSize(width: 600, height: 400), "never enlarged")
check(M.cocoa(box(10, 20, 30, 40), screenTop: 1000) == box(10, 940, 30, 40), "top left to bottom left")
check(M.inPicture(box(110, 220, 40, 20), box(100, 200, 400, 200), CGSize(width: 800, height: 400)) == box(20, 40, 80, 40), "in the picture")
check(M.inPicture(box(1, 2, 3, 4), .zero, CGSize(width: 800, height: 400)) == .zero, "a window without a size")
// two squares, 40 pixels apart, one of them near the edge: Vision's outlines, back in the picture's own pixels
let page = CGContext(data: nil, width: 400, height: 300, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                     bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
page.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1)); page.fill(box(0, 0, 400, 300))
page.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
page.fill(box(340, 300 - 20 - 16, 16, 16)); page.fill(box(300, 300 - 20 - 16, 16, 16))  // (drawn from the bottom left)
let round = M.around(CGPoint(x: 350, y: 30), page.makeImage()!, reading: false)!
for want in [box(340, 20, 16, 16), box(300, 20, 16, 16)] {
    check(round.shapes.contains { abs($0.minX - want.minX) < 2 && abs($0.minY - want.minY) < 2 && abs($0.width - 16) < 3 && abs($0.height - 16) < 3 },
          "a shape where it is drawn: \(want), got \(round.shapes)")
}
check(!M.around(CGPoint(x: 350, y: 30), page.makeImage()!, hiding: [box(330, 10, 30, 40)], reading: false)!.shapes.contains { $0.minX > 325 },
      "nothing in a password field")
check(M.around(CGPoint(x: 228, y: 30), page.makeImage()!, reading: false)!.shapes.allSatisfy { $0.maxX < 300 }, "a shape cut off by the edge")
check(round.text.isEmpty && M.around(CGPoint(x: 900, y: 900), page.makeImage()!, reading: false) == nil, "nothing off the picture")
check(M.numbers(box(1, 2, 3, 4)) == [1, 2, 3, 4], "a frame as numbers")

var moves = M.OwnerMoves()
func did(_ type: NSEvent.EventType, _ dx: CGFloat, _ at: Double, tag: Int64 = 0) -> String? {
    M.ownerDid(type, tag: tag, dx: dx, dy: 0, at: at, &moves)
}
check(did(.leftMouseDown, 0, 0, tag: M.ownEvent) == nil && did(.mouseMoved, 500, 0, tag: M.ownEvent) == nil, "our own events")
check(did(.leftMouseDown, 0, 0) == "clicked" && did(.scrollWheel, 0, 0) == "scrolled", "a click and a scroll count at once")
check(did(.mouseMoved, 6, 1.0) == nil && did(.mouseMoved, 6, 1.1) == nil, "12 points are not more than 12")
check(did(.mouseMoved, 1, 1.2) == "moved", "13 within 0.3 s")
check(did(.mouseMoved, 8, 2.0) == nil && did(.mouseMoved, 8, 2.4) == nil, "slow creeping doesn't count")
check(did(.mouseMoved, 9, 3.0) == nil && did(.leftMouseDragged, -9, 3.1) == nil, "a jiggle doesn't count")
check(did(.keyDown, 0, 4) == nil, "keys are not the mouse")
var lines: [TimeInterval] = []
let passed = (0..<20).filter { M.allow(&lines, at: Double($0) * 0.05) }.count
check(passed == 5 && M.allow(&lines, at: 1.01), "at most five lines a second")

let styles = ["free", "ask", "never"].map { RingView.style($0) }
check(Set(styles.map { $0.color }).count == 3 && Set(styles.map { $0.dashes }).count == 3, "colour and line both differ")

print("tag", M.ownEvent)
for f in failed { print("FAILED:", f) }
exit(failed.isEmpty ? 0 : 1)
"""
checks = build / "checks"
checks.mkdir()
(checks / "main.swift").write_text(CHECKS)
got = subprocess.run(["swiftc", "-o", str(checks / "run"), str(checks / "main.swift"), str(driver)], capture_output=True, text=True)
assert got.returncode == 0, got.stderr
got = subprocess.run([str(checks / "run")], capture_output=True, text=True, timeout=30)
assert got.returncode == 0, got.stdout + got.stderr
words = [line.split(" ", 1) for line in got.stdout.splitlines()]
assert ["tag", str(osd.OWN_EVENT)] in words, "the app and the hands tag events differently"
assert {w for k, w in words if k == "role"} <= set(eyes_module.ROLES), "a role the eyes would refuse"
# the one call that can make macOS ask is under the owner's own request only
source = driver.read_text()
assert source.count("CGRequestScreenCaptureAccess") == 1 and 'case "ask_picture"' in source.split("CGRequestScreenCaptureAccess")[0]
assert "AXIsProcessTrustedWithOptions" not in source

print("OK: mac-driver's eyes")
