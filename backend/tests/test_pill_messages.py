#!/usr/bin/env python3
"""The pill's messages with "When you stop" dictations under way, with a fake engine and microphone (typing, paste and
clipboard stood in for): in the hint row while recording, a notice as you stop, "ended" when a dictation's work ends
in a message, an older dictation never drawing over a newer one, stop reasons, refusals.
(Live typing, failures and the rest: test_pill_messages_live.py; the pill's level, Esc: test_dictation_pill.py.)

  python3 backend/tests/test_pill_messages.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import shutil, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import nothing_more_for, realtime, wait_until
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
    def stop(self):
        self.active = False
        return self.audio
    def take_level(self): return 0.5
    def seconds(self): return self.length
    def health(self): return (True, "") if FakeRec.healthy else (False, "unplugged")
    def position(self): return 0
    def snapshot(self): return np.zeros(0, np.float32)

a = A.App(); a.recorder = FakeRec()
a.cfg["audio"]["vad"] = False
levels = lambda: [v for k, v in sent if k == "level"]

def fresh(length=0.0):
    """A new dictation of `length` seconds so far."""
    if a.recorder.active:
        a.cancel()
    sent.clear(); a.recorder.length = length
    a.start(); assert a.recorder.active

pill = lambda: [v for k, v in sent if k == "hud"]
a.cfg["dictation"]["typing"] = "end"  # "When you stop", unless a check says otherwise
# Messages with dictations under way, through a fake engine and microphone (the recording has "speech": noise
# above the silence gate). The rules: a message while recording goes to the hint row (not read out: the
# microphone would hear it) and becomes a notice as you stop; work that ends in a message says "ended" first, and the
# host keeps it up over the work lines behind it (transcribing, done: test_pill_level's HUD.defers); an older
# dictation never draws over a newer one's listening pill.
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
# the dictations above left their live sessions queued (no worker then): let them finish first
wait_until(lambda: not a.running and a.jobs.empty() and not a.pending, what="the earlier sessions to finish")
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
OWN = "The microphone is unplugged — check System Settings → Sound → Input"  # the recording's own reason (a
# switch alone is about now: its hint row and the pill's microphone label, not the stop's notice — test_pill_earlier)
real_max = a.cfg["audio"]["max_seconds"]
settled = lambda: not a.pending and not a.running and a.jobs.empty()
def unplug():
    FakeRec.healthy = False
    wait_until(lambda: ("note", OWN) in sent, what="the switch, then the warning, in the hint row")
    FakeRec.healthy = True
def dictate(capped=False, unplugged=False, moved=False):
    """One dictation in "end" typing: start, (the microphone unplugged), stop; -> the pill lines from the stop."""
    FakeEngine.capped = capped
    front[0] = "Notes"; fresh()
    if unplugged:
        unplug()
        assert not [v for v in pill() if v[0] == "notice"], pill()  # the listening pill stayed
    if moved:
        front[0] = "Mail"  # you went to another app before it was pasted
    at = len(pill()); a.stop()
    wait_until(lambda: settled() and pill()[-1][0] not in ("transcribing", "loading"), what="its end")
    return pill()[at:]
assert dictate()[-1] == ("done", "Some words")
ended = dictate(unplugged=True)  # said while recording: a notice as you stop (read out now), its words after
assert ended[0] == ("notice", OWN) and ended[-1] == ("done", "Some words"), ended
# the menu keeps it 30 s from the stop, as the pill shows it then, however long ago it was given
front[0] = "Notes"; fresh(); unplug(); a.notice = (a.notice[0], a.notice[1] - 40)  # given 40 s ago
a.stop(); wait_until(settled, what="its end")
assert a.status_text() == OWN, a.status_text()
ended = dictate(capped=True)
assert ("notice", A.CAPPED) in ended and ended[-1] == ("done", "Some words"), ended
ended = dictate(moved=True)  # its work ends in a message: "ended" first (nothing comes back after it)
assert ended[-2] == ("ended", "") and ended[-1][0] == "notice" and ended[-1][1].startswith("Not pasted"), ended
# a recording that was silent: the message given while it ran says why, not "Didn't catch anything" over it
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
ended = dictate(unplugged=True)
assert ended == [("notice", OWN)], ended
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
# ... and one that passes the silence gate but holds no words: the message still says why, nothing over it
FakeEngine.words = ""
ended = dictate(unplugged=True)
FakeEngine.words = "Some words"
assert ended[0] == ("notice", OWN) and ("notice", "Didn't catch anything") not in ended, ended
assert a.status_text() == OWN, a.status_text()
# a refusal about now (read aloud while dictating) is in the hint row, and not again at the stop
fresh(); at = len(sent); a.read_text("Some page text")
assert ("note", "Stop dictating first, then read aloud") in sent[at:], sent[at:]
at = len(pill()); a.stop(); wait_until(settled, what="its end")
assert ("notice", "Stop dictating first, then read aloud") not in pill()[at:], pill()[at:]
# a message while Settings → Speech records a voice sample: the menu only, and not at the next dictation's stop
a.recording_voice = True; a.recorder.start(); sent.clear()
a.notify("Finish recording the voice sample first")
a.recorder.active = False; a.recording_voice = False
assert not [e for e in sent if e[0] in ("note", "hud", "announce")], sent
assert ("notice", "Finish recording the voice sample first") not in dictate()
# an older dictation's words don't cover a newer one that is stopped and still being transcribed
FakeEngine.delay = 0.6
front[0] = "Notes"; fresh(); a.stop(); a.start(); at = len(pill()); a.stop()  # the second waits behind the first
wait_until(lambda: settled() and pill()[-1][0] == "done", what="both to end"); FakeEngine.delay = 0.0
assert [v[0] for v in pill()[at:]].count("done") == 1, pill()[at:]
# an older dictation finishing while the next one records: nothing over the listening pill, its message in the
# hint row only — not said again as the newer one stops (that one's notice is its own)
FakeEngine.delay = 0.6
front[0] = "Notes"; fresh(); a.stop()                    # the first: transcribed slowly
front[0] = "Mail"; a.start(); at = len(pill())           # the second, in Mail: the first won't paste
wait_until(lambda: [t for k, t in sent if k == "note" and t.startswith("Not pasted")] and not a.pending, what="the first's end")
assert pill()[at:] == [], pill()[at:]  # the listening pill stayed as it was
FakeEngine.delay = 0.0; at = len(pill()); a.stop()
wait_until(lambda: settled() and pill()[-1][0] == "done", what="the second's end")
assert not [v for v in pill()[at:] if v[0] == "notice"], pill()[at:]
# the same with a job still waiting in the queue: it starts while the newer one records, and says nothing
FakeEngine.delay = 0.6
front[0] = "Notes"; fresh(); a.stop(); a.start(); a.stop()  # two: the second waits behind the first
a.start(); at = len(pill())                                  # the newer one records meanwhile
wait_until(lambda: not a.pending, what="both queued jobs to end")
assert pill()[at:] == [], pill()[at:]
FakeEngine.delay = 0.0; a.stop(); wait_until(settled, what="the newer one to end")
a.engine, a.recorder.audio = real_engine, np.zeros(int(1.5 * 16000), np.float32)
assert "Some words" in "".join(t for t in typed if isinstance(t, str)), typed  # it all went to the stand-ins
print("pill messages: ok")
a.server.stop()
