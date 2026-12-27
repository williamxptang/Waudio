#!/usr/bin/env python3
"""A dictation that doesn't end in typed words still reaches History with its recording, so Transcribe again can
make it text: its transcription failing (live while you speak or after the stop, queued in "end" typing; the model
failing to load too) or the Mac's sleep cutting it off before anything was typed (while recording, or stopped and
still finishing). Never a tap with nothing said. A fake engine and microphone; typing, paste and clipboard stood in for.

  python3 backend/tests/test_dictation_history.py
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
    hold, held = None, 0  # hold: an Event every pass waits for (a pass "in flight"); held: passes waiting on it
    def transcribe(self, audio, **kw):
        capped, fails = FakeEngine.capped, FakeEngine.fails  # as set when the job began
        if fails == "after the stop":  # only a pass that runs once the microphone is off
            fails = not a.recorder.active
        if FakeEngine.hold is not None:
            FakeEngine.held += 1
            FakeEngine.hold.wait()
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

# a dictation that fails still reaches History with its recording (what it typed so far, or a note that it
# failed), so Transcribe again can make it text: live (the model doesn't load: while you speak; a pass fails: after
# the stop) and queued ("end" typing)
for typing, how in (("instant", "load"), ("instant", "fail"), ("end", "load"), ("end", "fail")):
    a.cfg["dictation"]["typing"] = typing
    FakeEngine.loaded, FakeEngine.fails = how != "load", how == "fail"
    front[0] = "Notes"; fresh(); seen = {id(e) for e in a.history}  # the recent list is capped: not by its length
    if typing == "instant" and how == "load":
        wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
    a.stop(); wait_until(settled, what=f"the {typing} dictation to fail ({how})")
    FakeEngine.loaded, FakeEngine.fails = True, False
    new = [e for e in a.history if id(e) not in seen]
    assert len(new) == 1 and new[0]["text"] == A.FAILED_TEXT and new[0]["audio"] is a.recorder.audio, (typing, how, new)
    assert new[0]["id"] and new[0]["id"] in a.kept_recordings(), (typing, how, new)  # Settings → History offers it
    a.again(new[0]); wait_until(lambda: not a.pending, what="Transcribe again")
    assert new[0]["text"] == "Some words", (typing, how, new[0]["text"])
# ... with words typed before it failed (while you speak, or in its last pass after the stop; or failed, then you
# cancelled it with Esc): the words, then the note
real_snapshot = FakeRec.snapshot
FakeRec.snapshot = lambda self: self.audio  # the microphone so far: live typing types as you speak
for when in ("speaking", "after the stop", "cancelled", "cancelled after a Return"):
    a.cfg["dictation"]["typing"] = "instant"; fresh(); seen = {id(e) for e in a.history}
    wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its words typed")
    if when == "cancelled after a Return":  # the note follows the words on their line, not on a new one
        FakeEngine.fails = True; a.user_key("enter")  # its next pass takes the Return, then fails: "Some words\n"
    FakeEngine.fails = "after the stop" if when == "after the stop" else True  # (a pass running as you stop
    if when != "after the stop":  # succeeds: the failure is the last pass's, after the stop)
        wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
    a.user_key("escape") if when.startswith("cancelled") else a.stop()
    wait_until(lambda: settled() and [e for e in a.history if id(e) not in seen], what=f"it in History ({when})")
    nothing_more_for(0.2); FakeEngine.fails = False  # (Esc cancels on its own thread)
    new = [e for e in a.history if id(e) not in seen]
    assert len(new) == 1 and new[0]["text"] == f"Some words {A.FAILED_TEXT}" and new[0]["audio"] is a.recorder.audio, (when, new)
FakeRec.snapshot = real_snapshot
# ... and when you cancel it from the menu after it failed (✕ Cancel keeps the recording, as Esc does)
cancel_item = next(i for i in a.menu().items if str(i).startswith("Cancel dictation"))
FakeEngine.loaded = False; fresh(); seen = {id(e) for e in a.history}
wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
cancel_item(None)  # off the menu's thread (as Esc): History has it once that thread is done
wait_until(lambda: not a.recorder.active and settled() and [e for e in a.history if id(e) not in seen], what="the cancel")
FakeEngine.loaded = True
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == A.FAILED_TEXT and new[0]["id"] in a.kept_recordings(), new
# ... but not a tap with nothing said (too short or silent: "end" typing never transcribes it either)
a.cfg["dictation"]["typing"] = "instant"; FakeEngine.loaded = False
a.recorder.audio = np.zeros(int(0.1 * 16000), np.float32)
fresh(); seen = {id(e) for e in a.history}
wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
a.stop(); wait_until(settled, what="the tap to end")
FakeEngine.loaded = True; a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
assert not [e for e in a.history if id(e) not in seen], list(a.history)[-1]
# ... and a dictation the Mac's sleep stops before anything was typed is kept too, for Transcribe again: live after it
# failed, or "end" typing (nothing is typed before the stop)
for typing, loaded, text in (("instant", False, A.FAILED_TEXT), ("instant", True, A.UNTRANSCRIBED), ("end", True, A.UNTRANSCRIBED)):
    a.cfg["dictation"]["typing"] = typing; FakeEngine.loaded = loaded
    fresh(); seen = {id(e) for e in a.history}
    if not loaded:
        wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
    a.on_sleep(); wait_until(settled, what="sleep to end it"); a.locked, FakeEngine.loaded = False, True
    new = [e for e in a.history if id(e) not in seen]
    assert len(new) == 1 and new[0]["text"] == text and new[0]["id"] in a.kept_recordings(), (typing, new)
# ... also when a Return you pressed is all it typed (no words: not text for History)
a.cfg["dictation"]["typing"] = "instant"; fresh(); seen = {id(e) for e in a.history}
a.user_key("enter"); wait_until(lambda: a.live is not None and a.live.text == "\n", what="the Return in the dictation")
a.on_sleep(); wait_until(settled, what="sleep to end it"); a.locked = False
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == A.UNTRANSCRIBED and new[0]["id"] in a.kept_recordings(), new
# ... and when sleep comes while its microphone is still closing after the stop: kept once, with its recording
a.cfg["dictation"]["typing"] = "instant"; FakeEngine.delay, FakeRec.slow_stop = 0.6, 0.5
fresh(); seen = {id(e) for e in a.history}
stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the microphone to stop"); a.on_sleep()
stopping.join(); wait_until(settled, what="the live session to end")
FakeEngine.delay, FakeRec.slow_stop, a.locked = 0.0, 0.0, False
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == A.UNTRANSCRIBED and new[0]["audio"] is a.recorder.audio, new
# ... while a silent one with only that Return gets no text in History: no "\n" line, no note (nothing was said)
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
fresh(); seen = {id(e) for e in a.history}
a.user_key("enter"); wait_until(lambda: a.live is not None and a.live.text == "\n", what="the Return in the dictation")
a.on_sleep(); wait_until(settled, what="sleep to end it"); a.locked = False
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
assert not [e for e in a.history if id(e) not in seen and e["text"]], list(a.history)[-1]  # nor a note: nothing said
a.cfg["dictation"]["typing"] = "end"
# a stopped live dictation that sleep cuts off before anything was typed is kept with its recording (its pass going on
# or failing): never lost
for fails, text in ((False, A.UNTRANSCRIBED), (True, A.FAILED_TEXT)):
    a.cfg["dictation"]["typing"] = "instant"; a.locked, FakeEngine.fails, FakeEngine.delay = False, fails, 0.6
    fresh(); a.stop(); time.sleep(0.1); seen = {id(e) for e in a.history}; a.on_sleep()
    wait_until(settled, what="the live session to end")
    new = [e for e in a.history if id(e) not in seen]
    assert len(new) == 1 and new[0]["text"] == text and new[0]["audio"] is a.recorder.audio, (fails, new)
a.locked, FakeEngine.fails, FakeEngine.delay = False, False, 0.0
# ... also when the stop (the key let go, the limit) wins the race with sleep: once, kept, and nothing more typed
real_cancel = a.cancel
a.cancel = lambda **kw: (a.stop(), real_cancel(**kw))[1]  # the stop takes the lock just before sleep's cancel
FakeEngine.delay = 0.6; fresh(); seen = {id(e) for e in a.history}; typed_before = len(typed); at = len(sent)
a.on_sleep(); wait_until(settled, what="the live session to end")
said = [v for k, v in sent[at:] if k == "hud"]
assert said[-1] == ("ended", "") and not [v for v in said if v[0] == "notice"], said  # no notice: nobody sees it
assert ("transcribing", "") not in said, said  # the stop doesn't start work sleep has cancelled
a.cancel, a.locked, FakeEngine.delay = real_cancel, False, 0.0
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == A.UNTRANSCRIBED and new[0]["audio"] is a.recorder.audio, new
assert new[0].get("note") == A.SLEPT_NOTE and a.store.get(new[0]["id"])["note"] == A.SLEPT_NOTE, new  # History marks it
assert len(typed) == typed_before, typed[typed_before:]
# ... and kept as failed when it had failed while you spoke
FakeEngine.loaded = False; fresh(); seen = {id(e) for e in a.history}
wait_until(lambda: ("note", "Transcribing failed — Settings → Troubleshoot") in sent, what="it to fail while you speak")
a.cancel = lambda **kw: (a.stop(), real_cancel(**kw))[1]
a.on_sleep(); wait_until(settled, what="the live session to end")
a.cancel, a.locked, FakeEngine.loaded = real_cancel, False, True
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == A.FAILED_TEXT and new[0]["audio"] is a.recorder.audio, new
# ... and with History switched off the stop-first race keeps it in memory only ("Not saved"), marked there, no notice
real_add, a.store.add = a.store.add, (lambda *args, **kw: None)
a.cancel = lambda **kw: (a.stop(), real_cancel(**kw))[1]
fresh(); at = len(sent); seen = {id(e) for e in a.history}
a.on_sleep(); wait_until(settled, what="the live session to end")
a.cancel, a.locked, a.store.add = real_cancel, False, real_add
said = [v for k, v in sent[at:] if k == "hud"]
assert said[-1] == ("ended", "") and not [v for v in said if v[0] == "notice"], said
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0].get("mem") and new[0].get("note") == A.SLEPT_NOTE, new

a.engine = real_engine
assert "Some words" in "".join(t for t in typed if isinstance(t, str)), typed  # it all went to the stand-ins
print("dictation history: ok")
a.server.stop()
