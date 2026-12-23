#!/usr/bin/env python3
"""What sleep leaves behind: a dictation whose microphone had closed keeps its own outcome; one caught recording or
closing gets no notice (nobody sees the screen then) — History keeps what it can, marked "ended by sleep", and the
menu counts it; a failing close, a raced start, an aborted start: nothing left recording, nothing lost, nothing said.
A fake engine and microphone; typing, paste and clipboard stood in for. (Sleep and a misbehaving microphone:
test_sleep_mic.py.)

  python3 backend/tests/test_sleep_reasons.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import re, shutil, sys, tempfile, threading, time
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
real_paste = osd.paste; pasting = threading.Event()
real_stop = FakeRec.stop
def broken_stop(self):
    FakeRec.stop = real_stop; self.active = False; raise OSError("the microphone went away")

notices_from = lambda at: [v[1] for k, v in sent[at:] if k == "hud" and v[0] == "notice"]
marked = lambda seen: [e for e in a.history if id(e) not in seen and e.get("note") == A.SLEPT_NOTE]  # History's mark

# a sleep just after a stop's microphone closed (unmuting the other apps still under way, which can take seconds):
# the dictation keeps its own outcome — sleep doesn't end it ("When you stop", nothing heard: "Didn't catch
# anything"; live: its remaining work ends silently, its entry marked cut off — sleep stopped its last pass)
real_unmute = a._unmute_others
for typing in ("end", "instant"):
    a.cfg["dictation"]["typing"] = typing; was_audio = a.recorder.audio
    if typing == "end":
        a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
    closed = threading.Event()
    a._unmute_others = lambda: (closed.set(), time.sleep(0.5), real_unmute())[-1]
    fresh(); seen = {id(e) for e in a.history}; stopping = threading.Thread(target=a.stop); stopping.start(); closed.wait(2)
    at = len(sent); a.on_sleep(); stopping.join(); wait_until(settled, what="it to end"); nothing_more_for(0.3)
    a._unmute_others, a.locked, a.recorder.audio = real_unmute, False, was_audio
    assert notices_from(at) == ([A.NOTHING] if typing == "end" else []), (typing, sent[at:])
    assert len(marked(seen)) == (typing == "instant"), (typing, marked(seen))
a.cfg["dictation"]["typing"] = "instant"
# a sleep whose own cancel finds the microphone failing to close, or that lands while a stop's close then fails:
# nothing left recording or typing, the pill gone, nothing said (a message about something else isn't said again)
for how in ("cancel", "stop"):
    FakeRec.stop = broken_stop; fresh(); a.copy("x"); at = len(sent)
    if how == "cancel":
        a.on_sleep()
    else:
        slow = threading.Event()
        def slow_broken(self):
            FakeRec.stop = real_stop; self.active = False; slow.set(); time.sleep(0.4); raise OSError("the microphone went away")
        FakeRec.stop = slow_broken
        def stop_quietly():
            try:
                a.stop()
            except OSError:
                pass  # (that close fails: this is about what sleep leaves)
        stopping = threading.Thread(target=stop_quietly); stopping.start(); slow.wait(2)
        a.on_sleep(); stopping.join()
    FakeRec.stop, a.locked = real_stop, False; nothing_more_for(0.3)
    assert not notices_from(at) and ("hud", ("hide", "")) in sent[at:], (how, sent[at:])
    assert not a.recorder.active and a.live is None and a.stopping is None and not a.collecting, how
# a live dictation whose pass failed while you spoke, then sleep (while recording, or as its stop closes the
# microphone): History keeps it as failed, with its recording; no notice
for when in ("recording", "closing"):
    FakeRec.snapshot = lambda self: self.audio; FakeEngine.fails = True
    fresh(); wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail")
    at = len(sent); seen = {id(e) for e in a.history}
    if when == "recording":
        a.on_sleep()
    else:
        FakeRec.slow_stop = 0.5; stopping = threading.Thread(target=a.stop); stopping.start()
        wait_until(lambda: not a.recorder.active, what="the microphone to stop"); a.on_sleep(); stopping.join()
    wait_until(settled, what="it to end"); nothing_more_for(0.3)
    FakeEngine.fails, FakeRec.slow_stop, FakeRec.snapshot, a.locked = False, 0.0, real_snapshot, False
    new = [e for e in a.history if id(e) not in seen]
    assert not notices_from(at) and len(new) == 1 and new[0]["text"] == A.FAILED_TEXT, (when, sent[at:], new)
# a stop that finishes closing its microphone just as sleep begins: one of them came first, and the outcome follows —
# the close first (sleep found it stopped): queued, its words come after sleep began — empty here, so no notice
# (nobody sees the screen) and nothing kept: its pill just ends. The close is marked done just as sleep begins
class Trap(A.App):
    armed = None  # run once, as the stop's close is marked done
    @property
    def stopping(self):
        return self.__dict__.get("_stopping")
    @stopping.setter
    def stopping(self, v):
        self.__dict__["_stopping"] = v
        if v is None and Trap.armed:
            go, Trap.armed = Trap.armed, None
            go()
a.__dict__["_stopping"] = a.__dict__.pop("stopping"); a.__class__ = Trap
sleepers = []
def sleep_now():
    t = threading.Thread(target=a.on_sleep); t.start(); sleepers.append(t); t.join(0.3)
a.cfg["dictation"]["typing"] = "end"; FakeEngine.words = ""
fresh(); Trap.armed = sleep_now; at = len(sent); a.stop(); sleepers[0].join(); a.locked = False
wait_until(settled, what="its end")
nothing_more_for(0.3)
a.__class__ = A.App; a.stopping = a.__dict__.pop("_stopping"); FakeEngine.words = "Some words"
a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at) and pill()[-1] == ("ended", ""), sent[at:]
# … and a silent stop whose microphone closes while sleep (already begun) stops reading aloud: sleep saw it closing —
# no notice, nothing kept, the pill just goes
a.cfg["dictation"]["typing"] = "end"; was_audio = a.recorder.audio; a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
FakeRec.slow_stop = 0.3; fresh(); seen = {id(e) for e in a.history}; stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the microphone to stop")
real_reader_stop = a.reader.stop
a.reader.stop = lambda: (real_reader_stop(), stopping.join())  # the close finishes while sleep stops the reading
at = len(sent); a.on_sleep(); a.reader.stop, a.locked, FakeRec.slow_stop, a.recorder.audio = real_reader_stop, False, 0.0, was_audio
wait_until(settled, what="it to end"); nothing_more_for(0.3); a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at) and pill()[-1] == ("hide", "") and not marked(seen), sent[at:]
# a start that sleep aborts just after its microphone opened, right after a silent "When you stop" dictation: nothing
# said for anyone — the older one keeps its "Didn't catch anything"
a.cfg["dictation"]["typing"] = "end"; was_audio = a.recorder.audio; a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
fresh(); a.stop(); wait_until(settled, what="the silent one"); at = len(sent)
real_is_locked = a.is_locked; sleepers = []
def sleep_now():
    a.is_locked = real_is_locked
    t = threading.Thread(target=a.on_sleep); t.start(); sleepers.append(t)
    wait_until(lambda: a.locked, what="sleep to begin")
    return real_is_locked()
a.is_locked = sleep_now; a.start(); a.is_locked = real_is_locked; sleepers[0].join(); a.locked = False
a.recorder.audio = was_audio; a.cfg["dictation"]["typing"] = "instant"; nothing_more_for(0.3)
assert not a.recorder.active and not notices_from(at), sent[at:]
# a sleep that reads a live dictation just as it starts (before its live session exists), with a stop then taking
# the lock first: sleep still ends it — History keeps it, marked
real_start_live, real_cancel, threads = a._start_live, a.cancel, []
def start_live(mode):  # the microphone open, the start's sleep check passed: sleep reads now
    a._start_live = real_start_live
    t = threading.Thread(target=a.on_sleep); t.start(); threads.append(t)
    wait_until(lambda: a.locked, what="sleep to begin")
    return real_start_live(mode)
a._start_live = start_live
a.cancel = lambda **kw: (setattr(a, "cancel", real_cancel), a.stop(), real_cancel(**kw))[-1]  # the stop first
seen = {id(e) for e in a.history}; at = len(sent); a.start(); threads[0].join(); a.cancel, a.locked = real_cancel, False
wait_until(settled, what="it to end"); nothing_more_for(0.3)
assert not notices_from(at) and len(marked(seen)) == 1 and marked(seen)[0]["text"] == A.UNTRANSCRIBED, (sent[at:], marked(seen))
# a live dictation whose microphone fails to close keeps what it typed in History (no sleep: not marked)
a.cfg["dictation"]["typing"] = "instant"; FakeRec.snapshot = lambda self: self.audio
fresh(); wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its words typed")
seen = {id(e) for e in a.history}; FakeRec.stop = broken_stop
try:
    a.stop()
except OSError:
    pass
FakeRec.stop, FakeRec.snapshot = real_stop, real_snapshot; wait_until(settled, what="it to end")
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == "Some words" and not new[0].get("note"), new
# a "When you stop" dictation sleep caught closing: with words, History has them, marked, nothing pasted; with none,
# nothing kept — no notice either way, even with a reason of its own
a.cfg["dictation"]["typing"] = "end"
for words in ("", "Some words"):
    FakeEngine.words, FakeEngine.hold, FakeEngine.held, FakeRec.slow_stop = words, threading.Event(), 0, 0.5
    fresh(); seen = {id(e) for e in a.history}; typed_before = len(typed)
    a.notify("The microphone is unplugged — check System Settings → Sound → Input")
    stopping = threading.Thread(target=a.stop); stopping.start()
    wait_until(lambda: not a.recorder.active, what="the microphone to stop"); at = len(sent); a.on_sleep(); stopping.join()
    wait_until(lambda: FakeEngine.held, what="its transcription in flight"); FakeEngine.hold.set()
    wait_until(settled, what="its end"); nothing_more_for(0.3)
    FakeEngine.words, FakeEngine.hold, FakeRec.slow_stop, a.locked = "Some words", None, 0.0, False
    assert not notices_from(at) and len(typed) == typed_before and pill()[-1] == ("ended", ""), (words, sent[at:])
    assert [e["text"] for e in marked(seen)] == ([words] if words else []), (words, marked(seen))
# a "When you stop" dictation already queued (its microphone closed) that sleep catches while it is transcribed, and
# that hears nothing: no notice either — its pill just ends
a.cfg["dictation"]["typing"] = "end"; FakeEngine.words, FakeEngine.hold, FakeEngine.held = "", threading.Event(), 0
fresh(); seen = {id(e) for e in a.history}; a.stop(); wait_until(lambda: FakeEngine.held, what="its transcription in flight")
at = len(sent); a.on_sleep(); FakeEngine.hold.set(); wait_until(settled, what="its end"); nothing_more_for(0.3)
FakeEngine.words, FakeEngine.hold, a.locked = "Some words", None, False
assert not notices_from(at) and pill()[-1] == ("ended", "") and not marked(seen), sent[at:]
a.cfg["dictation"]["typing"] = "instant"
a.engine = real_engine
print("sleep reasons: ok")
a.server.stop()
