#!/usr/bin/env python3
"""mac-driver on the app's side (waudio/mac_driver/driver.py and its lines in app.py), with stand-ins for every part,
the microphone and the model: switched off it changes nothing; every way it ends ends it once and puts back the other
sounds and the microphone; a busy microphone, Esc once and twice, the dictation shortcut and read aloud during a
session; a part that fails at the start leaves everything as it was; the pill's lines; the words as heard. Then the
host's `driving` pill (Host.swift's HUD, compiled with a driver in place of the app's main, never opaque).

  python3 backend/tests/test_mac_driver_app.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: swiftc
import logging, re, shutil, subprocess, sys, tempfile, threading, types, os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
import numpy as np
from waits import wait_until
from waudio import config
tmp = Path(tempfile.mkdtemp()) / "config.toml"; shutil.copy(config.EXAMPLE, tmp); config.PATH = tmp

parts = []  # what each stand-in part was asked to do
fail = {}   # name of a step that raises


def did(what):
    parts.append(what)
    if what in fail:
        raise fail[what]


class Llm:
    loading = False
    loaded = True
    def __init__(self, cfg): self.cfg = cfg
    def awake(self, on): parts.append(f"awake {on}")
    def idle(self): pass
    def unload(self): parts.append("llm.unload")
    def snapshot(self): return {"loaded": True}


class Eyes:
    def watch(self, on_owner): did("eyes.watch" if on_owner else "eyes.unwatch")
    def show(self, frame, label, tone): did("eyes.clear")
    def picture_allowed(self): return False
    def ask_picture(self): did("eyes.ask_picture")


class Session:
    def __init__(self, llm, eyes, hands, ask, tell, settings, limit):
        did("session")
        made["limit"] = limit
        self.ask, self.tell, self.settings, self.running = ask, tell, settings, False
        made["session"] = self
    def start(self): did("session.start"); self.running = True
    def heard(self, heard): parts.append(("heard", heard))
    def owner(self, what): parts.append(f"owner {what}")
    def stop(self, why=""): did("session.stop"); self.running = False


class Ears:
    device = "Test Mic"
    def __init__(self, transcribe, on_heard, settings, language=None, **more):
        did("ears")
        self.transcribe, self.on_heard, self.more = transcribe, on_heard, more
        self.mic = types.SimpleNamespace()
        made["ears"] = self
    def start(self): did("ears.start")
    def stop(self): did("ears.stop")
    def level(self): return 0.5


made = {}
class Hands:
    def __init__(self, allowed):
        made["allowed"] = allowed


for name, cls in (("llm", ("LocalLlm", Llm)), ("eyes", ("Eyes", Eyes)), ("hands", ("Hands", Hands)),
                  ("session", ("Session", Session)), ("ears", ("Ears", Ears))):
    module = types.ModuleType(f"waudio.mac_driver.{name}")
    setattr(module, *cls)
    if name == "llm":  # the settings themselves are test_mac_driver_llm.py's
        module.option = lambda table, key: table[key]
    sys.modules[module.__name__] = module

from waudio import app as A
from waudio.engine.engine import Engine as RealEngine
from waudio.hub import app as hub_app
from waudio.hub.errors import HubError
from waudio.mac_driver import driver as D
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
osd = A.osd
pill, sounds, muted = [], [], [False]
osd.play = lambda *a: sounds.append("play")
osd.hud = lambda s, d="": pill.append((s, d))
osd.pill_level = osd.pill_mic = osd.pill_note = lambda *a: None
osd.pill_style = lambda style, theme: pill.append(("style", style))


def output_muted(mute=None):
    before = muted[0]
    if mute is not None:
        muted[0] = mute
    return before


osd.output_muted = output_muted
osd.output_playing = lambda: False
osd.focused_field = lambda: "text"
osd.focus_target = lambda: (1, None)
osd.focused_app = lambda: 1
osd.ax_works = lambda: True
osd.keyboard_language = lambda: "en"
osd.screen_locked = lambda: False
osd.run_on_main = lambda fn: None
asked, answer = [], [True]
ended_asks = []
osd.end_ask = ended_asks.append
osd.ask_owner = lambda title, text, timeout, remember=None: asked.append((title, timeout)) or answer[0]
paused, resumed = [], []
osd.pause_players = lambda: paused.append(1) or ["Music"]
osd.resume_players = resumed.extend


class Recorder:
    active = stuck = False
    device = "Test Mic"
    def start(self): self.active = True
    def stop(self): self.active = False; return np.zeros(0, np.float32)
    def health(self): return True, ""
    def position(self): return 0
    def snapshot(self): return np.zeros(0, np.float32)
    def take_level(self): return 0.0
    def seconds(self): return 0.0


class Engine:
    loaded = True
    loaded_model = "x"
    languages = ["English", "Chinese"]
    hears = "English", "heard"  # (the language, the words) when none is forced
    def ranked_languages(self): return self.languages
    def transcribe(self, audio, **how):
        parts.append(("transcribe", how.get("strict"), how.get("language"), how.get("commands", True), how.get("context"), how.get("here")))
        language = how.get("language")
        return types.SimpleNamespace(language=self.hears[0] if language in (None, "auto") else language, text=self.hears[1])


a = A.App()
a.recorder, a.engine = Recorder(), Engine()
a.cfg["dictation"]["typing"] = "end"
a.cfg["engine"]["follow_keyboard"] = False
d = a.driver
assert isinstance(a.llm, Llm) and a.llm.cfg is a.cfg["llm"] and osd.HOST_COMMANDS["driver_stop"] == d.stop


class Keys:
    made = []
    def __init__(self, keys, mode, on_start, on_stop, ms, platform, extra=(), single_when=None): self.extra = list(extra); Keys.made.append(self)
    def start(self): pass
    def stop(self): pass


A.Keyboard = Keys


def shortcuts():
    a.start_keyboard()
    return [e for e in Keys.made[-1].extra if e[1] == d.toggle]


# switched off (as a fresh install is): no shortcut, nothing starts, dictation as ever
assert not a.cfg["mac_driver"]["on"] and not shortcuts()
d.toggle()
assert not d.running and not parts and not pill
a.toggle(); assert a.recorder.active and not d.running
a.toggle(); assert not a.recorder.active
assert a.read_parts([("", None, None)]) != D.BUSY
a.notice = ("", 0.0)
a.set_option("mac_driver", "on", True)
assert len(shortcuts()) == 1 and not shortcuts()[0][2]()
assert [p for s, p in pill if s == "style"][-1]["driver_key"] == d.label() == "⌥G"
taken = a.cfg["mac_driver"]["keys"]
for clash in (a.cfg["shortcut"]["keys"], a.cfg["read"]["keys"]):
    a.cfg["mac_driver"]["keys"] = clash
    assert not shortcuts(), clash
a.cfg["mac_driver"]["keys"] = taken


def begin():
    parts.clear(); pill.clear(); sounds.clear(); made.clear()
    d.toggle()
    assert d.running and muted[0] and a.mic_lock.locked() and a.mute_marker.exists(), (d.problem, parts)
    made["run"] = d.run


def ended(how):
    wait_until(lambda: not d.running, what=f"the end by {how}")
    assert parts.count("session.stop") == 1 and parts.count("ears.stop") == 1 and "eyes.unwatch" in parts, (how, parts)
    assert not muted[0] and not a.mute_marker.exists() and not a.muted_others, how
    assert not a.mic_lock.locked() and a.mic_using() is None, how
    assert [s for s, _ in pill].count("ended") == 1, (how, pill)
    # however short it was, the model is told to rest (and so to forget what it was shown), and that is the last it hears
    wait_until(lambda: [p for p in parts if str(p).startswith("awake")][-1:] == ["awake False"]
               and (not made["run"].awake or "awake True" in parts), what="the model let rest")


# a session: the parts built and started, the microphone and the pill held
begin()
assert [p for p in parts if isinstance(p, str)][:5] == ["session", "ears", "ears.start", "eyes.watch", "session.start"], parts
assert made["session"].settings is a.cfg["mac_driver"] and a.mic_using() == "mac-driver"
assert pill[0] == ("driving", "Listening\x01"), pill
assert d.snapshot() == {"running": True, "state": "listening", "problem": "", "label": "⌥G", "show_only": True,
                        "picture_allowed": None}
assert shortcuts()[0][2]() and "mac-driver is listening" in a.status_text(), a.status_text()
wait_until(lambda: "awake True" in parts, what="the model kept warm")
assert any(str(i.text) == "Stop mac-driver  (⌥G)" and i.visible for i in a.menu().items)
# the dictation shortcut and reading aloud: a word of why, and nothing else
a.on_shortcut()
assert not a.recorder.active and a.notice[0] == D.BUSY and d.running, a.notice
a.notice = ("", 0.0); a.on_read(); assert a.notice[0] == D.BUSY and not a.reader.active
assert a.read_parts([("hello", None, None)]) == D.BUSY
# a single Esc and any other key drop what is running; the session goes on
a.user_key("escape"); a.user_key("a"); a.user_key("globe")
assert d.running and parts.count("owner key") == 2, parts
d.run.esc_at -= D.ESC_AGAIN_S  # a second Esc much later is a first one again
a.user_key("escape"); assert d.running
# the words are passed on; the ears transcribe with the spoken punctuation commands off
made["ears"].on_heard("words")
assert ("heard", "words") in parts
def passes(language=None):
    """The languages asked for, one per pass over the sound; never with a hint, and commands always off."""
    before = len(parts)
    made["ears"].transcribe(np.zeros(10, np.float32), language=language)
    calls = [p for p in parts[before:] if p[0] == "transcribe"]
    assert all(p[1] is False and p[3] is False and p[4] == "" and p[5] is True for p in calls), calls  # (no hint: "", not None = yours)
    return [p[2] for p in calls]


# the hands ask the rules once more right before an app is opened
assert made["allowed"]("com.apple.Notes") and not made["allowed"]("com.apple.Terminal") and not made["allowed"]("")
assert made["limit"] == a.cfg["llm"]["context_tokens"] == 9000
# the language is the one heard, if it is one of the owner's (Cantonese beside Chinese); a mishearing is heard again
for hears, want in ((("English", "open mail"), ["auto"]), (("Cantonese", "開郵件"), ["auto"]), (("Thai", "ลุกหลอก"), ["auto", "Cantonese"]),
                    (("French", "ouvre"), ["auto", "English"]), (("Thai", ""), ["auto"])):
    a.engine.hears = hears
    assert passes() == want, (hears, passes())
assert passes("Cantonese") == ["Cantonese"]
a.engine.languages, a.engine.hears = ["English"], ("English", "heard")
assert passes() == [None], "one language set: the engine keeps to it"
a.engine.languages, a.engine.hears = ["Chinese"], ("Thai", "ลุกหลอก")
assert passes() == [None], "Chinese alone is one language too"
a.engine.languages = ["English", "Chinese"]
# the real engine under it: off also with no raw answer, and for a pass cut as a repeat loop
class Far:
    def __init__(self, text, raw):
        self.answer = ("English", text, raw)

    def transcribe(self, *args, **how):
        return self.answer


real, stand_in = RealEngine({"language": "auto"}, {"commands": True}), a.engine
a.engine, said_here = real, "write here. New line. Then world. "
for text, raw, cut in ((said_here, "", False), (said_here + "and on " * 40, "raw", True)):
    real.runner, real.load, real.via = Far(text, raw), lambda: None, Far("sent to the server", "")
    heard = d._transcribe(None)(np.zeros(16000, np.float32))
    assert heard.text != "sent to the server", "this microphone's sound stays on this Mac"
    real.via = None
    assert heard.cut == cut and "New line" in heard.text and "\n" not in heard.text, heard
    assert "\n" in real.transcribe(np.zeros(16000, np.float32)).text, "dictation lost its commands"
a.engine = stand_in

# the pill: a state word and the words (the newest kept) or the answer (its start kept)
session = made["session"]
session.tell("hearing", "one " * 100 + "newest")
assert pill[-1][1].startswith("Listening\x01") and pill[-1][1].endswith("newest") and len(pill[-1][1]) <= 230, pill[-1]
session.tell("said", "First " + "answer " * 60)
assert pill[-1][1].startswith("Answer\x01First answer") and len(pill[-1][1]) <= 230, pill[-1]
session.tell("acting", "open Notes")
assert pill[-1] == ("driving", "Doing\x01open Notes") and d.snapshot()["state"] == "acting"
# the owner's Allow: only True is a yes
assert session.ask("Send it?", "text") is True and asked[-1] == ("Send it?", 30)
for no in (False, None, "remember"):
    answer[0] = no
    assert session.ask("Send it?", "text") is False, no
answer[0] = True
# a pill that doesn't take its line never holds up the hands
quick, stuck, inside = osd.hud, threading.Event(), threading.Event()
osd.hud = lambda s, detail="": (inside.set(), stuck.wait(20)) if s == "driving" else quick(s, detail)
threading.Thread(target=session.tell, args=("hearing", "words"), daemon=True).start()
assert inside.wait(5)
ending = threading.Thread(target=d.stop, daemon=True); ending.start()
wait_until(lambda: "session.stop" in parts, what="the hands let go while the pill is stuck")
stuck.set(); ending.join(10)
osd.hud = quick
begin(); session = made["session"]
# an older dictation finishing draws nothing over it
assert not a._newest(a.session)
d.toggle(); ended("the shortcut")
assert pill[-1][0] == "ended" or pill[-2][0] == "ended", pill[-3:]
session.tell("hearing", "late"); made["ears"].on_heard("late")
assert ("driving", "Listening\x01late") not in pill and ("heard", "late") not in parts, "something after its end"
assert session.ask("Send it?", "text") is False, "asked after its end"
assert ended_asks == ["Send it?"], ended_asks  # its question left the screen
# why it ended may name what was said: shown, never logged
logged = []
keep = logging.Handler(); keep.emit = lambda r: logged.append(r.getMessage()); logging.getLogger("waudio").addHandler(keep)
was = logging.getLogger("waudio").level; logging.getLogger("waudio").setLevel(logging.INFO)
begin()
made["session"].tell("off", "I can't find an app called “Frobnitz”.")
wait_until(lambda: not d.running and "Frobnitz" in a.notice[0], what="its end, told")
assert logged and not any("Frobnitz" in line for line in logged), logged
logging.getLogger("waudio").removeHandler(keep); logging.getLogger("waudio").setLevel(was)


def esc_twice(): a.user_key("escape"); a.user_key("escape")
def sleeps(): a.on_sleep(); a.locked = False
def menu(): next(i for i in a.menu().items if str(i.text) == "Stop mac-driver  (⌥G)")(None)
def unload(): a.unload_all()  # (the menu's: the models go, so it ends first)
def switched_off(): a.set_option("mac_driver", "on", False); a.cfg["mac_driver"]["on"] = True
def itself(): made["session"].running = False
def says_off(): made["session"].tell("off", "")
def no_access(): osd.ax_works = lambda: False
def deaf(): made["ears"].more["lost"]("Microphone stalled and no other input")


for how in (esc_twice, sleeps, menu, unload, switched_off, itself, says_off, no_access, deaf,
            lambda: osd.HOST_COMMANDS["driver_stop"]()):
    begin()
    how()
    ended(how.__name__)
    d.stop()  # again: nothing more
    assert parts.count("session.stop") == 1 and [s for s, _ in pill].count("ended") == 1, how.__name__
    if how in (no_access, deaf):
        assert "Accessibility" in a.notice[0] or "Microphone stalled" in a.notice[0], a.notice
    osd.ax_works = lambda: True
# three problems in a row end the session: the last one is said
begin()
made["session"].tell("trouble", "The model can't run")
assert pill[-1] == ("driving", "Problem\x01The model can't run") and d.snapshot()["problem"] == "The model can't run"
made["session"].running = False
ended("trouble")
assert a.notice[0] == "The model can't run", a.notice

# quit ends it and unloads the model
begin()
a.icon, a.server.stop, a.api_socket.close = types.SimpleNamespace(stop=lambda: None), lambda: None, lambda: None
a.icon_running.set()
a.quit()
ended("quit")
assert "llm.unload" in parts
a._quitting = False


# own test: a helper, for a start that is refused
def refused(why):
    parts.clear(); pill.clear(); a.notice = ("", 0.0)
    d.toggle()
    assert not d.running and not parts and why in a.notice[0] and d.snapshot()["problem"] == a.notice[0], (why, a.notice, parts)
    assert not muted[0], why


# the microphone busy, Accessibility off, the Mac locked
a.toggle(); refused("Stop dictating first"); assert a.recorder.active and a.mic_using(); a.toggle()
a.plugins = types.SimpleNamespace(devices=types.SimpleNamespace(app_takes=lambda device, take: "meter"), name_of=lambda p: "Meter")
refused("in use by Meter"); assert not a.mic_lock.locked(); a.plugins = None
with a.mic_lock:
    refused("Checking the microphone")
a.pending = 1; refused("still finishing"); a.pending = 0
osd.ax_works = lambda: False; refused("Accessibility"); osd.ax_works = lambda: True
a.locked = True; a.notice = ("", 0.0); d.toggle(); assert not d.running and not a.mic_lock.locked(); a.locked = False
# a part that fails, or is missing: everything as it was
for step in ("session", "ears", "ears.start", "eyes.watch", "session.start"):
    fail.clear(); fail[step] = RuntimeError("boom")
    parts.clear(); pill.clear(); d.toggle()
    assert not d.running and not muted[0] and not a.mic_lock.locked() and not a.mute_marker.exists(), step
    assert "couldn't start" in a.notice[0] and ("ears.start" not in parts or "ears.stop" in parts), (step, parts)
    if step != "session":  # (told on a thread: it must not come among the next one's parts)
        wait_until(lambda: "awake False" in parts, what="the model let rest")
fail.clear()
hands = sys.modules["waudio.mac_driver.hands"]
sys.modules["waudio.mac_driver.hands"] = None
refused("A part of mac-driver is missing"); assert not a.mic_lock.locked()
sys.modules["waudio.mac_driver.hands"] = hands

# Music and Spotify paused instead, and put back
a.cfg["audio"]["others"] = "pause"
parts.clear(); d.toggle(); wait_until(lambda: a.paused_players == ["Music"], what="music paused")
assert not muted[0]
d.toggle(); wait_until(lambda: resumed == ["Music"], what="music resumed")
a.cfg["audio"]["others"] = "mute"
# the model still loading: the pill says so, and the microphone already listens
a.llm.loaded = False
begin(); assert pill[0] == ("driving", "Loading\x01") and "ears.start" in parts; d.toggle(); ended("loading")
a.llm.loaded = True
d.ask_picture(); assert "eyes.ask_picture" in parts
parts.clear(); osd.MAC = False; d.ask_picture(); osd.MAC = True
assert not parts, "another system has no such eyes"

# a session that starts while a reading is being prepared is never read into, whichever way the reading was asked
read = []
a.reader.read = lambda text, voice=None: read.append(text) or True
a.reader.read_parts = lambda pieces: read.append(pieces) or True
a.reader.last_parts = [("again", None, None)]


def session_starts_at(owner, name):
    """owner.name, with a session starting the first time it is called."""
    real = getattr(owner, name)

    def once(*args):
        setattr(owner, name, real)
        d.toggle()
        assert d.running, d.problem
        return real(*args)

    setattr(owner, name, once)


real_selected = getattr(osd, "selected_text")
osd.selected_text = lambda: "the selection"
session_starts_at(osd, "selected_text")
a.notice = ("", 0.0); a.on_read()
assert d.running and not read and a.notice[0] == D.BUSY, (read, a.notice)
d.toggle()
osd.selected_text = real_selected
voices = tempfile.mkdtemp()
with open(os.path.join(voices, "moods.json"), "w") as f:
    f.write('{"Calm": {"text": "calmly"}}')
a.cfg["read"]["voices_dir"], a.cfg["read"]["voice"] = voices, ""
for mood in (None, "Calm"):
    session_starts_at(a, "is_locked")
    try:
        a.preview_voice(mood)
        raise AssertionError("a preview read into a session")
    except ValueError as error:
        assert str(error) == D.BUSY and d.running and not read, (error, read)
    d.toggle()
session_starts_at(a, "is_locked")
a.read_again()
assert d.running and not read, read
try:
    hub_app.play(a, "a program's text", None, None)
    raise AssertionError("the hub read into a session")
except HubError as error:
    assert error.kind == "busy" and str(error) == D.BUSY and not read, (error, read)
d.toggle()
hub_app.play(a, "a program's text", None, None)
a.read_again()
assert len(read) == 2, read

# the page's state never waits for the eyes: the last answer, asked in the background, at most every ALLOWED_EVERY_S
asks, held = [], threading.Event()
Eyes.picture_allowed = lambda self: asks.append(1) or held.wait(10) or True
osd.HOSTED, was_hosted = True, osd.HOSTED
d.picture_allowed, d.allowed_at = None, float("-inf")
eyes, d._eyes = d._eyes, None
assert d.snapshot()["picture_allowed"] is None and d._eyes is None and not asks, "eyes made just to ask"
d._eyes = eyes
assert d.snapshot()["picture_allowed"] is None and d.snapshot()["picture_allowed"] is None
wait_until(lambda: asks, what="the question")
held.set()
wait_until(lambda: d.snapshot()["picture_allowed"] is True, what="the answer")
assert len(asks) == 1, asks
osd.HOSTED = was_hosted
d.allowed_at = float("-inf"); d.snapshot(); assert len(asks) == 1, "asked without the host"

# ---------- the host's pill ----------
SRC = ROOT / "packaging" / "macos"
host = (SRC / "Host.swift").read_text()
cut = host.find("// MARK: - main")
assert cut > 0, "Host.swift has no main section to replace"
DRIVER = r"""
extension HUD {
    func now() -> (state: String, visible: Bool, words: String, hint: String, button: Bool, clickThrough: Bool) {
        (state, panel.isVisible, text.isHidden ? "" : text.attributedStringValue.string,
         hintRow.isHidden ? "" : hintRow.stringValue, stopPanel.isVisible && !stopPanel.ignoresMouseEvents,
         panel.ignoresMouseEvents)
    }
    func press() { _ = stopButton.accessibilityPerformPress() }
    var dotColor: CGColor? { dot.layer?.backgroundColor }
}
var failed: [String] = []
var spoken: [String] = []
var sent: [String] = []
func check(_ ok: Bool, _ what: String) { if !ok { failed.append(what) } }
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let at = { (t: Double, f: @escaping () -> Void) in DispatchQueue.main.asyncAfter(deadline: .now() + t, execute: f) }
func pill(_ enabled: Bool) -> HUD {
    let h = HUD()
    h.configure("{\"enabled\": \(enabled), \"position\": \"pointer\", \"theme\": \"light\", \"hints\": false, \"driver_key\": \"⌥G\"}")
    h.send = { sent.append($0) }
    return h
}
let p = pill(true), off = pill(false)
let line = "Listening\u{1}open Notes"
let has = { (words: String) in words.hasPrefix("Listening") && words.hasSuffix("open Notes") }
at(0.1) {
    p.show("driving", line)
    var n = p.now()
    check(n.state == "driving" && n.visible && has(n.words), "driving shows the word and the words: \(n)")
    check(n.hint == "⌥G or Esc Esc ends it", "it says how to end it, key hints off too: \(n)")
    check(n.button && n.clickThrough, "a stop button that takes clicks, the pill none: \(n)")
    p.press(); check(sent == ["WAUDIO_DO driver_stop"], "the button stops mac-driver: \(sent)")
    off.show("driving", line); check(off.now().visible, "it shows with the pill switched off")
    let mine = p.dotColor
    let dictation = pill(true); dictation.show("listening", "")
    check(mine != dictation.dotColor, "a colour of its own")
    dictation.show("hide", "")
    for other in ["done", "hide", "transcribing", "live", "listening"] { p.show(other, "x") }
    n = p.now(); check(n.state == "driving" && has(n.words), "nothing else takes its place: \(n)")
    p.show("driving", "Doing\u{1}open Notes"); p.show("driving", "Asking\u{1}Send it?"); p.show("driving", "Asking\u{1}Send it?")
    check(spoken == ["mac-driver is listening", "mac-driver is listening", "Send it?"], "start and questions, not every word: \(spoken)")
    p.show("driving", line)
    p.show("notice", "Microphone switched")
    n = p.now(); check(n.state == "notice" && !n.button, "a notice covers it: \(n)")
    p.show("driving", "Thinking\u{1}open Notes")
    check(p.now().state == "notice", "the notice stays its time")
    p.show("sizing", "words"); p.show("sizing_done", "")
    n = p.now(); check(n.state == "driving" && n.words.hasPrefix("Thinking"), "after a Settings preview it comes back: \(n)")
    p.show("notice", "Microphone switched")
}
at(4.2) {
    var n = p.now(); check(n.state == "driving" && n.visible && n.button && n.words.hasPrefix("Thinking"), "after a notice it comes back: \(n)")
    spoken = []
    p.show("ended", ""); off.show("ended", "")
    check(spoken == ["mac-driver stopped", "mac-driver stopped"], "the end is read: \(spoken)")
    check(!p.now().button, "the button goes at the end")
}
at(4.8) {
    var n = p.now(); check(n.state == "hide" && !n.visible, "ended takes it away: \(n)")
    n = off.now(); check(!n.visible, "also with the pill off: \(n)")
    p.show("listening", "")
    n = p.now(); check(n.state == "listening" && !n.button && n.hint == "", "dictation's pill as before: \(n)")
    if failed.isEmpty { print("ok") } else { print(failed.joined(separator: "\n")); exit(1) }
    exit(0)
}
app.finishLaunching()
RunLoop.main.run()
"""
assert host[:cut].count("panel.alphaValue = 1"), "Host.swift no longer sets the panel opaque: keep this copy invisible another way"
assert host[:cut].count("ctx.duration = 0.25") == 1, "the pill's fade has changed: keep this copy's without an animation"
post = re.search(r"NSAccessibility\.post\(element: NSApp as Any, notification: \.announcementRequested,.*?\]\)\n", host, re.S)
assert post, "Host.swift's VoiceOver announcement not found"
copy = host[:cut].replace("panel.alphaValue = 1", "panel.alphaValue = 0").replace(
    "ctx.duration = 0.25", "ctx.duration = 0").replace(  # (macOS finishes no animation while the screen is off)
    post.group(0), "spoken.append(text)\n")
work = Path(tempfile.mkdtemp())
(work / "main.swift").write_text(copy + DRIVER)
built = subprocess.run(["swiftc", "-o", str(work / "pill"), str(work / "main.swift"), str(SRC / "APISocket.swift"),
                        str(SRC / "MacDriver.swift")], capture_output=True, text=True, timeout=300)
assert built.returncode == 0, built.stderr[-2000:]
ran = subprocess.run([str(work / "pill")], capture_output=True, text=True, timeout=30)
assert ran.returncode == 0 and ran.stdout.strip() == "ok", ran.stdout + ran.stderr
print("mac-driver app: ok")
