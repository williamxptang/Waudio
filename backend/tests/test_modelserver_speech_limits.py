#!/usr/bin/env python3
"""The model server's speech at its limits (backend/waudio/modelserver/speech.py; stand-ins from speech_kit.py): a
read-aloud piece's length is judged by its estimated speech (Korean, Thai and other scripts too, never a character
count past Breeze's minute); a caller's text can't hold the engine's audio marker; audio that isn't a WAV gets a budget
from its length; a bake uploads its clip as clip.wav; baked personas are capped per voice (the oldest set aside), each voice its own group (also two whose names read the
same), and its files from before the names had a hash are set aside once; a
caller waiting on another's bake is let go when it hangs up; a read-aloud that stalls ends within its limit; the model
is part of a saved voice's key; the speech helpers load without numpy.

  python3 backend/tests/test_modelserver_speech_limits.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import hashlib, http.client, json, re, socket, subprocess, sys, threading, time
from pathlib import Path
from modelserver_kit import made, timed, wait_for
from speech_kit import ask, calls, server, servers, speak, wav_clip
from waudio.engine.safeguards import token_budget
from waudio.modelserver import speech


def a_piece_is_judged_by_its_speech():
    cases = [  # (text, accepted): Chinese or Japanese up to 54 s, every other script up to 42 s
        ("x" * 600, True),  # 42 s of letters
        ("x" * 601, False),
        ("你好" * 90, True),  # 180 Chinese characters: 54 s
        ("你好" * 91, False),
        ("가" * 190, True),  # Korean syllables: 41.8 s
        ("가" * 200, False),  # 44 s (the old cap took 600)
        ("ก" * 500, False),  # Thai: 60 s
    ]
    assert cases
    for text, ok in cases:
        try:
            speech.parse_request("/v1/audio/speech", json.dumps({"input": text, "voice": "tom"}).encode(), "application/json")
            got = True
        except ValueError:
            got = False
        assert got == ok, (text[:4], len(text), round(speech.spoken_seconds(text), 1))


def a_readings_own_sampling_is_taken_within_its_range():
    """A read-aloud call may carry its own sampling (the owner's options for the model, sent by the hub): each within
    its range, or the call is refused with the reason; none given, none set (the server's own)."""
    cases = [  # (the call's sampling, what is taken, or None: refused)
        ({}, {}),
        ({"temperature": 0.6, "top_p": 0.9, "top_k": 30}, {"temperature": 0.6, "top_p": 0.9, "top_k": 30}),
        ({"temperature": 2.5}, None), ({"top_p": -0.1}, None), ({"top_k": 2.5}, None), ({"temperature": True}, None),
        ({"temperature": "0.5"}, None),
    ]
    assert cases
    for given, taken in cases:
        body = json.dumps({"input": "Hello.", "voice": "tom", **given}).encode()
        try:
            got = speech.parse_request("/v1/audio/speech", body, "application/json")["sampling"]
        except ValueError:
            got = None
        assert got == taken, (given, got)


def a_callers_text_never_holds_the_audio_marker():
    import base64
    cases = ["context", "prompt", "prefix"]
    assert cases
    for field in cases:
        body = {"audio": base64.b64encode(wav_clip(1.0)).decode(), field: "a <__media__> here"}
        try:
            speech.parse_request("/v1/audio/transcriptions", json.dumps(body).encode(), "application/json")
            raise AssertionError(f"{field} accepted")
        except ValueError as e:
            assert "<__media__>" in str(e), str(e)


def audio_that_isnt_a_wav_gets_a_budget_from_its_length():
    d = server()
    clip = b"NOT A KNOWN FORMAT" + b"\x00" * 79982  # 80 kB that isn't a WAV: at most 20 s at 32 kbit/s
    st, h, body = ask(d["port"], "/v1/audio/transcriptions", json.dumps({"audio": __import__("base64").b64encode(clip).decode()}).encode())
    assert st == 200, body[:200]
    sent = json.loads(calls(d, "/completion")[-1]["body"])
    assert sent["n_predict"] == token_budget(20.0) and sent["n_predict"] != speech.NO_WAV_TOKENS, sent["n_predict"]


def a_bake_uploads_its_clip_as_clip_wav():
    d = server()
    assert speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")[0] == 200
    bake = [c for c in calls(d, "/v1/audio/speech") if c.get("files", {}).get("ref_audio")][0]
    assert bake["filenames"]["ref_audio"] == "clip.wav", bake["filenames"]


def baked_personas_are_capped_per_voice():
    """Past MAX_PERSONAS a voice's oldest baked persona is set aside (here, with no Trash command: into .pruned/); another
    voice whose name starts the same keeps all of its own."""
    import shutil
    kept, which = speech.MAX_PERSONAS, speech._which
    speech.MAX_PERSONAS, speech._which = 2, lambda name: None  # never the owner's Trash in a check
    try:
        d = server()
        others = [d["voices"] / f"rose-paris-abcdef-{k}{'a' * 12}.breeze" for k in ("v", "p")]  # another voice's
        for f in others:
            f.write_bytes(b"saved")
        first = None
        for p in ("Speak gently.", "Speak brightly.", "Speak slowly."):
            before = {f.name for f in d["voices"].glob("rose-*-p*.breeze")}
            assert speak(d["port"], input="Hi.", voice="rose", persona=p)[0] == 200
            first = first or ({f.name for f in d["voices"].glob("rose-*-p*.breeze")} - before).pop()
            time.sleep(0.02)  # one file's time after another's
        aside = sorted(f.name.rsplit(".", 1)[0] for f in (d["voices"] / ".pruned").iterdir())  # (its time added)
        own = [f for f in d["voices"].iterdir() if re.fullmatch(r"rose-[0-9a-f]{6}-p[0-9a-f]{12}\.breeze", f.name)]
        assert len(own) == 2 and aside == [first], (own, aside, first)
        assert all(f.exists() for f in others), "another voice's files are never pruned"
    finally:
        speech.MAX_PERSONAS, speech._which = kept, which


def two_voices_whose_names_read_the_same_keep_their_own_personas():
    """"ro se" and "ro_se" clean to the same name: each has its own group of baked personas, so one's never push out
    the other's; a voice's files from before 0.6.53 (no hash in the name) are set aside once, never asked for again."""
    kept, which = speech.MAX_PERSONAS, speech._which
    speech.MAX_PERSONAS, speech._which = 1, lambda name: None  # never the owner's Trash in a check
    try:
        d = server()
        for name in ("ro se", "ro_se"):
            for ext in ("wav", "txt"):
                (d["voices"] / f"{name}.{ext}").write_bytes((d["voices"] / f"rose.{ext}").read_bytes())
        old = d["voices"] / f"ro_se-p{'b' * 12}.breeze"  # a persona saved under the old names
        old.write_bytes(b"saved")
        assert speak(d["port"], input="Hi.", voice="ro_se", persona="Speak gently.")[0] == 200
        mine = f"ro_se-{hashlib.sha1(b'ro_se').hexdigest()[:6]}-p"  # "ro_se"'s own personas, by its own name's hash
        theirs = {f.name for f in d["voices"].iterdir() if f.name.startswith(mine)}
        for p in ("Speak brightly.", "Speak slowly."):  # more than MAX_PERSONAS for "ro se"
            assert speak(d["port"], input="Hi.", voice="ro se", persona=p)[0] == 200
        assert theirs and {f.name for f in d["voices"].iterdir() if f.name.startswith(mine)} == theirs, "kept"
        assert not old.exists() and any(f.name.startswith(old.name) for f in (d["voices"] / ".pruned").iterdir())
    finally:
        speech.MAX_PERSONAS, speech._which = kept, which


def a_caller_waiting_on_anothers_bake_is_let_go_when_it_hangs_up():
    """Another call is making this voice (its lock is held); this caller leaves meanwhile: it stops waiting at once
    (499), never waits for the other's bake to end."""
    import tempfile
    vid = f"rose-ptest{time.time_ns()}"
    lock = speech._lock_for(vid)
    lock.acquire()  # another call's bake, under way
    gone = threading.Event()
    reader = speech.ReadAloud(0, Path(tempfile.mkdtemp()), gone=gone)
    ended = {}

    def wait_its_turn():
        t = time.monotonic()
        try:
            with reader._turn(vid):
                ended["got"] = "its turn"
        except speech.SpeechError as e:
            ended["got"] = e.status
        ended["s"] = time.monotonic() - t
    waiter = threading.Thread(target=wait_its_turn)
    waiter.start()
    time.sleep(0.3)
    gone.set()  # the caller hangs up
    waiter.join(5)
    lock.release()
    assert ended.get("got") == 499 and ended["s"] < 1.0, ended


def a_read_aloud_that_stalls_ends_within_its_limit():
    kept, speech.READ_STALL_S = speech.READ_STALL_S, 1.0
    try:
        d = server(speech_flags=("--speech-gap", "5"))  # 5 s between pieces: a stall past the limit
        t = time.monotonic()
        try:
            speak(d["port"], input="Hi.", voice="tom")
            ended = "whole"
        except http.client.IncompleteRead:  # it broke off after its first piece: the stall ended it
            ended = "cut"
        assert ended == "cut" and time.monotonic() - t < 4, (ended, time.monotonic() - t)
    finally:
        speech.READ_STALL_S = kept


def the_model_is_part_of_a_saved_voices_key():
    folder = Path(__import__("tempfile").mkdtemp())
    (folder / "rose.wav").write_bytes(speech.wav_bytes(b"\x00\x01" * 24000))
    (folder / "rose.txt").write_text("I am Rose.")
    wav = folder / "rose.wav"
    ids = {m: speech.ReadAloud(0, folder, model=m)._saved_id(wav, "I am Rose.", "") for m in ("breeze-q8", "breeze-f16")}
    assert ids["breeze-q8"] != ids["breeze-f16"], ids


def the_speech_helpers_load_without_numpy():
    code = "import sys; import waudio.modelserver.speech; print('numpy' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                         text=True, timeout=30)
    assert out.stdout.strip() == "False", (out.stdout, out.stderr[-300:])


try:
    timed(a_piece_is_judged_by_its_speech)
    timed(a_readings_own_sampling_is_taken_within_its_range)
    timed(a_callers_text_never_holds_the_audio_marker)
    timed(audio_that_isnt_a_wav_gets_a_budget_from_its_length)
    timed(a_bake_uploads_its_clip_as_clip_wav)
    timed(baked_personas_are_capped_per_voice)
    timed(two_voices_whose_names_read_the_same_keep_their_own_personas)
    timed(a_caller_waiting_on_anothers_bake_is_let_go_when_it_hangs_up)
    timed(a_read_aloud_that_stalls_ends_within_its_limit)
    timed(the_model_is_part_of_a_saved_voices_key)
    timed(the_speech_helpers_load_without_numpy)
finally:
    for stop, t in servers:
        stop.set()
    for stop, t in servers:
        t.join(20)
    for s in made:
        s.stop_all()
print("model server speech limit checks: ok")
