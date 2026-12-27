#!/usr/bin/env python3
"""A dictation kept in History stays right through races and settings: a pass in flight that fails after it was
kept (Esc, sleep after a stop won) adds its note; it is kept once, also when a sleep stalls; a silent Esc keeps nothing
and takes no recording slot; the menu's Cancel works off the menu's thread; with History off the newest recordings
are still listed (Copy, Transcribe again, Delete, Clear). A fake engine and microphone; typing, paste and clipboard
stood in for. (Failed and cut-off dictations kept at all: test_dictation_history.py.)

  python3 backend/tests/test_dictation_history_races.py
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
real_snapshot, real_cancel = FakeRec.snapshot, a.cancel
cancel_item = next(i for i in a.menu().items if str(i).startswith("Cancel dictation"))
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)

# a pass in flight that fails after the dictation was already kept (cancelled with Esc, or cut off by sleep after the
# stop won the race) still says so: the words, then the note — on disk too
real_cancel = a.cancel
for how in ("Esc", "sleep after the stop"):
    a.cfg["dictation"]["typing"] = "instant"; FakeRec.snapshot = lambda self: self.audio
    fresh(); seen = {id(e) for e in a.history}
    wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its words typed")
    FakeEngine.held, FakeEngine.hold, FakeEngine.fails = 0, threading.Event(), True  # the next pass waits, then fails
    wait_until(lambda: FakeEngine.held, what="a pass in flight")
    if how == "Esc":
        a.user_key("escape")
    else:
        a.cancel = lambda **kw: (a.stop(), real_cancel(**kw))[1]; a.on_sleep()
    wait_until(lambda: [e for e in a.history if id(e) not in seen], what=f"it kept ({how})")
    kept = [e for e in a.history if id(e) not in seen]
    assert kept[0]["text"] == "Some words", (how, kept)  # kept before the pass failed
    FakeEngine.hold.set(); wait_until(settled, what="the pass to fail"); nothing_more_for(0.2)
    FakeEngine.hold, FakeEngine.fails, a.cancel, a.locked = None, False, real_cancel, False
    FakeRec.snapshot = real_snapshot
    new = [e for e in a.history if id(e) not in seen]
    assert len(new) == 1 and new[0]["text"] == f"Some words {A.FAILED_TEXT}", (how, new)
    assert a.store.get(new[0]["id"])["text"] == new[0]["text"], (how, a.store.get(new[0]["id"]))
# a stopped dictation the worker has already kept is not kept again by a sleep that read it as recording just before
# the stop (a stall): one entry, no notice, and not marked (the worker finished it: it was typed)
a.cfg["dictation"]["typing"] = "instant"; fresh(); session = a.live; seen = {id(e) for e in a.history}
a.stop(); wait_until(lambda: settled() and [e for e in a.history if id(e) not in seen], what="it kept by the worker")
a.recorder.active, a.live = True, session  # sleep's view from before the stop; then the stop is found done (its
a.cancel = lambda **kw: setattr(a.recorder, "active", False)  # cancel finds nothing to stop: -> None)
at = len(sent); a.on_sleep()
a.recorder.active, a.live, a.cancel, a.locked = False, None, real_cancel, False
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == "Some words" and not new[0].get("note"), new
assert not [v for k, v in sent[at:] if k == "hud" and v[0] == "notice"], sent[at:]
# a silent Esc keeps nothing: no entry, and a kept recording isn't pushed out of the newest 3 by it
a.cfg["dictation"]["typing"] = "end"; FakeEngine.fails = True
fresh(); a.stop(); wait_until(settled, what="a failed dictation"); FakeEngine.fails = False
failed = a.history[-1]; assert failed["text"] == A.FAILED_TEXT and failed["id"] in a.kept_recordings(), failed
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32); seen = {id(e) for e in a.history}
for _ in range(A.HISTORY_AUDIO):
    fresh(); a.user_key("escape"); wait_until(lambda: not a.recorder.active, what="Esc to cancel it")
nothing_more_for(0.2); a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
assert not [e for e in a.history if id(e) not in seen], list(a.history)[-1]
assert failed["id"] in a.kept_recordings(), list(a.history)
# the menu's ✕ Cancel saves off the menu's thread: the menu doesn't wait for a slow microphone close or disk
fresh(); FakeRec.slow_stop = 0.5; t = time.monotonic(); cancel_item(None); took = time.monotonic() - t
wait_until(lambda: not a.recorder.active and not a.lock.locked(), what="the cancel"); nothing_more_for(0.6)
FakeRec.slow_stop = 0.0
assert took < 0.25, took
# with History off, the newest recordings are still listed (Settings → History, "not saved") until a restart: Copy,
# Transcribe again and Delete work on them; copying (any entry) says so on the pill and in the menu
from waudio.server.api import Api
api = Api(a)
a.cfg["history"]["keep"] = False; a.cfg["dictation"]["typing"] = "end"; FakeEngine.fails = True
fresh(); a.stop(); wait_until(settled, what="a failed dictation"); FakeEngine.fails = False
rows = api.history_list()["entries"]
assert rows and rows[0].get("mem") and rows[0]["again"] and rows[0]["text"] == A.FAILED_TEXT, rows[:1]
mem = rows[0]["id"]
assert a.snapshot()["history"]["count"] == a.store.count() + len(a.memory_entries()), a.snapshot()["history"]  # Clear
version = a.store.version  # (the page redraws when it moves)
api.history_again(mem); wait_until(lambda: not a.pending, what="Transcribe again")
assert a.store.version > version, (version, a.store.version)
assert typed[-1] == "Some words" and api.history_list()["entries"][0]["text"] == "Some words", (typed[-1:], api.history_list())
api.history_copy(mem)
assert a.notice[0] == "Copied — press ⌘V to paste" and typed[-1] == "Some words", (a.notice, typed[-1:])
api.history_delete(mem)
assert not [r for r in api.history_list()["entries"] if r["id"] == mem], api.history_list()
a.cfg["history"]["keep"] = True
fresh(); a.stop(); wait_until(settled, what="a saved dictation"); a.notice = ("", 0.0)
saved = api.history_list()["entries"][0]; assert not saved.get("mem"), saved
api.history_copy(saved["id"]); assert a.notice[0] == "Copied — press ⌘V to paste", a.notice
# ... and Clear history clears them too
a.cfg["history"]["keep"] = False; FakeEngine.fails = True
fresh(); a.stop(); wait_until(settled, what="a failed dictation"); FakeEngine.fails = False
assert a.memory_entries(), list(a.history)
api.history_clear(); assert not api.history_list()["entries"] and a.snapshot()["history"]["count"] == 0, api.history_list()
a.cfg["history"]["keep"] = True
# a sleep that stalled before the stop keeps it first; the worker, finishing just then, doesn't keep it again
a.cfg["dictation"]["typing"] = "instant"; fresh(); session = a.live; seen = {id(e) for e in a.history}
real_levels = a._levels
def stalled_sleep(audio):  # the worker, its pass done, before it keeps it: the stalled sleep goes on now
    a._levels = real_levels
    running, a.running = a.running, []  # (sleep's own cancel of it came too late: it finished)
    a.recorder.active, a.live = True, session
    a.cancel = lambda **kw: setattr(a.recorder, "active", False)
    a.on_sleep()
    a.recorder.active, a.live, a.cancel, a.running, a.locked = False, None, real_cancel, running, False
    return real_levels(audio)
a._levels = stalled_sleep; a.stop(); wait_until(settled, what="it to end")
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["text"] == "Some words", new
# a sleep that stalls after cancelling the sessions, while the worker ends the cancelled one and then the stop comes:
# it still keeps it (it saw it recording before anything else), once, marked in History, no notice
a.cfg["dictation"]["typing"] = "instant"; fresh(); seen = {id(e) for e in a.history}; at = len(sent)
session = a.live; real_session_cancel = session.cancel
def stalled():  # inside on_sleep, its cancel of every session done: it stalls while the worker ends this one
    session.cancel = real_session_cancel  # (once: the stop cancels it again itself)
    real_session_cancel()
    threading.Thread(target=lambda: (wait_until(lambda: not a.running, what="the worker to end the cancelled session"),
                                     a.stop())).start()  # …and then the key is let go
    wait_until(lambda: not a.recorder.active, what="the stop")
session.cancel = stalled; a.on_sleep(); a.locked = False
wait_until(settled, what="it to end")
new = [e for e in a.history if id(e) not in seen]
assert len(new) == 1 and new[0]["audio"] is a.recorder.audio and new[0].get("note") == A.SLEPT_NOTE, new
assert not [v for k, v in sent[at:] if k == "hud" and v[0] == "notice"], sent[at:]
a.engine = real_engine
assert "Some words" in "".join(t for t in typed if isinstance(t, str)), typed  # it all went to the stand-ins
print("dictation history races: ok")
a.server.stop()
