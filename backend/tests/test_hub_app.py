#!/usr/bin/env python3
"""Waudio's own dictation and read-aloud on the hub's routes (backend/waudio/hub/app.py), with the app's Engine and a
stand-in for its model: routed to the model server, a dictation still gets the Mac's own clean-up (its replacements, the loop
trim) and is logged as the caller "waudio"; with the model server down it falls back to this Mac's model, and the model server is skipped
while it cools down; the hub's own "mac" backend always runs on this Mac's model (never back through the route, no
loop); a reading routed to the model server comes back as the Mac's sound (levelled, streamed in pieces), and one routed to this
Mac's model runs it as before; the hub's use of this Mac's models keeps the app's idle unload away; Waudio's own dictation falls back when this
Mac's model fails, a missing voice stays the reader's to say; with routes just this Mac, nothing is routed;
Waudio's own reading or dictation broken after its first sound or words never starts again on another backend; a
reader routed to the model server frees only what this Mac holds; this Mac's page reader started by a hub call is freed when
idle, and its unload never waits for a page being read, while quitting lets one finish; the voice model is reported by what this Mac holds; the reader's idle unload waits for a use since it was queued; with the hub switched off nothing leaves this Mac; a
cancelled dictation on the model server is cut at once (Cancelled, the model server not blamed); the model server's sound after the Mac's voice model
failed comes at the rate the reader was told.

  python3 backend/tests/test_hub_app.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import json, re, threading, time
from types import SimpleNamespace

import numpy as np
from modelserver_kit import HERE, SCRATCH, free_port, timed, wait_for
from hub_kit import STANDIN_VOICE, MacStandin, Odd, ask, hub, log_lines, server, stop_all
from waudio.engine.engine import Engine
from waudio.hub.app import AppModels, RoutedRunner, RoutedTts
from waudio.hub.errors import HubError


class MacRunner:
    """The app's own dictation model (a runner's calls)."""
    alive = True

    def __init__(self):
        self.calls = 0

    def transcribe(self, audio, language, max_tokens, context, should_stop, prefix="", strict=False, **kw):
        self.calls += 1
        return "English", "hello from this mac", "language English<asr_text>hello from this mac", False

    def rollback(self, raw, tokens=5):
        return raw[:-3]

    def close(self):
        pass


def engine_on(h):
    e = Engine({"model": "m", "backend": "x", "languages": [], "language": "auto"}, {"replace": [["box two", "Box-2"]]})
    e.runner, e.loaded_model = MacRunner(), "m"
    e.via = RoutedRunner(h, e)
    return e


AUDIO = np.zeros(16000, np.float32)
PIECES = int(re.search(r'"--speech-chunks", type=int, default=(\d+)', (HERE / "standin_engine.py").read_text()).group(1))


def own_dictation_on_server_gets_the_macs_clean_up_and_is_logged_as_waudio():
    p = server()
    h = hub({"asr": ["server", "mac"]}, server_port=p["relay"].port, mac=MacStandin())
    e = engine_on(h)
    r = e.transcribe(AUDIO)
    assert r.text == "hello from Box-2" and r.language == "English", r  # the model server's words, the Mac's replacement
    assert e.runner.calls == 0, "this Mac's model wasn't used"
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["caller"] == "waudio" and log_lines(h)[-1]["backend"] == "server", log_lines(h)[-1]


def a_cancelled_dictation_on_server_is_cut_at_once():
    """Esc during a live dictation: its pass on the model server is cut (the model server sees the caller gone), not left to run; the
    engine says Cancelled, and the model server isn't blamed (it doesn't cool down)."""
    from waudio.engine.engine import Cancelled
    words = " ".join(f"w{i}" for i in range(100))  # 15 s of words at the model server's pace
    p = server(asr_flags=("--asr-say", f"language English<asr_text>{words}"))
    h = hub({"asr": ["server", "mac"]}, server_port=p["relay"].port, mac=MacStandin())
    e = engine_on(h)
    t0 = time.monotonic()
    try:
        e.transcribe(AUDIO, should_cancel=lambda: time.monotonic() - t0 > 0.5)
        raise AssertionError("not cancelled")
    except Cancelled:
        pass
    assert time.monotonic() - t0 < 2.5, time.monotonic() - t0
    gone = lambda: [c for c in (json.loads(l) for l in p["record"].read_text().splitlines() if l.strip())
                    if c.get("event") == "caller gone"]
    assert wait_for(gone, within=3), "The model server's dictation was cut"
    assert e.runner.calls == 0 and h.router.status()["server"]["state"] != "cooling", h.router.status()["server"]


def with_server_down_it_falls_back_to_this_macs_model():
    h = hub({"asr": ["server", "mac"], "server_url": "http://127.0.0.1:9"}, mac=MacStandin())  # nothing answers there
    e = engine_on(h)
    assert e.transcribe(AUDIO).text == "hello from this mac" and e.runner.calls == 1
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["tried"] == ["server", "mac"], log_lines(h)[-1]
    e.transcribe(AUDIO)
    assert wait_for(lambda: len(log_lines(h)) == 2, within=2)
    assert log_lines(h)[-1]["tried"] == ["mac"], "The model server is skipped while it cools down"


def the_hubs_own_mac_backend_never_loops_back_through_the_route():
    p = server()
    h = hub({"asr": ["server"]}, server_port=p["relay"].port)
    e = engine_on(h)
    app = SimpleNamespace(engine=e, reader=None, cfg={"read": {}, "ocr": {}})
    out = AppModels(app).transcribe(AUDIO, None, "", "", False, None)
    assert out["text"] == "hello from this mac" and e.runner.calls == 1, out  # this Mac's model, not the model server


def the_hubs_use_of_this_macs_models_keeps_their_idle_unload_away():
    # the app unloads a model unused for a while (its last_used); a hub call is a use, piece by piece for a reading
    e = engine_on(hub())
    voice = MacVoice()
    voice.streams = True
    reader = SimpleNamespace(engine=voice, loaded=True, last_used=0.0)
    app = SimpleNamespace(engine=e, reader=reader, cfg={"read": {}, "ocr": {}}, last_used=0.0)
    models = AppModels(app)
    models.transcribe(AUDIO, None, "", "", False, None)
    assert app.last_used > 0, "dictation's use counted"
    seen = []
    models.speak("Read me.", "rose", "", False, lambda audio: seen.append(reader.last_used), threading.Event(),
                 lambda rate: None)
    assert len(seen) == 3 and seen[0] < seen[1] < seen[2], "each piece counted as use, at its own time"


def own_dictation_moves_on_from_a_partial_that_isnt_text():
    odd = Odd("number-delta")
    h = hub({"asr": ["server", "mac"]}, server_port=odd.port, mac=MacStandin())
    e = engine_on(h)
    partials = []
    r = e.transcribe(AUDIO, on_partial=partials.append)
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["tried"] == ["server", "mac"] and r.text, (log_lines(h)[-1], r)


def own_dictation_falls_back_when_this_macs_model_fails():
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    e = engine_on(h)

    def broken(*a, **k):
        raise RuntimeError("the worker died")

    e.runner.transcribe = broken
    r = e.transcribe(AUDIO)
    assert r.text == "hello from Box-2", r  # the model server's words, the Mac's own clean-up
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["mac", "server"]


def a_missing_voice_on_this_mac_stays_the_readers_to_say():
    from waudio.engine import tts
    h = hub({"tts": ["mac", "server"], "server_url": "http://127.0.0.1:9"}, mac=MacStandin())
    local = MacVoice()

    def missing(*a, **k):
        raise tts.VoiceMissing("nobody")

    local.speak = missing
    t = RoutedTts(h, local, {"voice": "nobody", "voices_dir": "", "speed": 1.0})
    try:
        t.speak("Hi.")
        raise AssertionError("read without its voice")
    except tts.VoiceMissing:
        pass
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["mac"], "The model server not tried"


def own_reading_broken_mid_sentence_never_starts_again_elsewhere():
    p = server()
    h = hub({"tts": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    local = MacVoice()

    def dies_after_two(text, should_stop=lambda: False, voice=None, persona_text=None, on_chunk=None, speed=1.0):
        on_chunk(np.full(800, 0.5, np.float32))
        on_chunk(np.full(800, 0.5, np.float32))
        raise RuntimeError("the voice worker died")

    local.speak = dies_after_two
    heard = []
    t = RoutedTts(h, local, {"voice": "rose", "voices_dir": "", "speed": 1.0})
    try:
        t.speak("Half a sentence.", on_chunk=heard.append)
        raise AssertionError("the sentence went on")
    except HubError as e:
        assert e.kind == "broken", e.kind
    assert len(heard) == 2, "only this Mac's two pieces, never the model server's sentence after them"
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["mac"]


def own_reading_on_the_server_gets_the_options_for_its_voice_model():
    """The owner's own reading, routed to the model server, gets the owner's options for the voice model it runs (its
    ⚙︎), as other programs' readings do."""
    p = server()
    opts = {"tts": {f"server:{STANDIN_VOICE}": {"temperature": 0.6, "top_k": 30}}}
    h = hub({"tts": ["server", "mac"], "model_options": opts}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    assert wait_for(lambda: STANDIN_VOICE in ask(h, "GET", "/v1/models", None, token)["body"].decode(), within=5)
    t = RoutedTts(h, MacVoice(), {"voice": "rose", "voices_dir": "", "speed": 1.0})
    t.speak("Hello.")
    said = [r["fields"] for r in (json.loads(l) for l in p["record"].read_text().splitlines() if l.strip())
            if r.get("path") == "/v1/audio/speech" and "text" in r.get("fields", {})]
    assert said and float(said[-1]["temperature"]) == 0.6 and int(said[-1]["top_k"]) == 30, said


def own_dictation_broken_after_its_first_words_never_starts_again_elsewhere():
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    e = engine_on(h)

    def dies_after_a_word(*a, on_partial=None, **k):
        on_partial("hello")
        raise RuntimeError("the worker died")

    e.runner.transcribe = dies_after_a_word
    partials = []
    try:
        e.transcribe(AUDIO, on_partial=partials.append)
        raise AssertionError("the dictation went on")
    except HubError as err:
        assert err.kind == "broken", err.kind
    assert partials == ["hello"], partials
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["mac"]


class Local:
    """This Mac's voice model as the reader holds it: loaded or not."""
    loaded_model, sample_rate, streams = "m", 24000, False

    def __init__(self, loaded):
        self.loaded = loaded

    def voice(self, name=None):
        return ("rose.wav", "words", None)

    def load(self):
        self.loaded = True

    def unload(self):
        self.loaded = False


def a_reader_routed_to_server_frees_only_what_this_mac_holds():
    from waudio.reader import Reader
    h = hub({"tts": ["server"], "server_url": "http://127.0.0.1:9"}, mac=MacStandin())
    changes = []
    r = Reader({"model": "m", "unload_after_minutes": 1}, engine=RoutedTts(h, Local(False), {"model": "m"}),
               on_change=lambda: changes.append(1))
    try:
        r.last_used = 0.0  # idle for long
        r.unload_if_idle()  # nothing held on this Mac: nothing to free, nothing said
        r.unload()  # the owner's: done, once
        assert wait_for(lambda: changes, within=2)
        time.sleep(0.3)
        assert len(changes) == 1 and not r.resident, changes
    finally:
        r.close()


def the_readers_idle_unload_waits_for_a_use_since():
    from waudio.reader import Reader
    cases = [  # (used how long ago, s; unloaded?)
        (0, False),  # a hub reading began after the idle check queued its unload: kept
        (120, True),
    ]
    assert cases
    for ago, unloaded in cases:
        local = Local(True)
        unloads = []
        local.unload = lambda: unloads.append(1)
        r = Reader({"model": "m", "unload_after_minutes": 1}, engine=local)
        try:
            r.last_used = time.monotonic() - ago
            r.jobs.put(("unload", "idle"))  # the idle check's job, queued a moment before
            try:
                r.test_sentence("x", timeout=5)  # waits for the reader's thread: the idle job has run by then
            except AttributeError:  # (this stand-in can't speak)
                pass
            assert len(unloads) == int(unloaded), (ago, unloads)
        finally:
            r.close()


class PageReader:
    """The page reader's worker process: each read waits for `go` (set by default); closes are counted."""
    closed = []
    go = None

    def __init__(self, *a, **k):
        self.alive = True

    def read(self, image, route=None):
        PageReader.go.wait(10)
        return {"blocks": []}

    def close(self):
        PageReader.closed.append(1)
        self.alive = False


def page_models():
    """AppModels with this Mac's page reader started by one read (the worker stood in)."""
    from waudio.worker import remote
    PageReader.closed, PageReader.go = [], threading.Event()
    PageReader.go.set()
    remote.RemoteOcr = PageReader
    models = AppModels(SimpleNamespace(cfg={"ocr": {}}))
    models.ocr(np.zeros((8, 8, 3), np.uint8))
    return models


def this_macs_page_reader_from_a_hub_call_is_freed_when_idle():
    from waudio.worker import remote
    usual = remote.RemoteOcr
    try:
        cases = [  # (unused for at least, s; freed?)
            (3600, False),  # used a moment ago
            (0, True),
        ]
        assert cases
        for idle_s, freed in cases:
            models = page_models()
            models.unload_ocr(idle_s)
            assert models.ocr_loaded is not freed and len(PageReader.closed) == int(freed), (idle_s, PageReader.closed)
    finally:
        remote.RemoteOcr = usual


def unloading_the_page_reader_never_waits_for_a_page_being_read():
    from waudio.worker import remote
    usual = remote.RemoteOcr
    try:
        cases = [  # (the owner's unload (None) or the idle one (s); freed once the page is read?)
            (None, True),
            (0, False),  # idle: skipped while in use
        ]
        assert cases
        for idle_s, freed in cases:
            models = page_models()
            PageReader.go.clear()  # the next page takes its time
            reading = threading.Thread(target=models.ocr, args=(np.zeros((8, 8, 3), np.uint8),), daemon=True)
            reading.start()
            time.sleep(0.1)
            t = time.monotonic()
            models.unload_ocr(idle_s)
            assert time.monotonic() - t < 0.5, "the unload waited for the page"
            assert PageReader.closed == [], "never closed under a page being read"
            PageReader.go.set()
            reading.join(5)
            assert len(PageReader.closed) == int(freed), (idle_s, PageReader.closed)
    finally:
        remote.RemoteOcr = usual


def quitting_lets_a_page_being_read_finish():
    from waudio.worker import remote
    usual = remote.RemoteOcr
    try:
        models = page_models()
        PageReader.go.clear()
        got = []
        reading = threading.Thread(target=lambda: got.append(models.ocr(np.zeros((8, 8, 3), np.uint8))), daemon=True)
        reading.start()
        time.sleep(0.1)
        quitting = threading.Thread(target=models.close, daemon=True)
        quitting.start()
        time.sleep(0.2)
        assert PageReader.closed == [] and quitting.is_alive(), "closed under the page"
        PageReader.go.set()
        quitting.join(5)
        assert got and PageReader.closed == [1], (got, PageReader.closed)
    finally:
        remote.RemoteOcr = usual


def a_reader_routed_to_server_is_reported_by_what_this_mac_holds():
    app = SimpleNamespace(engine=SimpleNamespace(loaded=False), reader=SimpleNamespace(loaded=True, resident=False),
                          cfg={"ocr": {}, "read": {}})
    assert AppModels(app).state()["tts"] == "not loaded"


def with_routes_just_this_mac_the_app_runs_as_before():
    from waudio import platforms as osd
    from waudio.hub import app as hub_app
    folder = SCRATCH / f"start-{time.time_ns()}"
    usual = osd.data_dir, osd.log_dir
    osd.data_dir = osd.log_dir = lambda: folder  # never the owner's own folders
    try:
        e = Engine({"model": "m", "backend": "x", "languages": [], "language": "auto"}, {})
        reader_engine = object()
        app = SimpleNamespace(engine=e, reader=SimpleNamespace(engine=reader_engine), cfg={"hub": {"port": free_port()},
                                                                                         "read": {}, "ocr": {}})
        h = hub_app.start(app)
        try:
            assert h is not None and e.via is None and app.reader.engine is reader_engine, "nothing routed"
        finally:
            h.close()
    finally:
        osd.data_dir, osd.log_dir = usual


class MacVoice:
    """The app's own voice model (RemoteTts's calls)."""
    loaded, loaded_model, sample_rate, streams = True, "m", 24000, False

    def __init__(self):
        self.calls = 0

    def voice(self, name=None):
        return ("rose.wav", "words", None)

    def load(self):
        pass

    def unload(self):
        pass

    def speak(self, text, should_stop=lambda: False, voice=None, persona_text=None, on_chunk=None, speed=1.0):
        self.calls += 1
        if on_chunk is not None:  # streamed, as Breeze is
            for _ in range(3):
                time.sleep(0.01)  # a piece takes a moment to make
                on_chunk(np.full(800, 0.5, np.float32))
            return np.zeros(0, np.float32)
        return np.full(2400, 0.5, np.float32)


def with_the_hub_switched_off_nothing_leaves_this_mac():
    from waudio import platforms as osd
    from waudio.hub import app as hub_app
    folder = SCRATCH / f"off-{time.time_ns()}"
    usual = osd.data_dir, osd.log_dir
    osd.data_dir = osd.log_dir = lambda: folder  # never the owner's own folders
    try:
        e = Engine({"model": "m", "backend": "x", "languages": [], "language": "auto"}, {})
        reader_engine = object()
        app = SimpleNamespace(engine=e, reader=SimpleNamespace(engine=reader_engine), cfg={
            "hub": {"port": free_port(), "on": False, "server_url": "http://127.0.0.1:9", "asr": ["server", "mac"],
                    "tts": ["server", "mac"]}, "read": {}, "ocr": {}})
        h = hub_app.start(app)
        try:
            assert e.via is None and app.reader.engine is reader_engine, "dictation and read-aloud stay on this Mac"
        finally:
            h.close()
    finally:
        osd.data_dir, osd.log_dir = usual


def a_reading_routed_to_server_comes_back_as_the_macs_sound():
    cases = [  # (route, streamed, the stand-in's sound, what reads it, pieces handed on: a count, or "several")
        (["server"], False, "quiet", "server", 0),  # made whole: one levelled sound
        (["server"], True, "loud", "server", "several"),  # clear speech: streamed as it comes, at its gain
        (["server"], True, "quiet", "server", 1),  # never clear speech: held, then levelled whole, as on the Mac
        (["mac", "server"], False, "quiet", "mac", 0),
    ]
    assert cases
    for route, streamed, sound, reader, n in cases:
        p = server(("--speech-loud",) if sound == "loud" else ())
        h = hub({"tts": route}, server_port=p["relay"].port, mac=MacStandin())
        local = MacVoice()
        t = RoutedTts(h, local, {"voice": "rose", "voices_dir": p["sup"].cfg.voices_dir, "speed": 1.0})
        pieces = []
        audio = t.speak("Read me.", on_chunk=pieces.append if streamed else None)
        assert wait_for(lambda: log_lines(h), within=2)
        assert log_lines(h)[-1]["backend"] == reader and log_lines(h)[-1]["caller"] == "waudio", (route, log_lines(h)[-1])
        if reader == "mac":
            assert local.calls == 1 and len(audio) == 2400
            continue
        assert local.calls == 0 and (len(pieces) >= 2 if n == "several" else len(pieces) == n), (route, sound, len(pieces))
        out = np.concatenate(pieces) if streamed else audio
        rms = float(np.sqrt(np.mean(out ** 2)))
        assert len(out) == PIECES * 4800 and rms > 0.05, (route, streamed, sound, len(out), rms)  # the Mac's loudness


def a_sentence_that_eases_in_through_the_server_is_not_turned_up():
    """Read through the model server, streamed: the voice keeps one gain (its last sentences'), as on the Mac, so a
    sentence that starts softly comes out as loud as the one before it, never turned up by its soft start."""
    p = server(("--speech-loud",))
    h = hub({"tts": ["server"]}, server_port=p["relay"].port, mac=MacStandin())
    t = RoutedTts(h, MacVoice(), {"voice": "rose", "voices_dir": p["sup"].cfg.voices_dir, "speed": 1.0})

    def said(text):
        pieces = []
        t.speak(text, on_chunk=pieces.append)
        a = np.concatenate(pieces)
        return float(np.sqrt(np.mean(a[4800:] ** 2)))  # after its first 0.2 s: the sentence itself
    plain = said("Read me.")
    eased = said("Read me softly.")
    gap_db = 20 * np.log10(eased / plain)
    assert abs(gap_db) < 1.5, (plain, eased, gap_db)  # (a gain taken from its soft start: about 14 dB louder)


def servers_sound_after_the_macs_failed_comes_at_the_rate_the_reader_was_told():
    """The Mac's voice model first (48 kHz here), the model server behind it: the Mac fails, the model server reads at 24 kHz, and the
    reader gets its sound at 48 kHz, as RoutedTts.sample_rate said (never played an octave high)."""
    class Mac48(MacVoice):
        sample_rate = 48000

        def speak(self, *a, **kw):
            self.calls += 1
            raise RuntimeError("the Mac's voice model broke")
    p = server(())
    h = hub({"tts": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    local = Mac48()
    t = RoutedTts(h, local, {"voice": "rose", "voices_dir": p["sup"].cfg.voices_dir, "speed": 1.0})
    audio = t.speak("Read me.")
    assert wait_for(lambda: log_lines(h), within=2)
    assert local.calls == 1 and log_lines(h)[-1]["backend"] == "server", log_lines(h)[-1]
    assert t.sample_rate == 48000 and abs(len(audio) - 2 * PIECES * 4800) <= 2, (len(audio), PIECES * 4800)


try:
    timed(own_dictation_on_server_gets_the_macs_clean_up_and_is_logged_as_waudio)
    timed(with_server_down_it_falls_back_to_this_macs_model)
    timed(a_cancelled_dictation_on_server_is_cut_at_once)
    timed(the_hubs_own_mac_backend_never_loops_back_through_the_route)
    timed(a_reading_routed_to_server_comes_back_as_the_macs_sound)
    timed(a_sentence_that_eases_in_through_the_server_is_not_turned_up)
    timed(servers_sound_after_the_macs_failed_comes_at_the_rate_the_reader_was_told)
    timed(the_hubs_use_of_this_macs_models_keeps_their_idle_unload_away)
    timed(own_dictation_falls_back_when_this_macs_model_fails)
    timed(own_dictation_moves_on_from_a_partial_that_isnt_text)
    timed(a_missing_voice_on_this_mac_stays_the_readers_to_say)
    timed(with_routes_just_this_mac_the_app_runs_as_before)
    timed(with_the_hub_switched_off_nothing_leaves_this_mac)
    timed(own_reading_broken_mid_sentence_never_starts_again_elsewhere)
    timed(own_reading_on_the_server_gets_the_options_for_its_voice_model)
    timed(own_dictation_broken_after_its_first_words_never_starts_again_elsewhere)
    timed(a_reader_routed_to_server_frees_only_what_this_mac_holds)
    timed(this_macs_page_reader_from_a_hub_call_is_freed_when_idle)
    timed(unloading_the_page_reader_never_waits_for_a_page_being_read)
    timed(quitting_lets_a_page_being_read_finish)
    timed(a_reader_routed_to_server_is_reported_by_what_this_mac_holds)
    timed(the_readers_idle_unload_waits_for_a_use_since)
finally:
    stop_all()
print("hub app checks: ok")
