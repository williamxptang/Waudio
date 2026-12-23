#!/usr/bin/env python3
"""The Mac sleeping or locking at the worst moment never lets a dictation type, paste or carry on after it: between a
stop's two reads, just before a queued paste, as a stop draws "transcribing" (its pass returning or failing), while a
paste or a live change is under way (sleep waits for it; a start or stop never does). A fake engine and microphone;
typing, paste and clipboard stood in for. (Sleep ending dictations at all: test_dictation_sleep.py.)

  python3 backend/tests/test_sleep_races.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import shutil, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import nothing_more_for, wait_until
from waudio import config
tmp = Path(tempfile.mkdtemp()) / "config.toml"; shutil.copy(config.EXAMPLE, tmp); config.PATH = tmp
from waudio import app as A
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)  # never your real history
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
import numpy as np
osd = A.osd
sent = []
osd.play = lambda *a: None
# never your keyboard or clipboard: the dictations below type, paste and copy "Some words" into the app in front
typed = []
osd.type_text = lambda t: typed.append(t)
osd.delete_back = lambda n: typed.append(-n)
osd.paste = lambda t: typed.append(t)
osd.copy_text = lambda t: typed.append(t)
osd.clipboard_save = lambda: None
osd.clipboard_restore = lambda *a: None
osd.text_before_cursor = lambda: ""
osd.hud = lambda s, d="": sent.append(("hud", (s, d)))
osd.pill_level = lambda v: sent.append(("level", v))
osd.pill_mic = lambda n: sent.append(("mic", n))
osd.pill_hint = lambda t: sent.append(("hint", t))
osd.pill_note = lambda t: sent.append(("note", t))
osd.announce = lambda t: sent.append(("announce", t))
osd.pill_style = lambda p, theme: sent.append(("style", p))
osd.output_muted = lambda m=None: False
osd.output_playing = lambda: False
osd.focus_target = lambda: (1, None)
osd.focused_field = lambda: "text"

class FakeRec:
    active, device, length = False, "Test Mic", 0.0
    healthy, broken = True, False  # the microphone unplugged / failing to start, when a check says so
    on_start = None  # something else happening just as the microphone starts
    def start(self):
        if FakeRec.on_start:  # while it opens, as the real one: not active until it is open (or failed)
            FakeRec.on_start()
        if FakeRec.broken:
            raise OSError("no input device")
        self.active = True
    def switch(self): return "Other Mic"
    audio = np.zeros(int(1.5 * 16000), np.float32)  # silence, unless a check gives it speech
    slow_stop = 0.0  # seconds closing the microphone takes after it stops (as the real one: inactive at once)
    def stop(self):
        self.active = False
        time.sleep(FakeRec.slow_stop)
        return self.audio
    def take_level(self): return 0.5
    def seconds(self): return self.length
    def health(self): return (True, "") if FakeRec.healthy else (False, "unplugged")
    def position(self): return 0
    def snapshot(self): return np.zeros(0, np.float32)

a = A.App(); a.recorder = FakeRec()
a.cfg["audio"]["vad"] = False
def fresh():
    """A new dictation."""
    if a.recorder.active:
        a.cancel()
    sent.clear(); a.start(); assert a.recorder.active

from waudio.engine.engine import Result
class FakeEngine:
    loaded, capped, fails, delay, words, loaded_model = True, False, False, 0.0, "Some words", a.cfg["engine"]["model"]
    hold, held = None, 0  # hold: an Event every pass waits for (a pass "in flight"), then it reads fails; held: waiting
    def transcribe(self, audio, **kw):
        capped, fails = FakeEngine.capped, FakeEngine.fails  # as set when the job began
        if FakeEngine.hold is not None:
            FakeEngine.held += 1
            FakeEngine.hold.wait()
            fails = FakeEngine.fails
        time.sleep(FakeEngine.delay)
        if fails:
            raise RuntimeError("the model broke")
        return Result(FakeEngine.words, "en", 1.5, 0.1, capped=capped)
    def load(self):
        raise RuntimeError("the model is missing")  # only reached once a check says it isn't loaded
real_engine, a.engine = a.engine, FakeEngine()
front = ["Notes"]  # the app in front when the words are pasted
osd.paste = lambda t: (typed.append(t), sent.append(("paste", t))); osd.focused_app = lambda: front[0]
threading.Thread(target=a.worker, daemon=True).start()  # the transcription jobs
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
settled = lambda: not a.pending and not a.running and a.jobs.empty()
pill = lambda: [v for k, v in sent if k == "hud"]
notices_from = lambda at: [v[1] for k, v in sent[at:] if k == "hud" and v[0] == "notice"]
marked = lambda seen: [e for e in a.history if id(e) not in seen and e.get("note") == A.SLEPT_NOTE]  # History's mark
a.cfg["dictation"]["typing"] = "instant"
real_snapshot = FakeRec.snapshot
# a sleep that lands between the stop's two reads (locked, then the sleep count) never hands it the new count: "end"
# typing, unlocked again before its words, still doesn't paste
class Trap(A.App):
    armed = None  # run once, at the next read of locked, after that read
    @property
    def locked(self):
        was, go = self.__dict__["_locked"], Trap.armed
        Trap.armed = None
        if go:
            go()
        return was
    @locked.setter
    def locked(self, v):
        self.__dict__["_locked"] = v
a.__dict__["_locked"] = a.__dict__.pop("locked"); a.__class__ = Trap
sleepers = []
def sleep_between_reads():
    sleeper = threading.Thread(target=a.on_sleep); sleeper.start(); sleepers.append(sleeper)
    sleeper.join(0.3)  # as far as it gets before the stop reads the count
a.cfg["dictation"]["typing"] = "end"; FakeEngine.delay = 0.5; fresh(); typed_before = len(typed)
seen = {id(e) for e in a.history}; at = len(sent)
Trap.armed = sleep_between_reads; a.stop(); sleepers[0].join(); a.locked = False  # unlocked before its words
wait_until(lambda: settled() and marked(seen), what="its end")
a.__class__ = A.App; a.locked = a.__dict__.pop("_locked"); FakeEngine.delay = 0.0
assert len(typed) == typed_before and not notices_from(at), (typed[typed_before:], sent[at:])  # History marks it
# ... nor a sleep (and unlock) between the paste's last check and the paste itself: checked again as it pastes
real_ax_dead = A.ax_dead
def sleep_before_paste():
    A.ax_dead = real_ax_dead
    a.on_sleep(); a.locked = False
    return real_ax_dead()
fresh(); typed_before = len(typed); seen = {id(e) for e in a.history}; at = len(sent)
FakeEngine.delay = 0.3; a.stop(); A.ax_dead = sleep_before_paste  # its last check
wait_until(lambda: settled() and marked(seen), what="its end"); A.ax_dead, FakeEngine.delay = real_ax_dead, 0.0
assert len(typed) == typed_before and not notices_from(at), (typed[typed_before:], sent[at:])
a.cfg["dictation"]["typing"] = "instant"
# a sleep that cuts a live dictation off just as its stop draws "transcribing" still ends that: the pill isn't left on it
real_hud = osd.hud
def hud(state, detail=""):
    if state == "transcribing" and osd.hud is hud:
        osd.hud = real_hud
        sleeper = threading.Thread(target=a.on_sleep); sleeper.start(); sleeper.join()  # sleep cancels it here
    real_hud(state, detail)
real_snapshot = FakeRec.snapshot
for fails in (False, True):  # its pass in flight returning, or failing
    FakeRec.snapshot = lambda self: self.audio  # the microphone so far: live passes run as you speak
    fresh(); wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its words typed")
    FakeEngine.held, FakeEngine.hold = 0, threading.Event()  # the next pass waits (in flight), then fails or not
    wait_until(lambda: FakeEngine.held, what="a pass in flight")
    FakeEngine.fails = fails; osd.hud = hud; a.stop()
    FakeEngine.hold.set(); wait_until(settled, what="the live session to end"); nothing_more_for(0.4)
    osd.hud, a.locked, FakeEngine.hold, FakeEngine.fails, FakeRec.snapshot = real_hud, False, None, False, real_snapshot
    assert ("transcribing", "") in pill() and pill()[-1] == ("ended", ""), (fails, pill()[-4:])
# a queued paste under way never holds up a new dictation's start (nor its stop): only a sleep waits for it
a.cfg["dictation"]["typing"] = "end"; real_paste = osd.paste; pasting = threading.Event()
osd.paste = lambda t: (pasting.set(), time.sleep(1.0), typed.append(t))
fresh(); a.stop(); wait_until(pasting.is_set, what="the paste to begin")
t = time.monotonic(); a.start(); started = time.monotonic() - t
t = time.monotonic(); a.cancel(); stopped = time.monotonic() - t
wait_until(settled, what="the paste to end"); osd.paste = real_paste; a.cfg["dictation"]["typing"] = "instant"
assert started < 0.3 and stopped < 0.3, (started, stopped)
# ... while a sleep waiting for that paste has already turned the shortcut off: a dictation started meanwhile doesn't
# carry on through the sleep
a.cfg["dictation"]["typing"] = "end"; pasting.clear()
osd.paste = lambda t: (pasting.set(), time.sleep(1.0), typed.append(t))
fresh(); a.stop(); wait_until(pasting.is_set, what="the paste to begin")
entered = threading.Event()
sleeper = threading.Thread(target=lambda: (entered.set(), a.on_sleep())); sleeper.start(); entered.wait()
t = time.monotonic()  # the shortcut is off at once, or this start comes while sleep still waits for the paste (1 s)
wait_until(lambda: a.locked or time.monotonic() - t > 0.3, what="sleep to turn the shortcut off, or 0.3 s")
a.start(); sleeper.join(); wait_until(settled, what="the paste to end")
osd.paste = real_paste; a.cfg["dictation"]["typing"] = "instant"; still = a.recorder.active
if still:
    a.cancel()
a.locked = False
assert not still, "a dictation went on through the sleep"
# sleep while a stop is still closing the microphone (live): no notice, History keeps it marked
FakeEngine.delay, FakeRec.slow_stop = 0.6, 0.5
fresh(); seen = {id(e) for e in a.history}; stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the microphone to stop"); at = len(sent); a.on_sleep()
stopping.join(); wait_until(settled, what="it to end"); nothing_more_for(0.3)
FakeEngine.delay, FakeRec.slow_stop, a.locked = 0.0, 0.0, False
assert not notices_from(at) and len(marked(seen)) == 1, (sent[at:], marked(seen))
# ... "When you stop" with nothing heard: nothing kept, nothing said, the pill goes
a.cfg["dictation"]["typing"] = "end"; FakeRec.slow_stop = 0.5
was_audio = a.recorder.audio; a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
fresh(); stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the microphone to stop"); at = len(sent); a.on_sleep()
stopping.join(); wait_until(settled, what="it to end"); nothing_more_for(0.3)
FakeRec.slow_stop, a.locked, a.recorder.audio = 0.0, False, was_audio; a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at) and pill()[-1] == ("hide", ""), sent[at:]
# a sleep while the shortcut asks macOS again whether the screen is still locked: the sleep stands
real_screen = osd.screen_locked
def unlocked_then_slept():
    t = threading.Thread(target=a.on_sleep); t.start(); t.join()
    return False  # macOS said unlocked just before the sleep
a.locked, a.recheck_lock, osd.screen_locked = True, True, unlocked_then_slept
still_locked = a.is_locked(); osd.screen_locked, a.locked = real_screen, False
assert still_locked, "the shortcut came back on after a sleep"
# reading aloud stops as sleep begins, not after a paste under way
a.cfg["dictation"]["typing"] = "end"; pasting.clear(); stopped_reading = []
osd.paste = lambda t: (pasting.set(), time.sleep(1.0), typed.append(t))
fresh(); a.stop(); wait_until(pasting.is_set, what="the paste to begin")
real_reader_stop = a.reader.stop; a.reader.stop = lambda: (stopped_reading.append(time.monotonic()), real_reader_stop())
t0 = time.monotonic(); a.on_sleep(); wait_until(settled, what="the paste to end")
osd.paste, a.reader.stop, a.locked = real_paste, real_reader_stop, False; a.cfg["dictation"]["typing"] = "instant"
assert stopped_reading and stopped_reading[0] - t0 < 0.3, (stopped_reading, t0)
# a microphone that fails to close ("When you stop", nothing to say) still refreshes the menu (no "■ Stop" left over)
refreshes, real_refresh = [], a.refresh
a.refresh = lambda: (refreshes.append(True), real_refresh())
real_rec_stop = FakeRec.stop
def broken(self):
    FakeRec.stop = real_rec_stop; self.active = False; raise OSError("the microphone went away")
a.cfg["dictation"]["typing"] = "end"; fresh(); refreshes.clear(); FakeRec.stop = broken
try:
    a.stop()  # (it raises: its own refresh after the stop never comes)
except OSError:
    pass
a.refresh, FakeRec.stop = real_refresh, real_rec_stop; a.cfg["dictation"]["typing"] = "instant"
assert refreshes, "the menu was not refreshed"
# a queued dictation whose paste finds the login window in front just as sleep begins: not "you moved to another app"
# — sleep cut it off: no notice, History marks it
a.cfg["dictation"]["typing"] = "end"; FakeEngine.delay = 0.3; real_focused = osd.focused_app
def focused_as_sleep_begins():
    osd.focused_app = real_focused; a.on_sleep(); front[0] = "loginwindow"
    return real_focused()
fresh(); seen = {id(e) for e in a.history}
a.stop(); osd.focused_app = lambda: focused_as_sleep_begins() if a.pending and not a.recorder.active else real_focused()
at = len(sent); wait_until(lambda: settled() and marked(seen), what="its end"); nothing_more_for(0.3)
osd.focused_app, FakeEngine.delay, a.locked, front[0] = real_focused, 0.0, False, "Notes"; a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at), sent[at:]
a.engine = real_engine
print("sleep races: ok")
a.server.stop()
