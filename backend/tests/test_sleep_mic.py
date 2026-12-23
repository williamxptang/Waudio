#!/usr/bin/env python3
"""Sleep and a microphone that misbehaves: one that fails to close (stop, cancel, a start sleep aborts) leaves nothing
behind — no stop under way, its live session cut off, the pill hidden, its own reason said, nothing collected for it;
sleep shows no notice for the dictation it caught recording or closing (History marks what it kept), nor for a voice
sample or an older one; a queued dictation locking found with the login window in front is marked cut off, not "you
moved". A fake engine and microphone; typing, paste and clipboard stood in for.
(Sleep's other races: test_sleep_races.py.)

  python3 backend/tests/test_sleep_mic.py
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
real_paste = osd.paste; pasting = threading.Event()

# ... but a microphone that failed to close leaves no stop under way: a later sleep says nothing of it
real_stop = FakeRec.stop
def broken_stop(self):
    FakeRec.stop = real_stop; self.active = False; raise OSError("the microphone went away")
a.cfg["dictation"]["typing"] = "end"; FakeRec.stop = broken_stop; fresh()
try:
    a.stop()
except OSError:
    pass
at = len(sent); a.on_sleep(); nothing_more_for(0.3); a.locked = False; a.cfg["dictation"]["typing"] = "instant"
assert not [v for k, v in sent[at:] if (k == "hud" and v[0] == "notice") or k == "note"], sent[at:]  # nor kept
a.live = None
at = len(sent); a.copy("x")  # and a message now is shown, not kept for a stop that won't come
assert ("hud", ("notice", "Copied — press ⌘V to paste")) in sent[at:], sent[at:]  # (that broken stop left its session behind)
# ... nor a live one: its session is cut off (nothing more typed, the worker lets it go), a message about something
# else given while it recorded (the hint row's) isn't said again, and nothing waits for a stop that won't come; the
# same for a cancel and for a start sleep aborts
FakeRec.snapshot = lambda self: self.audio
FakeRec.stop = broken_stop; fresh(); a.copy("x"); at = len(sent)
try:
    a.stop()
except OSError:
    pass
wait_until(settled, what="the live session to be let go"); FakeRec.snapshot = real_snapshot
assert a.live is None and ("hud", ("hide", "")) in sent[at:] and not notices_from(at), sent[at:]
for end in (lambda: a.cancel(keep_audio=True), None):
    FakeRec.stop = broken_stop
    if end:
        fresh(); end_ = end
    else:  # a start that sleep aborts as its microphone opens
        FakeRec.on_start = a.on_sleep; end_ = a.start; sent.clear()
    try:
        end_()
    except OSError:
        pass
    FakeRec.on_start, FakeRec.stop, a.locked = None, real_stop, False
    at = len(sent); a.copy("x")
    assert ("hud", ("notice", "Copied — press ⌘V to paste")) in sent[at:], (end, sent[at:])
# ... and the pill doesn't stay on "listening": hidden, with the recording's own reason said
OWN = "The microphone is unplugged — check System Settings → Sound → Input"
FakeRec.stop = broken_stop; fresh(); a.notify(OWN); at = len(sent)
try:
    a.stop()
except OSError:
    pass
FakeRec.stop = real_stop
hud = [v for k, v in sent[at:] if k == "hud"]
assert ("hide", "") in hud and hud[-1] == ("notice", OWN), sent[at:]
# ... and a sleep whose cancel finds the microphone failing to close: hidden, nothing said (not even its own reason)
FakeRec.stop = broken_stop; fresh(); a.notify(OWN); at = len(sent); a.on_sleep(); FakeRec.stop, a.locked = real_stop, False
assert ("hud", ("hide", "")) in sent[at:] and not notices_from(at) and not a.recorder.active, sent[at:]
# ... a sleep while Settings → Speech records a voice sample speaks for no dictation (not an older one either)
a.cfg["dictation"]["typing"] = "end"; was_audio = a.recorder.audio; a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
fresh(); a.stop(); wait_until(settled, what="a silent dictation"); a.recorder.audio = was_audio
a.recording_voice, a.recorder.active = True, True; at = len(sent); a.notice = ("", 0.0); a.on_sleep()
a.recording_voice, a.recorder.active, a.locked = False, False, False; a.cfg["dictation"]["typing"] = "instant"
assert not [v for k, v in sent[at:] if k == "hud" and v[0] == "notice"] and not a.notice[0], (a.notice, sent[at:])  # the
# menu either (while a voice sample records, a message goes there only)
# ... a queued "When you stop" dictation that locking finds with the login window in front: marked cut off by sleep,
# no "you moved" notice
a.cfg["dictation"]["typing"] = "end"; FakeEngine.delay = 0.4
fresh(); seen = {id(e) for e in a.history}; a.stop(); at = len(sent); a.on_sleep(); front[0] = "loginwindow"; a.locked = False
wait_until(lambda: settled() and marked(seen), what="its end"); nothing_more_for(0.3)
FakeEngine.delay = 0.0; front[0] = "Notes"; a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at), sent[at:]
# ... one whose microphone was still closing as sleep began, or one stopped before sleep began and still queued, its
# words empty: nothing said either way (nobody sees the screen), its pill just ends
a.cfg["dictation"]["typing"] = "end"; FakeEngine.words = ""
for closing, said in ((True, []), (False, [])):
    FakeEngine.delay, FakeRec.slow_stop = 0.3, (0.5 if closing else 0.0)
    fresh(); stopping = threading.Thread(target=a.stop); stopping.start()
    if closing:
        wait_until(lambda: not a.recorder.active, what="the microphone to stop")
    else:
        stopping.join()
    at = len(sent); a.on_sleep(); stopping.join(); a.locked = False
    wait_until(settled, what="its end"); nothing_more_for(0.3)
    assert notices_from(at) == said and pill()[-1][0] in ("ended", "notice"), (closing, sent[at:])
FakeEngine.words, FakeEngine.delay, FakeRec.slow_stop = "Some words", 0.0, 0.0; a.cfg["dictation"]["typing"] = "instant"
# ... and "When you stop", nothing heard, stopped while sleep (already begun) waits for an older paste: nothing said,
# its pill goes
a.cfg["dictation"]["typing"] = "end"; pasting.clear()
osd.paste = lambda t: (pasting.set(), time.sleep(1.0), typed.append(t))
fresh(); a.stop(); wait_until(pasting.is_set, what="the older one's paste to begin")
was_audio = a.recorder.audio; a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32); fresh()
sleeper = threading.Thread(target=a.on_sleep); sleeper.start(); wait_until(lambda: a.locked, what="sleep to begin")
at = len(sent); a.stop(); sleeper.join(); wait_until(settled, what="both to end"); nothing_more_for(0.3)
osd.paste, a.locked, a.recorder.audio = real_paste, False, was_audio; a.cfg["dictation"]["typing"] = "instant"
assert not notices_from(at) and ("hud", ("hide", "")) in sent[at:], sent[at:]
a.engine = real_engine
print("sleep mic: ok")
a.server.stop()
