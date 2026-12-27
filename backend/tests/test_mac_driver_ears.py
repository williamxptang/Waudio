#!/usr/bin/env python3
"""mac-driver's ears (waudio/mac_driver/ears.py) with made-up sound and a stand-in transcribe, time counted by the
samples: half-sentences grow and the end comes after the pause; two sentences that arrive together stay two; an hour
of sound keeps a bounded buffer and silence is never transcribed; a long monologue is cut without losing any; nothing
is heard after stop(); a device that goes away is switched once and said once.

  python3 backend/tests/test_mac_driver_ears.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import logging, sys, threading
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from waits import wait_until
from waudio.mac_driver import ears as E

SR = 16000
random = np.random.default_rng(1)


def quiet(seconds):
    return random.normal(0, 0.0005, int(seconds * SR)).astype(np.float32)


def speech(seconds):
    """Syllables: 0.2 s of tone, 0.08 s of near silence."""
    out = quiet(seconds)
    step, on = int(0.28 * SR), int(0.2 * SR)
    for at in range(0, len(out), step):
        piece = out[at:at + on]
        piece += (0.2 * np.sin(np.arange(len(piece)) / 6)).astype(np.float32)
    return out


calls, heard = [], []


def transcribe(audio, language=None, should_cancel=None, **how):
    """One word for every half second of sound above the noise."""
    loud = np.abs(audio[: len(audio) // 800 * 800].reshape(-1, 800)).max(axis=1) > 0.05
    calls.append(SimpleNamespace(seconds=len(audio) / SR, language=language, cancel=should_cancel, **how))
    words = " ".join(f"w{i}" for i in range(int(loud.sum() * 0.05 / 0.4) + 1))
    return SimpleNamespace(text=words, language="English", raw=f"language English<asr_text>{words}")


def new(on_heard=None, **more):
    calls.clear()
    heard.clear()
    return E.Ears(more.pop("transcribe", transcribe), on_heard or (lambda h: heard.append((ears_clock[0], h))), {}, **more)


ears_clock = [0.0]


def feed(ears, sound, chunk=0.1):
    step = int(chunk * SR)
    for i in range(0, len(sound), step):
        piece = sound[i:i + step]
        ears_clock[0] += len(piece) / SR
        ears.hear(piece, ears_clock[0])


# half-sentences grow; the end comes about PAUSE_S after the last word; said_at is when that word was spoken
ears = new(rollback=lambda raw, tokens: "PRE")
ears_clock[0] = 0.0
feed(ears, np.concatenate([quiet(2.0), speech(2.8), quiet(2.0)]))
last_word = 2.0 + 2.8
parts, finals = [h for _, h in heard if not h.done], [(t, h) for t, h in heard if h.done]
assert len(parts) >= 3 and all(len(a.text) < len(b.text) and b.text.startswith(a.text) for a, b in zip(parts, parts[1:])), parts
assert all(b.text.startswith(b.stable) for b in parts) and parts[-1].stable, parts
assert len(finals) == 1 and finals[0][1].turn == 1 and {h.turn for h in parts} == {1}, finals
at, final = finals[0]
assert last_word + 0.4 < at < last_word + 0.9 and abs(final.said_at - last_word) < 0.2, (at, final.said_at)
assert all(c.seconds < last_word - 2.0 + E.IDLE_S + 0.7 for c in calls), "more than the sentence and a little before it"
assert any(getattr(c, "prefix", "") == "PRE" for c in calls[:-1]) and not hasattr(calls[0], "prefix"), "prefix rollback"
assert calls[-1].draft.startswith("language English<asr_text>") and not hasattr(calls[-1], "prefix"), "the last pass"
assert all(c.language == (None if c.seconds < 1 else "English") for c in calls[1:-1]) and calls[-2].language, "settled by its first second"
assert calls[-1].language is None, "the whole sentence says again which language it is in"

# two sentences that came in together (the model was loading) stay two
ears = new()
together = np.concatenate([quiet(1), speech(1.5), quiet(1), speech(1.5), quiet(1)])
ears.hear(together, len(together) / SR)
assert [(h.turn, h.done) for _, h in heard] == [(1, True), (2, True)], heard
assert abs(heard[0][1].said_at - 2.5) < 0.2 and abs(heard[1][1].said_at - 5.0) < 0.2, [h.said_at for _, h in heard]

# an hour, through the recorder as the microphone delivers it: what is held stays small; silence is never transcribed
def hour(sound, halves):
    """-> the most samples the ears held after any second of it."""
    most = 0
    starts = range(0, len(sound), SR)
    assert halves and starts
    for _ in range(halves):
        for i in starts:
            for j in range(i, min(i + SR, len(sound)), 1600):
                mic._callback(sound[j:j + 1600].reshape(-1, 1), 1600, None, None)
            piece, _ = mic.take()
            ears_clock[0] += len(piece) / SR
            ears.hear(piece, ears_clock[0])
            most = max(most, ears.n)
            assert not mic.chunks
    return most


mic = E.Mic()
ears = new(mic=mic)
most = hour(quiet(60), 30)
assert not calls and most <= E.IDLE_S * SR and ears.turn == 0, (len(calls), most)
most = hour(np.concatenate([speech(5), quiet(1)] * 10), 30)
assert ears.turn == 300 and sum(h.done for _, h in heard) == 300, (ears.turn, sum(h.done for _, h in heard))
assert most < 7 * SR and ears.n <= E.IDLE_S * SR and max(c.seconds for c in calls) < 7, (most, ears.n)

# the most speech the settings can ask for still starts a sentence: the idle window grows with it
ears = new()
ears.settings = {"min_speech_s": 1.0}
feed(ears, np.concatenate([quiet(1), speech(3), quiet(1.5)]))
assert [h.turn for _, h in heard if h.done] == [1], heard


# a model that keeps failing is logged and said once, and again after it has worked in between
def failing(audio, **how):
    if broken:
        raise RuntimeError("no model")
    return transcribe(audio, **how)


logged, said, broken = [], [], [True]
handler = logging.Handler()
handler.emit = lambda record: logged.append(record.getMessage())
logging.getLogger("waudio").addHandler(handler)
ears = new(transcribe=failing, say=said.append)
feed(ears, np.concatenate([quiet(1), speech(3)]))
assert logged == ["mac-driver: transcribing failed"] and said == [E.FAILED], (logged, said)
broken.clear()
feed(ears, speech(1))
broken.append(True)
feed(ears, speech(2))
assert len(logged) == 2 and said == [E.FAILED] * 2, (logged, said)
logging.getLogger("waudio").removeHandler(handler)

# a monologue with no pause is cut at a quiet place, and the rest is the next sentence
ears = new()
feed(ears, np.concatenate([quiet(1), speech(60), quiet(2)]), chunk=1.0)
ended = [h for _, h in heard if h.done]
assert [h.turn for h in ended] == [1, 2, 3] or [h.turn for h in ended] == [1, 2, 3, 4], ended
assert max(c.seconds for c in calls) <= E.MAX_SENTENCE_S + 0.2, max(c.seconds for c in calls)
assert abs(ended[-1].said_at - 61.0 - (ears_clock[0] - 63.0)) < 0.3, "the end of the monologue was lost"

# stop() while a pass is under way: nothing is heard, the pass is told to stop, later sound is ignored
def stopping(audio, **how):
    ears.stop()
    assert how["should_cancel"]()
    return transcribe(audio, **how)


ears = new(transcribe=stopping)
feed(ears, np.concatenate([quiet(1), speech(2), quiet(1)]))
assert not heard and len(calls) == 1, (heard, len(calls))


# a device that goes away: switched once, said once; said again only after it has worked in between
class Mic:
    def __init__(self):
        self.bad, self.got_audio, self.zero_since, self.active, self.device = "", False, None, False, "Mic A"
        self.switches, self.fail, self.queue = 0, False, []

    def start(self): self.active = True
    def stop(self): self.active = False
    def health(self): return not self.bad, self.bad
    def take(self): return self.queue.pop(0) if self.queue else (np.zeros(0, np.float32), 0.0)
    def take_level(self): return 0.5

    def switch(self):
        self.switches += 1
        if self.fail:
            raise RuntimeError("no input")
        return "Mic B"


said, lost, mic = [], [], Mic()
ears = new(mic=mic, say=said.append, lost=lost.append)
mic.bad = "stalled"
for _ in range(5):
    ears._watch()
assert mic.switches == 1 and ears.device == "Mic B", (mic.switches, ears.device)
assert said == ["Microphone stalled — switched to Mic B",
                "The microphone is stalled — check System Settings → Sound → Input"], said
mic.bad, mic.got_audio = "", True
ears._watch()
mic.bad, mic.fail = "silent", True
ears._watch()
assert mic.switches == 2 and lost == ["Microphone silent and no other input"], (said, lost)

# on its own thread: it takes the microphone's sound, and stop() closes the microphone
mic = Mic()
got = threading.Event()
ears = new(on_heard=lambda h: h.done and got.set(), mic=mic)
sound = np.concatenate([quiet(0.5), speech(1), quiet(1)])
mic.queue.append((sound, len(sound) / SR))
ears.start()
assert got.wait(5) and ears.device == "Mic A" and ears.level() == 0.5
ears.stop()
assert not mic.active

# stop() while a device switch is slow returns at once; the switch then closes what it opened and says nothing
class SlowMic(Mic):
    def __init__(self):
        super().__init__()
        self.switching, self.go = threading.Event(), threading.Event()

    def switch(self):
        self.switching.set()
        self.go.wait(20)
        return "Mic B"


said, mic = [], SlowMic()
ears = new(mic=mic, say=said.append)
mic.active, mic.bad = True, "stalled"
watching = threading.Thread(target=ears._watch, daemon=True)
watching.start()
assert mic.switching.wait(5)
stopping = threading.Thread(target=ears.stop, daemon=True)
stopping.start()
stopping.join(5)
assert not stopping.is_alive() and watching.is_alive(), "stop() waited for the switch"
mic.go.set()
watching.join(5)
assert not mic.active and not said, (mic.active, said)

# the recorder under it holds KEEP_S of sound at most while nothing is taken (a slow pass), and nothing once taken
held = E.Mic()
block = np.full((1600, 1), 0.1, np.float32)
for _ in range(6000):  # ten minutes
    held._callback(block, 1600, None, None)
assert sum(map(len, held.chunks)) <= E.KEEP_S * SR
sound, at = held.take()
assert E.KEEP_S * SR - 1600 <= len(sound) <= E.KEEP_S * SR and at == held.last_audio and not held.chunks

print("mac-driver ears: ok")
