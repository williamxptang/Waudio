#!/usr/bin/env python3
"""The pill's notices in the host (packaging/macos/Host.swift, the HUD class, compiled with a driver in place
of the app's main): a notice stays its full time while the work behind it (transcribing, done) waits; after
it, a waiting "done" just fades (its words are typed) and a waiting "transcribing" shows without the
notice's text; work that ended ("ended", before or during its notice) doesn't come back; a line while a notice
fades out is shown; a notice that replaces work still going on (transcribing) gives way to it after its time, as
does a second notice or a slider dragged and let go over it; a new dictation replaces a notice and carries
it on in the hint row; a hide hides it at once; dictated words after a notice are one line again. The compiled
copy never makes the panel opaque and records what VoiceOver would read instead of asking it: nothing shows
or speaks. Also: VoiceOver gets every notice; a notice wraps onto two lines, at the width of the size set while
it is up; placing mode puts the words and hint row back on one line.

  python3 backend/tests/test_pill_notice.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: swiftc
import re, subprocess, tempfile
from pathlib import Path
from waits import realtime
ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "packaging" / "macos"

host = (SRC / "Host.swift").read_text()
cut = host.find("// MARK: - main")
assert cut > 0, "Host.swift has no main section to replace"

DRIVER = r"""
extension HUD {
    func now() -> (state: String, visible: Bool, words: String, hint: String, lines: Int, hintLines: Int, wrapAt: CGFloat,
                   keepsStart: Bool) {
        (state, panel.isVisible, text.attributedStringValue.string, hintRow.isHidden ? "" : hintRow.stringValue,
         text.maximumNumberOfLines, hintRow.maximumNumberOfLines, text.preferredMaxLayoutWidth,
         text.lineBreakMode != .byTruncatingHead)  // a notice is cut (if ever) at its end, keeping its start
    }
}
var failed: [String] = []
var spoken: [String] = []  // what VoiceOver was asked to read (HUD.announce, recorded in this copy instead)
func check(_ ok: Bool, _ what: String) { if !ok { failed.append(what) } }
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let at = { (t: Double, f: @escaping () -> Void) in DispatchQueue.main.asyncAfter(deadline: .now() + t, execute: f) }
let short = "Didn't catch anything"  // HUD.noticeSeconds: 3.5 s
// one pill per case, all at once (each its own panel, never opaque)
func pill() -> HUD {
    let h = HUD()
    h.configure("{\"enabled\": true, \"position\": \"fixed\", \"spot\": [0.5, 0.1], \"theme\": \"light\"}")
    return h
}
let held = pill(), shown = pill(), twice = pill(), slider = pill(), carried = pill(), endedFirst = pill(),
    endedAfter = pill(), fading = pill(), hidden = pill(), resized = pill(), placed = pill(), noted = pill()
