#!/usr/bin/env python3
"""The Mac sleeping or locking (on_sleep) ends every dictation at once: one recording, one still finishing, one whose
microphone is still opening or closing — nothing is typed or pasted after it, even if you unlock before a queued
dictation's words are ready (its text is in History); why it stopped is what the pill says last. A fake engine and
microphone (one that can be slow to close); typing, paste and clipboard stood in for.

  python3 backend/tests/test_dictation_sleep.py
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
notices = lambda at=0: [v for v in pill()[at:] if v[0] == "notice"]
marked = lambda seen: [e for e in a.history if id(e) not in seen and e.get("note") == A.SLEPT_NOTE]  # History's mark
a.cfg["dictation"]["typing"] = "instant"

# the Mac sleeping mid-dictation (live), with an earlier one still finishing: no notice (nobody sees the screen),
# both marked in History and counted once each in the menu — sleep and lock both come, and the second changes nothing
FakeEngine.delay = 0.8
fresh(); a.stop(); time.sleep(0.1); a.start()  # the first still in its final pass, the second recording
assert a.recorder.active and len(a.running) == 2, a.running
seen = {id(e) for e in a.history}; at = len(pill()); a.slept_count = 0
a.on_sleep(); a.on_sleep()
wait_until(settled, what="the live session to end"); nothing_more_for(0.4)
assert not notices(at) and len(marked(seen)) == 2 and a.slept_count == 2, (pill()[at:], list(a.history)[-2:])
assert any("2 dictations cut off by sleep" in str(i.text) for i in a.menu().items if i.visible), "the menu counts them"
A.Api(a).history_list(); assert a.slept_count == 0  # History opened: the count goes
a.locked = False
# the Mac sleeping while the microphone is still closing after a stop: that dictation types nothing more either
FakeEngine.delay, FakeRec.slow_stop = 0.6, 0.5
fresh(); stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the microphone to stop"); typed_before = len(typed); a.on_sleep()
stopping.join(); wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
FakeEngine.delay, FakeRec.slow_stop, a.locked = 0.0, 0.0, False
assert len(typed) == typed_before, typed[typed_before:]
# ... nor does an older one still finishing while a newer one's microphone closes (sleep doesn't wait for it)
FakeEngine.delay, FakeRec.slow_stop = 0.4, 1.0
fresh(); a.stop(); a.start()                       # the older: its last pass types in 0.4 s; the newer records
stopping = threading.Thread(target=a.stop); stopping.start()
wait_until(lambda: not a.recorder.active, what="the newer microphone to stop"); typed_before = len(typed); a.on_sleep()
stopping.join(); wait_until(settled, what="both to end"); nothing_more_for(0.3)
FakeEngine.delay, FakeRec.slow_stop, a.locked = 0.0, 0.0, False
assert len(typed) == typed_before, typed[typed_before:]
# ... the Mac sleeping while the microphone opens: no dictation after all
FakeRec.on_start = a.on_sleep
sent.clear(); a.start(); FakeRec.on_start, a.locked = None, False
assert not a.recorder.active and a.live is None and ("hud", ("listening", "")) not in sent, sent
# ... "end" typing: a stop whose microphone still closes as the Mac sleeps never pastes, even if unlocked before its words
a.cfg["dictation"]["typing"] = "end"; FakeEngine.delay, FakeRec.slow_stop = 0.3, 0.5
fresh(); stopping = threading.Thread(target=a.stop); stopping.start(); seen = {id(e) for e in a.history}; at = len(pill())
wait_until(lambda: not a.recorder.active, what="the microphone to stop"); typed_before = len(typed)
a.on_sleep(); a.locked = False                         # unlocked again at once
stopping.join(); wait_until(lambda: settled() and marked(seen), what="its end")
FakeEngine.delay, FakeRec.slow_stop = 0.0, 0.0; a.cfg["dictation"]["typing"] = "instant"
assert len(typed) == typed_before and not notices(at), (typed[typed_before:], pill()[at:])
# the Mac sleeping while a stopped live dictation is still finishing: it ends there, with no message after
FakeEngine.capped, FakeEngine.delay = True, 0.6
fresh(); a.stop(); time.sleep(0.1); at = len(sent); a.on_sleep()
wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
assert not [e for e in sent[at:] if A.CAPPED in str(e)] and pill()[-1] == ("ended", ""), sent[at:]  # and its pill goes
a.locked, FakeEngine.capped, FakeEngine.delay = False, False, 0.0
# ... and a pass that fails once sleep cancelled it says nothing either
FakeEngine.fails, FakeEngine.delay = True, 0.6
fresh(); a.stop(); time.sleep(0.1); at = len(sent); a.on_sleep()
wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
assert not [e for e in sent[at:] if "Transcribing failed" in str(e)], sent[at:]
a.locked, FakeEngine.fails, FakeEngine.delay = False, False, 0.0
# the Mac sleeping while an older live dictation finishes and a newer one waits to be transcribed: the newer
# one's pill isn't ended for the older one's sake: its transcribing comes first, then its own message (not
# pasted, the Mac slept)
FakeEngine.delay = 0.8
fresh(); a.stop(); a.cfg["dictation"]["typing"] = "end"; time.sleep(0.1)
a.start(); seen = {id(e) for e in a.history}; a.stop(); at = len(pill()); a.on_sleep()  # the newer queued behind
wait_until(lambda: settled() and marked(seen), what="both to end"); FakeEngine.delay = 0.0
assert pill()[at] == ("transcribing", "") and pill()[-1] == ("ended", "") and not notices(at), pill()[at:]
a.locked = False; a.cfg["dictation"]["typing"] = "instant"
# ... a stop that lands while sleep is under way (before its cancel) never pastes either, also after a quick unlock
a.cfg["dictation"]["typing"] = "end"; fresh(); typed_before = len(typed); seen = {id(e) for e in a.history}; at = len(pill())
real_reader_stop = a.reader.stop
a.reader.stop = lambda: (real_reader_stop(), a.stop())  # on_sleep stops reading aloud first: the key-up lands then
a.on_sleep(); a.reader.stop, a.locked = real_reader_stop, False
wait_until(lambda: settled() and marked(seen), what="its end")
assert len(typed) == typed_before and not notices(at), (typed[typed_before:], pill()[at:])
# ... nor does sleep and an unlock both while the microphone opens start a dictation
FakeRec.on_start = lambda: (a.on_sleep(), setattr(a, "locked", False))
sent.clear(); a.start(); FakeRec.on_start = None
assert not a.recorder.active and a.live is None and ("hud", ("listening", "")) not in sent, sent
a.cfg["dictation"]["typing"] = "instant"
# ... a live one stopped while sleep is under way, before it could cancel it (it had no session to cancel yet): nothing
# typed, its recording kept once
FakeEngine.delay = 0.3; fresh(); typed_before = len(typed); seen = {id(e) for e in a.history}
a.locked = True; a.stop()                              # on_sleep's first step done, its cancel still to come
wait_until(settled, what="the live session to end"); nothing_more_for(0.4); a.locked, FakeEngine.delay = False, 0.0
new = [e for e in a.history if id(e) not in seen]
assert len(typed) == typed_before and len(new) == 1 and new[0]["text"] == A.UNTRANSCRIBED, (typed[typed_before:], new)
# ... and sleep landing just after the microphone opened, before the start's own check: the start gives up, and
# nothing claims a recording is in History
real_is_locked = a.is_locked
def sleep_now():
    sleeper = threading.Thread(target=a.on_sleep); sleeper.start()  # waits for the lock the start holds
    wait_until(lambda: a.locked, what="sleep to begin"); sleeps.append(sleeper)
    return real_is_locked()
sleeps = []; a.is_locked = sleep_now
sent.clear(); a.start(); a.is_locked = real_is_locked; sleeps[0].join(); a.locked = False
assert not a.recorder.active and not [v for k, v in sent if k == "hud" and v[0] == "notice"], sent
# ... a silent recording that sleep stops: nothing kept, nothing marked, no notice — the pill just goes
a.cfg["dictation"]["typing"] = "end"; real_audio, a.recorder.audio = a.recorder.audio, np.zeros(int(1.5 * 16000), np.float32)
fresh(); seen = {id(e) for e in a.history}; at = len(pill()); a.slept_count = 0
a.on_sleep(); wait_until(settled, what="sleep to end it"); a.locked, a.recorder.audio = False, real_audio
assert pill()[-1] == ("hide", "") and not notices(at) and not marked(seen) and a.slept_count == 0, pill()[at:]
# ... with History switched off, or its write failing (a full disk): kept in memory ("Not saved"), marked there
real_add = a.store.add
def full_disk(*args, **kw): raise OSError("No space left on device")
for add in ((lambda *args, **kw: None), full_disk):  # History off: add() keeps nothing; a full disk: it fails
    a.store.add = add; fresh(); seen = {id(e) for e in a.history}; at = len(pill())
    a.on_sleep(); wait_until(settled, what="sleep to end it"); a.locked = False
    assert not notices(at) and [e for e in marked(seen) if e.get("mem")], (pill()[at:], list(a.history)[-1])
    assert a.memory_entries()[0].get("note") == A.SLEPT_NOTE, a.memory_entries()[:1]  # History's "Not saved" row shows it
a.store.add = real_add
a.cfg["dictation"]["typing"] = "instant"
# after waking, a lock flag macOS has not cleared yet (the unlock notice came first) doesn't stop a dictation from
# the menu: the microphone opening asks again
real_screen = osd.screen_locked
a.locked, a.recheck_lock, osd.screen_locked = True, True, (lambda: False)
sent.clear(); a.toggle(); osd.screen_locked = real_screen
assert a.recorder.active and ("hud", ("listening", "")) in sent, sent
a.cancel()
a.engine = real_engine
print("dictation sleep: ok")
a.server.stop()
