#!/usr/bin/env python3
"""Sleep never lets a dictation type after it began: a live change under way ends first and none starts after (also
before sleep gets to cancel the session); the space after a live dictation, and its outcome ("done", "Stopped typing",
"Didn't catch anything"), are given only if sleep hasn't begun. A fake engine and microphone; typing, paste and
clipboard stood in for. (Sleep's other races: test_sleep_races.py.)

  python3 backend/tests/test_sleep_typing.py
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
a.cfg["dictation"]["typing"] = "instant"
real_snapshot = FakeRec.snapshot
# a live change on screen under way as the Mac sleeps: sleep waits for it, and none comes after
FakeRec.snapshot = lambda self: self.audio  # live passes as you speak
writing, release, writes = threading.Event(), threading.Event(), []
def slow_type(t):
    writing.set(); release.wait(2); writes.append(time.monotonic()); typed.append(t)
real_type, osd.type_text = osd.type_text, slow_type
fresh(); wait_until(writing.is_set, what="a live change under way")
slept_at = []; sleeper = threading.Thread(target=lambda: (a.on_sleep(), slept_at.append(time.monotonic())))
sleeper.start(); sleeper.join(0.3); waited = sleeper.is_alive()
release.set(); sleeper.join(); wait_until(settled, what="the live session to end"); nothing_more_for(0.4)
osd.type_text, FakeRec.snapshot, a.locked = real_type, real_snapshot, False
assert waited and writes and max(writes) <= slept_at[0], (waited, writes, slept_at)
# the space typed after a live dictation's words is checked and typed under the same lock: never after a sleep
A_joiner = A.joiner; armed, fired, typed_at, slept_at = [], [], [], []
def joiner(text):  # the check is about to look at the app in front: a sleep lands right then
    armed.append(True); return A_joiner(text)
real_focused = osd.focused_app
def focused():
    if armed and not fired:
        fired.append(True)
        t = threading.Thread(target=lambda: (a.on_sleep(), slept_at.append(time.monotonic()))); t.start(); t.join(0.3)
    return real_focused()
real_type = osd.type_text
def type_now(t):
    real_type(t); typed_at.append((t, time.monotonic()))
fresh(); a.stop(); A.joiner, osd.focused_app, osd.type_text = joiner, focused, type_now
wait_until(lambda: settled() and slept_at, what="it to end"); nothing_more_for(0.5)
A.joiner, osd.focused_app, osd.type_text, a.locked = A_joiner, real_focused, real_type, False
assert fired and not [t for t, at in typed_at if at > slept_at[0]], (fired, typed_at, slept_at)
# … and a sleep that lands as the worker keeps the finished dictation (after its first "cancelled?" check, before the
# space's lock): the space is not typed
real_remember, fired, typed_at, slept_at = a._remember, [], [], []
def remember_then_sleep(*args, **kw):  # the worker, keeping it: sleep begins (another thread)
    a._remember = real_remember; fired.append(True)
    t = threading.Thread(target=lambda: (a.on_sleep(), slept_at.append(time.monotonic()))); t.start(); t.join(0.3)
    return real_remember(*args, **kw)
real_type = osd.type_text
osd.type_text = lambda t: (real_type(t), typed_at.append((t, time.monotonic())))
fresh(); a._remember = remember_then_sleep; a.stop()
wait_until(lambda: settled() and slept_at, what="it to end"); nothing_more_for(0.4)
osd.type_text, a._remember, a.locked = real_type, real_remember, False
assert fired and not [t for t, at in typed_at if t == " "], (typed_at, slept_at)
# a live dictation types nothing from the moment sleep begins, even before sleep gets to cancel it (here: stopping a
# reading aloud stalls sleep for a second)
FakeRec.snapshot = lambda self: self.audio; FakeEngine.delay = 0.05
fresh(); wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its first words")
FakeEngine.words = "Some words and more"; began, real_reader_stop = [], a.reader.stop
real_type = osd.type_text; typed_at = []
osd.type_text = lambda t: (real_type(t), typed_at.append(time.monotonic()))
real_cancels = [(s_, s_.cancel) for s_ in a.running]
for s_, c in real_cancels:  # (sleep's own cancel of the session comes only after the stall)
    s_.cancel = (lambda c_: lambda: (time.sleep(1.0), c_()))(c)
began.append(None)
t = threading.Thread(target=a.on_sleep); t.start(); wait_until(lambda: a.locked, what="sleep to begin")
began[0] = time.monotonic(); t.join(); wait_until(settled, what="it to end"); nothing_more_for(0.3)
osd.type_text, FakeRec.snapshot, FakeEngine.delay, FakeEngine.words, a.locked = real_type, real_snapshot, 0.0, "Some words", False
assert not [at for at in typed_at if at > began[0]], (typed_at, began)
# a finishing live dictation that sleep cuts off just after its last check says nothing more (no "done")
real_remember, slept_at = a._remember, []
def remember_then_sleep(*args, **kw):
    a._remember = real_remember
    t = threading.Thread(target=lambda: (a.on_sleep(), slept_at.append(len(sent)))); t.start(); t.join(0.3)
    return real_remember(*args, **kw)
fresh(); a._remember = remember_then_sleep; a.stop(); wait_until(lambda: settled() and slept_at, what="it to end")
nothing_more_for(0.3); a._remember, a.locked = real_remember, False
assert not [v for k, v in sent[slept_at[0]:] if k == "hud" and v[0] in ("done", "notice")], sent[slept_at[0]:]
# … and once sleep has begun (the flag set), even before it cancels the finishing dictation: no "done", no space
real_remember, typed_at = a._remember, []
def remember_then_lock(*args, **kw):  # the worker keeping it: sleep's flag goes up (sleep hasn't cancelled it yet)
    a._remember = real_remember; a.locked = True
    return real_remember(*args, **kw)
real_type = osd.type_text; osd.type_text = lambda t: (real_type(t), typed_at.append(t))
fresh(); a._remember = remember_then_lock; at = len(sent); a.stop(); wait_until(settled, what="it to end")
nothing_more_for(0.3); osd.type_text, a._remember, a.locked = real_type, real_remember, False
assert " " not in typed_at and not [v for k, v in sent[at:] if k == "hud" and v[0] == "done"], (typed_at, sent[at:])
# reading aloud that starts just as sleep begins (after its check, sleep's stop of the reader coming first) is stopped
events, real_read_parts, real_reader_stop = [], a.reader.read_parts, a.reader.stop
a.reader.read_parts = lambda parts: (a.on_sleep(), events.append("started"), True)[-1]  # sleep lands just before
a.reader.stop = lambda: (events.append("stopped"), real_reader_stop())
a.read_parts([("Some text", None, None)])
a.reader.read_parts, a.reader.stop, a.locked = real_read_parts, real_reader_stop, False
assert "started" in events and "stopped" in events[events.index("started"):], events
# … also from the read-aloud shortcut
events.clear(); real_read, real_selected = a.reader.read, osd.selected_text
osd.selected_text = lambda *a_, **k: "Some text"
a.reader.read = lambda text: (a.on_sleep(), events.append("started"), True)[-1]  # sleep lands just before
a.reader.stop = lambda: (events.append("stopped"), real_reader_stop())
a.on_read()
a.reader.read, a.reader.stop, osd.selected_text, a.locked = real_read, real_reader_stop, real_selected, False
assert "started" in events and "stopped" in events[events.index("started"):], events
# … also Read again and Settings' voice preview
a.reader.last_parts = [("Some text", None, None)]
real_moods, real_age, real_ages, real_way = A.tts.moods, A.tts.voice_age, A.tts.mood_ages, A.tts.part_way
A.tts.moods = lambda d: ["calm"]; A.tts.voice_age = lambda v, d: "Adult"
A.tts.mood_ages = lambda d: {"calm": ["Adult"]}; A.tts.part_way = lambda *args: ("calm", 1.0)
for start in (a.read_again, lambda: a.preview_voice(), lambda: a.preview_voice("calm")):
    events.clear(); real_read, real_parts = a.reader.read, a.reader.read_parts
    a.reader.read = lambda text: (a.on_sleep(), events.append("started"), True)[-1]
    a.reader.read_parts = lambda parts: (a.on_sleep(), events.append("started"), True)[-1]
    a.reader.stop = lambda: (events.append("stopped"), real_reader_stop())
    start()
    a.reader.read, a.reader.read_parts, a.reader.stop, a.locked = real_read, real_parts, real_reader_stop, False
    assert "started" in events and "stopped" in events[events.index("started"):], (start, events)
A.tts.moods, A.tts.voice_age, A.tts.mood_ages, A.tts.part_way = real_moods, real_age, real_ages, real_way
a.engine = real_engine
print("sleep typing: ok")
a.server.stop()
