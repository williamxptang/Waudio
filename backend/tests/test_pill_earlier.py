#!/usr/bin/env python3
"""A message given while a dictation records that is about something else — an older dictation's outcome (not pasted,
it caught nothing), Transcribe again, copying from History — shows in the pill's hint row only: it never stands in
for this recording's own outcome, nor is it said again at the stop. The stop's notice is this recording's own: its
reason (the limit), else "Didn't catch anything" — never combined with anything else. A microphone switch shows on
the pill's microphone label and hint row while recording, not at the stop. A fake engine and microphone; typing,
paste and clipboard stood in for.

  python3 backend/tests/test_pill_earlier.py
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
    on_stop = None  # something else happening while the microphone closes
    def stop(self):
        self.active = False
        if FakeRec.on_stop:
            FakeRec.on_stop()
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
    def transcribe(self, audio, **kw):
        capped, fails = FakeEngine.capped, FakeEngine.fails  # as set when the job began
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
def older():
    """The dictation before this one, as an older dictation whose message comes while this one records (it recorded
    nothing else alongside: its message comes alone)."""
    return a.session - 1
SWITCHED = "Microphone unplugged — switched to Other Mic"
SPEECH = a.recorder.audio                       # noise above the silence gate
real_max = a.cfg["audio"]["max_seconds"]
def unplug():
    FakeRec.healthy = False
    wait_until(lambda: ("note", SWITCHED) in sent, what="the switch in the hint row")
    FakeRec.healthy = True
a.cfg["dictation"]["typing"] = "end"

# the newer one catching nothing still says so: the older one's message given while it recorded is about something
# else — the hint row showed it — so the stop's notice is this recording's own, alone (silent, no words; end and live)
NOT_PASTED = "Not pasted: you moved to another app or field — the text is in History"
notices = lambda lines: [v[1] for v in lines if v[0] == "notice"]
was_audio = a.recorder.audio
for typing, silent in (("end", True), ("end", False), ("instant", False)):
    a.cfg["dictation"]["typing"] = "end"; FakeEngine.delay = 0.6
    front[0] = "Notes"; fresh(); a.stop()                        # the older: transcribed slowly, in "end" typing
    a.cfg["dictation"]["typing"] = typing; front[0] = "Mail"; a.start()  # the newer, in Mail: the older won't paste
    wait_until(lambda: ("note", NOT_PASTED) in sent and a.pending == (typing == "instant"),  # the newer live
               what="the older one's end")                                                  # session counts too
    FakeEngine.delay, FakeEngine.words = 0.0, ""
    if silent:
        a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
    at = len(pill()); a.stop()
    wait_until(lambda: settled() and notices(pill()[at:]), what=f"the newer one's end ({typing}, silent {silent})")
    nothing_more_for(0.3)
    FakeEngine.words = "Some words"; a.recorder.audio = was_audio
    assert notices(pill()[at:]) == [A.NOTHING] and a.status_text() == A.NOTHING, (typing, silent, pill()[at:])
a.cfg["dictation"]["typing"] = "end"
# ... an older one that caught nothing either: the newer one says only its own
FakeEngine.delay, FakeEngine.words = 0.6, ""
front[0] = "Notes"; fresh(); a.stop(); a.start()                 # the older: transcribed slowly, no words
wait_until(lambda: ("note", A.NOTHING) in sent and not a.pending, what="the older one's end")
FakeEngine.delay, FakeEngine.words = 0.0, "Some words"
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
at = len(pill()); a.stop(); wait_until(settled, what="the newer one's end"); nothing_more_for(0.3)
assert notices(pill()[at:]) == [A.NOTHING], pill()[at:]
a.recorder.audio = was_audio
# ... the recording limit after an older message: the limit is this recording's own reason, said alone
a.cfg["audio"]["max_seconds"] = 1
fresh(); a.notify(NOT_PASTED, ends=older()); at = len(pill())
assert ("note", NOT_PASTED) in sent, sent  # (the hint row showed it)
wait_until(lambda: not a.recorder.active and settled() and notices(pill()[at:]), what="the limit to stop it")
nothing_more_for(0.3); a.cfg["audio"]["max_seconds"] = real_max
assert notices(pill()[at:]) == ["Stopped at the 1-second recording limit (Settings → Shortcut)"], pill()[at:]
# ... Transcribe again's messages are about no dictation: the hint row, never the stop's notice
for entry, words, fails, msg in (({"audio": None}, "Some words", False, "That recording is no longer kept — only the newest 3 are, unless Keep recordings is on"),
                                 ({"audio": SPEECH}, "", False, "Transcribed again: nothing heard"),
                                 ({"audio": SPEECH}, "Some words", True, "Transcribing failed — Settings → Troubleshoot")):
    fresh(); FakeEngine.words, FakeEngine.fails = words, fails
    a.again(entry); wait_until(lambda: not a.pending, what="Transcribe again")
    FakeEngine.words, FakeEngine.fails = "Some words", False
    assert ("note", msg) in sent, (msg, sent)
    a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
    at = len(pill()); a.stop(); wait_until(settled, what="its end"); a.recorder.audio = was_audio
    assert notices(pill()[at:]) == [A.NOTHING], (msg, pill()[at:])
# ... a microphone switch: the pill's microphone label and hint row while recording, not the stop's notice
fresh(); unplug(); assert ("mic", "Other Mic") in sent, sent
at = len(pill()); a.stop(); wait_until(settled, what="its end"); nothing_more_for(0.3)
assert not notices(pill()[at:]) and pill()[-1] == ("done", "Some words"), pill()[at:]  # its words pasted, nothing more
# ... an older dictation's message that comes as the microphone opens (before the listening pill): the listening pill's
# hint row still shows it, and the stop's notice is this recording's own
FakeRec.on_start = lambda: a.notify(NOT_PASTED, ends=a.session)
fresh(); FakeRec.on_start = None
assert sent.index(("hud", ("listening", ""))) < max(i for i, v in enumerate(sent) if v == ("note", NOT_PASTED)), sent
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
at = len(pill()); a.stop(); wait_until(settled, what="its end"); a.recorder.audio = was_audio
assert notices(pill()[at:]) == [A.NOTHING], pill()[at:]
# the History page's list of recordings not saved is read safely while a newer dictation lets one go
class LettingGo(dict):  # its recording let go between the check and the read
    def __getitem__(self, key):
        return None if key == "audio" else super().__getitem__(key)
a.history.append(LettingGo(text="words", at="", audio=np.zeros(16000, np.float32), id=None, mem="m999", t=0.0))
rows = a.memory_entries(); a.history.pop()
assert [r for r in rows if r["id"] == "m999" and r["secs"] == 1.0], rows
a.recorder.audio = was_audio
a.engine = real_engine
print("pill earlier: ok")
a.server.stop()
