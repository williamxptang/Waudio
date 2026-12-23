#!/usr/bin/env python3
"""The pill's messages with live-typing dictations under way, and its failures, cancel and reading aloud, with a fake
engine and microphone (typing, paste and clipboard stood in for): an older live session never drawing over a newer one,
a silent or empty live dictation, the token budget, the model failing while you speak, a Return only, a cancel, the
microphone or Accessibility failing to start. ("When you stop" dictations: test_pill_messages.py.)

  python3 backend/tests/test_pill_messages_live.py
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
# live typing: an older live session finishing while the next one records doesn't draw its words either
a.cfg["dictation"]["typing"] = "instant"; FakeEngine.delay = 0.6
fresh(); time.sleep(0.2); a.stop(); a.start(); at = len(pill())
wait_until(lambda: len(a.running) == 1, what="the first live session to end")
assert not [v for v in pill()[at:] if v[0] in ("live", "transcribing", "done")], pill()[at:]
FakeEngine.delay = 0.0; a.stop(); wait_until(settled, what="the second to end")
# ... nor while Settings → Speech records a voice sample (not a dictation: no newer number)
FakeEngine.delay = 0.6
fresh(); time.sleep(0.2); a.stop(); a.recording_voice = True; at = len(pill())
wait_until(lambda: not a.running, what="the live session to end")
a.recording_voice = False; FakeEngine.delay = 0.0
assert not [v for v in pill()[at:] if v[0] == "live"], pill()[at:]
wait_until(settled, what="nothing left")
# live typing, a silent recording: the message given while it ran says why, and nothing comes after it
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
fresh(); unplug(); at = len(pill()); a.stop()
wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
assert ("notice", OWN) in pill()[at:] and not [v for v in pill()[at:] if v[1] == "Didn't catch anything"], pill()[at:]
assert pill()[-1] in (("ended", ""), ("notice", OWN)), pill()[at:]  # its work over: nothing waits behind
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
# ... nor over a reading aloud started while it finishes
FakeEngine.delay = 0.6
fresh(); time.sleep(0.2); a.stop(); a.reader.active = True; at = len(pill())
wait_until(lambda: not a.running, what="the live session to end")
a.reader.active = False; FakeEngine.delay = 0.0
assert not [v for v in pill()[at:] if v[0] == "live"], pill()[at:]
wait_until(settled, what="nothing left")
# a message that comes just as the microphone starts (an older dictation's) is this recording's: a notice at stop
FakeRec.on_start = lambda: a.notify("Not pasted: you moved to another app or field — the text is in History")
fresh(); FakeRec.on_start = None
assert a.status_text().startswith("Not pasted"), a.status_text()  # the menu keeps it too
listening_at = max(i for i, e in enumerate(sent) if e == ("hud", ("listening", "")))  # and the hint row after the
assert [e for e in sent[listening_at:] if e[0] == "note" and e[1].startswith("Not pasted")], sent[-6:]  # listening pill
at = len(pill()); a.stop()
wait_until(settled, what="its end")
assert ("notice", "Not pasted: you moved to another app or field — the text is in History") in pill()[at:], pill()[at:]
last_notice = lambda lines: ([v[1] for v in lines if v[0] == "notice"] or [None])[-1]  # what the pill ends on saying
# ... also when the session ends first (unmuting the other apps takes a while): its empty result says nothing
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
real_muted = osd.output_muted
osd.output_muted = lambda m=None: (time.sleep(0.4), False)[1] if m is False else False
a.muted_others = True
fresh(); unplug(); at = len(pill()); a.stop()
wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
osd.output_muted = real_muted; a.muted_others = False
assert last_notice(pill()[at:]) == OWN and ("notice", "Didn't catch anything") not in pill()[at:], pill()[at:]
# ... but an outcome the session told first stands (here: it failed), not the older message over it
FakeEngine.fails = True; osd.output_muted = lambda m=None: (time.sleep(0.4), False)[1] if m is False else False
a.muted_others = True; a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
fresh(); unplug(); at = len(pill()); a.stop()
wait_until(settled, what="the live session to end"); nothing_more_for(0.3)
osd.output_muted = real_muted; a.muted_others = False; FakeEngine.fails = False
assert last_notice(pill()[at:]) == "Transcribing failed — Settings → Troubleshoot", pill()[at:]
# the recording limit (live, silent): why it stopped, not "Didn't catch anything" over it
a.recorder.audio = np.zeros(int(1.5 * 16000), np.float32)
a.cfg["audio"]["max_seconds"] = 1
fresh(); at = len(pill())
wait_until(lambda: not a.recorder.active, what="the limit to stop it"); wait_until(settled, what="its end"); nothing_more_for(0.3)
a.cfg["audio"]["max_seconds"] = real_max
assert last_notice(pill()[at:]) == "Stopped at the 1-second recording limit (Settings → Shortcut)" \
    and ("notice", "Didn't catch anything") not in pill()[at:], pill()[at:]
assert a.status_text().startswith("Stopped at the 1-second"), a.status_text()
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
# live typing: a piece that ran to the token budget is told as it ends
FakeEngine.capped = True
fresh(); time.sleep(0.3); at = len(pill()); a.stop()
wait_until(settled, what="the live session to end")
assert ("notice", A.CAPPED) in pill()[at:], pill()[at:]
FakeEngine.capped = False
# live typing: the model failing while you speak: the hint row says so, and as you stop a notice, not a
# "transcribing" pill with nothing behind it
FakeEngine.loaded = False
fresh(); wait_until(lambda: [t for k, t in sent if k == "note" and t.startswith("Transcribing failed")], what="the failure in the hint row")
at = len(pill()); a.stop()
assert pill()[at:] == [("hide", ""), ("notice", "Transcribing failed — Settings → Troubleshoot")], pill()[at:]
FakeEngine.loaded = True; wait_until(settled, what="nothing left")
# ... and a message after the failure (the microphone switched) doesn't replace it at the stop, nor in the menu
FakeEngine.loaded = False
fresh(); wait_until(lambda: [t for k, t in sent if k == "note" and t.startswith("Transcribing failed")], what="the failure in the hint row")
unplug(); assert a.status_text() == "Transcribing failed — Settings → Troubleshoot", a.status_text()
at = len(pill()); a.stop()
assert pill()[at:] == [("hide", ""), ("notice", "Transcribing failed — Settings → Troubleshoot")], pill()[at:]
FakeEngine.loaded = True; wait_until(settled, what="nothing left")
# ... nor does a stop reason (the recording limit), in the pill or the menu
FakeEngine.loaded = False; real_max = a.cfg["audio"]["max_seconds"]; a.cfg["audio"]["max_seconds"] = 1
fresh(); at = len(pill())
wait_until(lambda: not a.recorder.active and pill()[-1][0] == "notice", what="the limit to stop it and say why")  # the
a.cfg["audio"]["max_seconds"] = real_max; FakeEngine.loaded = True  # microphone stops before _stop's lines go out
assert pill()[at:][-2:] == [("hide", ""), ("notice", "Transcribing failed — Settings → Troubleshoot")], pill()[at:]
assert a.status_text() == "Transcribing failed — Settings → Troubleshoot", a.status_text()
wait_until(settled, what="nothing left")
# live typing with only a Return you pressed, no words: an empty result ("Didn't catch anything"), not done "\n"
FakeEngine.words = ""; fresh(); a.user_key("enter")
wait_until(lambda: a.live is not None and a.live.text == "\n", what="the Return in the dictation")
at = len(pill()); a.stop(); wait_until(settled, what="its end"); FakeEngine.words = "Some words"
assert ("notice", A.NOTHING) in pill()[at:] and not [v for v in pill()[at:] if v[0] == "done"], pill()[at:]
# you cancelled it: its messages are not shown again
fresh(); unplug(); esc_at = len(pill()); a.user_key("escape")
wait_until(lambda: not a.recorder.active and settled(), what="Esc to end the live session"); nothing_more_for(0.3)
assert ("hide", "") in pill()[esc_at:] and not [v for v in pill()[esc_at:] if v[0] == "notice"], pill()
a.cfg["dictation"]["typing"] = "end"
assert ("notice", OWN) not in dictate(), "a cancelled dictation's message came back at the next one's end"
# a dictation finishing while reading aloud draws nothing over the sentence being read
FakeEngine.delay = 0.6; fresh(); a.stop(); a.reader.active = True; at = len(pill())
wait_until(settled, what="its end"); a.reader.active, FakeEngine.delay = False, 0.0
assert pill()[at:] == [], pill()[at:]
# while reading aloud the pill keeps its sentence: VoiceOver gets the message instead, once
FakeEngine.delay = 0.6; fresh(); a.stop(); a.reader.active = True; at = len(pill())
a.notify("Copied — press ⌘V to paste")
wait_until(settled, what="its end")
a.reader.active, FakeEngine.delay = False, 0.0
assert sent.count(("announce", "Copied — press ⌘V to paste")) == 1 and ("notice", "Copied — press ⌘V to paste") not in pill()[at:], sent
# failures say so: the transcription, and a microphone that doesn't start
FakeEngine.fails = True
assert dictate()[-2:] == [("ended", ""), ("notice", "Transcribing failed — Settings → Troubleshoot")]
sent.clear(); a.again({"audio": a.recorder.audio})  # Settings → History → Transcribe again
wait_until(lambda: not a.pending and pill(), what="Transcribe again to fail")
assert pill()[-1] == ("notice", "Transcribing failed — Settings → Troubleshoot"), pill()
FakeEngine.fails = False
# Accessibility not working: the dictation doesn't start, and the pill says why
real_ax, A.ax_dead = A.ax_dead, lambda: True
sent.clear(); a.start(); A.ax_dead = real_ax
assert not a.recorder.active and pill()[-1] == ("notice", A.AX_DEAD), pill()
a.mic_lock.acquire(); sent.clear(); a.start(); a.mic_lock.release()  # Troubleshoot's check has the microphone
assert not a.recorder.active and pill()[-1] == ("notice", "Checking the microphone — press again in a second"), pill()
FakeRec.broken = True; sent.clear(); a.start(); FakeRec.broken = False
assert not a.recorder.active and pill()[-1][0] == "notice" and pill()[-1][1].startswith("The microphone didn't start"), pill()
# ... with an older dictation's message arriving while it tried to open: the failure is the one message (said
# once, not cut short by a second), and nothing waits behind it
FakeRec.broken = True; sent.clear()
FakeRec.on_start = lambda: a.notify("Not pasted: you moved to another app or field — the text is in History")
a.start(); FakeRec.broken, FakeRec.on_start = False, None
notices = [v[1] for v in pill() if v[0] == "notice"]
assert len(notices) == 1 and notices[0].startswith("The microphone didn't start"), pill()
assert ("ended", "") in pill() and a.status_text().startswith("The microphone didn't start"), (pill(), a.status_text())
# a live dictation whose pass fails just as you stop: its failure is said — as the stop's own reason, or after it —
# never taken as the stop's reason and then not shown
a.cfg["dictation"]["typing"] = "instant"; real_snapshot = FakeRec.snapshot; FakeRec.snapshot = lambda self: self.audio
a.recorder.audio = np.random.default_rng(1).normal(0, 0.1, int(1.5 * 16000)).astype(np.float32)
failed_said = threading.Event(); real_notify = a.notify
a.notify = lambda text, **kw: (real_notify(text, **kw), text.startswith("Transcribing failed") and failed_said.set())[0]
real_sound, real_unmute = a._sound, a._unmute_others
def sound(kind):  # the worker, its pass just failed: the key is let go now
    if kind == "error" and a._sound is sound:
        a._sound = real_sound
        threading.Thread(target=a.stop).start()
        t0 = time.monotonic()
        while a.live is not None and time.monotonic() - t0 < 0.5:
            time.sleep(0.01)
    return real_sound(kind)
def unmute():  # the stop, its microphone closed: the failure is said meanwhile, if it can be
    a._unmute_others = real_unmute
    failed_said.wait(0.5)
    return real_unmute()
fresh(); wait_until(lambda: a.live is not None and a.live.text == "Some words", what="its words typed")
at = len(pill()); a._sound, a._unmute_others = sound, unmute; FakeEngine.fails = True
wait_until(lambda: not a.recorder.active and settled(), what="it to end"); nothing_more_for(0.4)
FakeEngine.fails, a.notify, a._sound, a._unmute_others, FakeRec.snapshot = False, real_notify, real_sound, real_unmute, real_snapshot
a.cfg["dictation"]["typing"] = "end"
assert [v for v in pill()[at:] if v[0] == "notice" and v[1].startswith("Transcribing failed")], pill()[at:]
a.engine, a.recorder.audio = real_engine, np.zeros(int(1.5 * 16000), np.float32)
assert "Some words" in "".join(t for t in typed if isinstance(t, str)), typed  # it all went to the stand-ins
print("pill messages live: ok")
a.server.stop()
