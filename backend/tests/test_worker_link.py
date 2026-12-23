#!/usr/bin/env python3
"""Model workers across a slow link (backend/waudio/worker): the real Engine, RemoteRunner, RemoteTts
and RemoteOcr talk to the worker's own handlers (Asr, Tts, Ocr, models stood in for) through
delay_link.py, a stand-in for the internet: 80 ms round trip, ±20 ms jitter, and 1 % of pieces lost and sent again
(every 100th piece each way waits 150 ms more; a measurement here meets at most one each way, or none, and
its time bound allows for one each way). Over such a link a dictation stopped by the repeat-loop check costs no round trips while it runs (the
engine sends one message, the call); streamed speech
keeps ahead of playback; a dictation cancelled (Esc) stops within one round trip, and the engine drops what came
back; a stop takes effect within one round trip and nothing plays after it (a stop
before the first chunk too); a page crosses as lossless PNG, a fraction of its raw size, with its size and
time in the log; a page reading stops mid-page when the engine's side of it fails; a dictation's text so far
comes back while it is made, when asked for.

  python3 backend/tests/test_worker_link.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import hashlib, json, logging, os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import realtime, wait_until
import numpy as np
from waudio.worker.__main__ import Asr, Ocr, Tts
from waudio.worker.client import WorkerError

HERE = Path(__file__).resolve()
RATE = 24000
ONE_WAY_S = 0.04
RTT_S = 2 * ONE_WAY_S
JITTER_S = 0.02  # each piece's delay varies by up to this much (plan 5's target: 80 ms round trip, ±20 ms); the
# bounds below already held ±10 ms, so each adds the 20 ms more a round trip can take now
STALL_S = 0.15  # a lost piece sent again
STALLS_S = 2 * STALL_S  # at most one each way in a measurement
BUSY_S = 0.5  # room for a busy Mac in a time bound: the message counts check the protocol itself, these its timing
DIRECT = ([sys.executable, str(HERE), "--worker"], {})


def link(*extra):
    """A worker command through the stand-in internet: delay, jitter, every 100th piece lost and sent again."""
    return ([sys.executable, str(HERE.parent / "delay_link.py"), "--delay-ms", str(ONE_WAY_S * 1000), "--jitter-ms", str(JITTER_S * 1000),
             "--stall-every", "100", "--stall-ms", str(STALL_S * 1000), *extra, "--", sys.executable, str(HERE), "--worker"], {})


class LateLoopRunner:
    """A dictation model that says 200 different words and then repeats one, checking should_stop every 8
    words as the MLX runner does (engine/models/mlx_audio.py CHECK_EVERY), up to max_tokens words."""
    def transcribe(self, audio, language, max_tokens, context, should_stop, prefix="", strict=False, draft=""):
        words = []
        for i in range(min(max_tokens, 2000)):
            time.sleep(0.002)  # a token's time
            words.append(f"w{i}" if i < 200 else "again")
            if (i + 1) % 8 == 0 and should_stop(" ".join(words)):
                break
        text = " ".join(words)
        return "English", text, prefix + text

    def rollback(self, raw, tokens=5):
        return raw


class LinkAsr(Asr):
    def __init__(self, start):
        self.runner, self.info = LateLoopRunner(), {}


class SteadyVoice:
    """A voice model that makes 0.2 s of sound every 0.08 s (faster than it plays), 20 chunks, or without
    end for the text "endless" (every 0.05 s)."""
    sample_rate, is_breeze = RATE, True

    def speak(self, text, should_stop=lambda: False, voice=None, persona_text=None, on_chunk=None, speed=1.0):
        endless = text == "endless"
        made = []
        for i in range(10_000 if endless else 20):
            time.sleep(0.05 if endless else 0.08)
            if should_stop():
                break
            chunk = np.full(RATE // 5, 0.01 * (i % 50), np.float32)
            if on_chunk:
                on_chunk(chunk)
            else:
                made.append(chunk)
        return np.concatenate(made) if made else np.zeros(0, np.float32)


class LinkTts(Tts):
    def __init__(self, start):
        import waudio.engine.tts  # noqa: F401  as the real handler does at start (TtsEngine), not in its first call
        self.engine = SteadyVoice()
        self.info = {"sample_rate": RATE, "is_breeze": True}


class FingerprintReader:
    """A page reader that says exactly what page it got."""
    info = {}

    def read(self, page, progress=lambda info: None, route=None):
        progress({"block": 1, "of": 1})
        return {"sha": hashlib.sha256(page.tobytes()).hexdigest(), "shape": list(page.shape), "dtype": str(page.dtype)}


class SlowReader:
    """A page reader taking 0.1 s a block, 30 blocks."""
    info = {}

    def read(self, page, progress=lambda info: None, route=None):
        for b in range(1, 31):
            time.sleep(0.1)
            progress({"block": b, "of": 30})
        return {"blocks": 30}


class LinkOcr(Ocr):
    def __init__(self, start):
        self.reader = SlowReader() if start.get("setup") == "slow" else FingerprintReader()
        self.info = {"pid": os.getpid()}


def a_dictation_stopped_by_the_loop_check_costs_no_round_trips():
    """The loop check runs beside the model: across the link the dictation takes about as long as next
    to it (asking the engine every 8 words would add ~25 round trips, ~2 s)."""
    from waudio.engine import Engine, models
    from waudio.worker.remote import RemoteRunner
    cmds = {"near": (DIRECT, False), "far": (link(), True)}
    real = models.load
    models.load = lambda name, model: RemoteRunner(name, model, cmd=cmds[model][0], over_network=cmds[model][1])
    try:
        took = {}
        for where in ("near", "far"):
            e = Engine({"model": where, "backend": "fake", "hotwords": [], "language": "auto", "script": "as_is"})
            e.load()
            times = []
            for _ in range(2):  # the better of two: a moment the Mac is busy elsewhere says nothing about the link
                before = dict(e.runner.worker.sent)
                t = time.monotonic()
                r = e.transcribe(np.zeros(16000 * 12, np.float32))  # 12 s: a budget of 228 words, past the loop at 200
                times.append(time.monotonic() - t)
                assert r.cut and r.text.endswith("w199 again") and "again again" not in r.text, r.text[-40:]  # stopped at the loop, then cut
                said = {op: n - before.get(op, 0) for op, n in e.runner.worker.sent.items() if n != before.get(op, 0)}
                assert said == {"call": 1}, said  # the engine says nothing more while 208 words are made: no round trip per word
            took[where] = min(times)
            e.unload()
        if realtime("a dictation's time across the link"):
            extra = took["far"] - took["near"]
            # one round trip and jitter, a lost piece each way, room for a busy Mac (a round trip per 8 words: +2.7 s)
            assert extra < RTT_S + 0.07 + JITTER_S + STALLS_S + BUSY_S, (took, extra)
    finally:
        models.load = real


def streamed_speech_keeps_ahead_of_playback_across_the_link():
    from waudio.worker.remote import RemoteTts
    t = RemoteTts({"model": "breeze", "speed": 1.0}, cmd=link(), over_network=True)
    try:
        t.load()
        arrivals = []
        before = dict(t.worker.sent)
        start = time.monotonic()
        rest = t.speak("twenty chunks", on_chunk=lambda a: arrivals.append((time.monotonic() - start, a)))
        assert len(rest) == 0 and len(arrivals) == 20, len(arrivals)
        said = {op: n - before.get(op, 0) for op, n in t.worker.sent.items() if n != before.get(op, 0)}
        assert said == {"call": 1}, said  # nothing back per chunk: the worker never waits on the engine
        assert all(a.dtype == np.float32 and len(a) == RATE // 5 for _, a in arrivals)
        assert np.allclose(arrivals[3][1], 0.03, atol=1 / 32767)  # 16-bit on the way: as good as the speaker gets
        if realtime("streamed speech's timing across the link"):
            first = arrivals[0][0]
            assert first < 0.08 + 2 * RTT_S + 0.1 + 2 * JITTER_S + STALLS_S + BUSY_S, first  # the model's first chunk, plus the way there and back
            late = [(k, round(at - (first + k * 0.2), 3)) for k, (at, _) in enumerate(arrivals) if at > first + k * 0.2 + 0.05 + STALLS_S + BUSY_S]
            assert not late, late  # each chunk is there before the one in front of it has played out
    finally:
        t.unload()


def a_stop_takes_effect_within_one_round_trip_and_nothing_plays_after_it():
    from waudio.worker.remote import RemoteTts
    t = RemoteTts({"model": "breeze", "speed": 1.0}, cmd=link(), over_network=True)
    try:
        t.load()
        heard, stopped_at = [], []
        def on_chunk(a):
            heard.append(time.monotonic())
            if len(heard) == 3:
                stopped_at.append(time.monotonic())
        should_stop = lambda: bool(stopped_at)
        rest = t.speak("endless", should_stop=should_stop, on_chunk=on_chunk)
        ended = time.monotonic()
        assert len(rest) == 0 and len(heard) == 3, len(heard)  # whatever was on its way is not played
        if realtime("a stop's delay across the link"):
            took = ended - stopped_at[0]
            assert took < RTT_S + 0.05 + 0.15 + JITTER_S + STALLS_S + BUSY_S, took  # the stop there, the model's step, its answer back
        assert t.loaded  # stopping a piece keeps the voice loaded for the next one
        before = time.monotonic()
        assert len(t.speak("endless", should_stop=lambda: True, on_chunk=heard.append)) == 0 and len(heard) == 3  # stopped before its first chunk
        if realtime("a stop before the first chunk"):
            assert time.monotonic() - before < RTT_S + 0.05 + 0.15 + JITTER_S + STALLS_S + BUSY_S, time.monotonic() - before
        assert len(t.speak("twenty chunks")) == 20 * RATE // 5
    finally:
        t.unload()


def a_page_crosses_as_lossless_png_a_fraction_of_its_size():
    from waudio.worker.remote import RemoteOcr
    rng = np.random.default_rng(3)
    page = np.full((2400, 1600, 3), 255, np.uint8)  # a white page with dark strokes, as print is
    for _ in range(400):
        y, x = rng.integers(0, 2380), rng.integers(0, 1500)
        page[y:y + rng.integers(4, 20), x:x + rng.integers(20, 100)] = rng.integers(0, 60)
    stats = Path(tempfile.mkdtemp()) / "stats.json"
    r = RemoteOcr("ppocr", "/nowhere", cmd=link("--stats", str(stats)), over_network=True)
    seen, logged = [], []
    handler = logging.Handler()
    handler.emit = lambda rec: logged.append(rec.getMessage())
    logging.getLogger("waudio").addHandler(handler)
    logging.getLogger("waudio").setLevel(logging.INFO)
    try:
        got = r.read(page, progress=seen.append)
    finally:
        logging.getLogger("waudio").removeHandler(handler)
    r.close()
    assert got == {"sha": hashlib.sha256(page.tobytes()).hexdigest(), "shape": [2400, 1600, 3], "dtype": "uint8"}, got  # the very page
    assert seen == [{"block": 1, "of": 1}]
    sent = wait_until(lambda: stats.exists() and json.loads(stats.read_text()), what="the link's count")["up"]
    assert sent < min(page.nbytes / 4, 1.5e6), (sent, page.nbytes)
    said = [m for m in logged if " read: sent " in m]
    assert len(said) == 1 and " MB, answered in " in said[0], logged  # what crossed and how long it took, in the log


def a_page_reading_stops_mid_page_when_the_engines_side_fails():
    from waudio.worker.remote import RemoteOcr
    r = RemoteOcr("slow", "/nowhere", cmd=link(), over_network=True)
    try:
        def progress(info):
            if info["block"] == 2:
                raise KeyError("the window showing it was closed")
        before = dict(r.worker.sent)
        t = time.monotonic()
        try:
            r.read(np.full((40, 40, 3), 255, np.uint8), progress=progress)
            raise AssertionError("no error")
        except KeyError:
            pass
        if realtime("how soon a page reading stops"):
            assert time.monotonic() - t < 3.0 / 2, time.monotonic() - t  # long before the whole page's 3 s
        said = {op: n - before.get(op, 0) for op, n in r.worker.sent.items() if n != before.get(op, 0)}
        assert said == {"call": 1, "cancel": 1}, said  # the call and its stop: nothing per block
        assert r.alive
        t = time.monotonic()
        logged = []
        handler = logging.Handler()
        handler.emit = lambda rec: logged.append(rec.getMessage())
        logging.getLogger("waudio").addHandler(handler)
        logging.getLogger("waudio").setLevel(logging.INFO)
        try:
            r.read(np.full((40, 40, 3), 255, np.uint8), should_stop=lambda: True)  # the reader is told to stop
            raise AssertionError("no error")
        except WorkerError as e:
            assert type(e).__name__ == "CallCancelled", repr(e)
        finally:
            logging.getLogger("waudio").removeHandler(handler)
        assert any(" read: sent " in m and " MB, ended in " in m for m in logged), logged  # logged however it ended
        if realtime("how soon a page reading stops when told"):
            assert time.monotonic() - t < 3.0 / 2, time.monotonic() - t  # long before the whole page's 3 s
    finally:
        r.close()


def a_dictations_text_so_far_comes_back_while_it_is_made():
    """Asked for (on_partial), the text so far crosses as events at the model's own stop checks (at most every
    PARTIAL_EVERY_S), ahead of the answer: a far dictation can show words as they come. Not asked for, none are
    sent. Either way the engine sends one message, the call."""
    from waudio.worker.__main__ import PARTIAL_EVERY_S
    from waudio.engine.safeguards import never
    from waudio.worker.remote import RemoteRunner
    r = RemoteRunner("fake", "far", cmd=link(), over_network=True)
    try:
        seen = []
        sent = dict(r.worker.sent)
        t = time.monotonic()
        raw = r.transcribe(np.zeros(16000, np.float32), None, 400, "", never,  # 400 words, 2 ms each: ~0.8 s
                           on_partial=lambda so_far: seen.append((time.monotonic() - t, so_far)))[2]
        took = time.monotonic() - t
        assert len(seen) >= 4, len(seen)  # several while it runs, at most one per PARTIAL_EVERY_S
        assert all(raw.startswith(s) for _, s in seen) and [len(s) for _, s in seen] == sorted(len(s) for _, s in seen)
        if realtime("partial text ahead of the answer"):
            assert seen[0][0] < took / 2, (seen[0][0], took)  # the first words long before the end
            # never a flood: at most one per PARTIAL_EVERY_S (one per check would be ~50); counted, as the link may bunch them
            assert len(seen) <= took / PARTIAL_EVERY_S + 2, (len(seen), took)
        got = r.worker.got["partial"]
        assert r.transcribe(np.zeros(16000, np.float32), None, 400, "", never)[2] == raw  # without: the same answer
        assert r.worker.got["partial"] == got  # and no partial text was sent
        said = {op: n - sent.get(op, 0) for op, n in r.worker.sent.items() if n != sent.get(op, 0)}
        assert said == {"call": 2}, said  # one message per dictation, partials or not
    finally:
        r.close()


def a_dictation_cancelled_over_the_link_stops_within_one_round_trip():
    """Esc during a far dictation: the worker is told at once and stops at its next check; the answer that comes back
    is what it had (the engine drops it), well before the pass would have ended."""
    from waudio.engine.safeguards import never
    from waudio.worker.remote import RemoteRunner
    r = RemoteRunner("fake", "far", cmd=link(), over_network=True)
    try:
        t0 = time.monotonic()
        raw = r.transcribe(np.zeros(16000, np.float32), None, 2000, "", never,  # 2000 words, 2 ms each: ~4 s
                           should_cancel=lambda: time.monotonic() - t0 > 0.3)[2]
        took = time.monotonic() - t0
        assert len(raw.split()) < 1500, len(raw.split())  # stopped well before its end
        if realtime("a dictation's cancel across the link"):
            assert took < 0.3 + RTT_S + 0.05 + 0.15 + JITTER_S + STALLS_S + BUSY_S, took
    finally:
        r.close()
    from waudio.engine import Engine, models
    from waudio.engine.engine import Cancelled
    real = models.load
    models.load = lambda name, model: RemoteRunner(name, model, cmd=link(), over_network=True)
    e = Engine({"model": "far", "backend": "fake", "hotwords": [], "language": "auto", "script": "as_is"})
    try:
        e.load()
        t0 = time.monotonic()
        try:  # the worker hands back what it had: the engine drops it, the pass was cancelled
            e.transcribe(np.zeros(16000 * 60, np.float32), should_cancel=lambda: time.monotonic() - t0 > 0.3)
            raise AssertionError("not cancelled")
        except Cancelled:
            pass
    finally:
        models.load = real
        e.unload()


if sys.argv[1:] == ["--worker"]:
    from waudio.worker.__main__ import main
    main({"asr": LinkAsr, "tts": LinkTts, "ocr": LinkOcr})
    sys.exit(0)

a_dictation_stopped_by_the_loop_check_costs_no_round_trips()
streamed_speech_keeps_ahead_of_playback_across_the_link()
a_stop_takes_effect_within_one_round_trip_and_nothing_plays_after_it()
a_dictation_cancelled_over_the_link_stops_within_one_round_trip()
a_page_crosses_as_lossless_png_a_fraction_of_its_size()
a_page_reading_stops_mid_page_when_the_engines_side_fails()
a_dictations_text_so_far_comes_back_while_it_is_made()
print("worker link checks: ok")