let off = HUD()  // the pill switched off in Settings: VoiceOver still reads its notices
off.configure("{\"enabled\": false, \"position\": \"fixed\", \"spot\": [0.5, 0.1], \"theme\": \"light\"}")
at(0.1) {
    held.show("notice", short); held.show("transcribing", ""); held.show("done", "Some words")
    shown.show("notice", short); shown.show("transcribing", "")
    twice.show("loading", ""); twice.show("notice", short); twice.show("notice", short)
    slider.show("loading", ""); slider.show("notice", short); slider.show("sizing", ""); slider.show("sizing_done", "")
    carried.show("notice", short); carried.show("listening", "")
    endedFirst.show("transcribing", ""); endedFirst.show("ended", ""); endedFirst.show("notice", short)
    endedAfter.show("transcribing", ""); endedAfter.show("notice", short); endedAfter.show("ended", "")
    fading.show("notice", short)
    hidden.show("transcribing", ""); hidden.show("hide", ""); hidden.show("notice", short)  // hidden, then a notice
    resized.show("notice", short)
    resized.configure("{\"enabled\": true, \"position\": \"fixed\", \"spot\": [0.5, 0.1], \"theme\": \"light\", \"scale\": 1.6}")
    placed.show("notice", short); placed.show("listening", ""); placed.note(short, message: true); placed.placeMode(true)
    off.show("notice", "With the pill off")
    noted.show("listening", ""); noted.note("Microphone unplugged — switched to Other Mic, check System Settings", message: true)
}
at(0.3) {
    var n = held.now(); check(n.state == "notice" && n.words == short, "the notice stays over transcribing / done: \(n)")
    check(n.lines == 2 && n.keepsStart, "a notice wraps onto two lines, keeping its start: \(n)")
    let m = noted.now(); check(m.hintLines == 2 && m.hint.hasPrefix("Microphone unplugged"), "a message in the hint row has two lines: \(m)")
    check(spoken.filter { $0 == short }.count == 12, "VoiceOver reads every notice once (12 shown so far): \(spoken)")
    check(spoken.contains("With the pill off") && !off.now().visible, "VoiceOver reads a notice with the pill off: \(spoken)")
    n = resized.now(); check(n.lines == 2 && abs(n.wrapAt - HUD.metrics(1.6).width) < 0.5, "a notice wraps at the new size's width: \(n)")
    n = placed.now(); check(n.lines == 1 && n.hintLines == 1, "placing mode: words and hint row one line again: \(n)")
    placed.placeMode(false)
    n = slider.now(); check(n.state == "loading" && n.visible, "work under a notice comes back after a slider drag: \(n)")
    n = carried.now(); check(n.state == "listening" && n.hint == short, "a new dictation carries the notice in its hint row: \(n)")
    carried.show("live", "Some words\u{1}still")
}
at(0.4) {
    let n = carried.now(); check(n.lines == 1, "dictated words are one line again: \(n)")
    carried.show("notice", short); carried.show("hide", "")
}
at(0.9) { let n = carried.now(); check(n.state == "hide" && !n.visible, "a hide hides a notice at once: \(n)") }
at(3.65) { fading.show("transcribing", "") }  // just after its time, while it fades
at(4.2) {
    var n = held.now(); check(n.state == "hide" && !n.visible, "after its time a waiting done fades: \(n)")
    n = shown.now(); check(n.state == "transcribing" && n.visible && n.words == "", "a waiting transcribing shows, without the notice's text: \(n)")
    n = twice.now(); check(n.state == "loading" && n.visible && n.words == "", "work a notice replaced comes back after it (through a second notice): \(n)")
    n = endedFirst.now(); check(n.state == "hide" && !n.visible, "work that ended (ended, then its notice) doesn't come back: \(n)")
    n = endedAfter.now(); check(n.state == "hide" && !n.visible, "nothing comes back after a notice once the work ended: \(n)")
    n = fading.now(); check(n.state == "transcribing" && n.visible, "a line while a notice fades is shown: \(n)")
    n = hidden.now(); check(n.state == "hide" && !n.visible, "work hidden before a notice doesn't come back: \(n)")
    if failed.isEmpty { print("ok") } else { print(failed.joined(separator: "\n")); exit(1) }
    exit(0)
}
// not app.run(): without a window-server session (a background or SSH run) NSApplication.run() never fires
// a Timer, and every notice would sit for ever; the same run loop, started by hand, keeps time everywhere
app.finishLaunching()
RunLoop.main.run()
"""

opaque = host[:cut].count("panel.alphaValue = 1")
assert opaque, "Host.swift no longer sets the panel opaque: keep this test's copy invisible another way"
# VoiceOver is recorded, never asked to speak, in this copy
post = re.search(r"NSAccessibility\.post\(element: NSApp as Any, notification: \.announcementRequested,.*?\]\)\n", host, re.S)
assert post, "Host.swift's VoiceOver announcement not found"
copy = host[:cut].replace("panel.alphaValue = 1", "panel.alphaValue = 0").replace(post.group(0), "spoken.append(text)\n")
work = Path(tempfile.mkdtemp())
(work / "main.swift").write_text(copy + DRIVER)
built = subprocess.run(["swiftc", "-o", str(work / "pill"), str(work / "main.swift"), str(SRC / "APISocket.swift"),
                        str(SRC / "MacDriver.swift")],
                       capture_output=True, text=True, timeout=180)
assert built.returncode == 0, built.stderr[-2000:]
if realtime("the pill's notices, each checked at a set moment of its seconds"):  # a busy machine's clock drifts
    ran = subprocess.run([str(work / "pill")], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0 and ran.stdout.strip() == "ok", ran.stdout + ran.stderr
print("pill notice: ok")
