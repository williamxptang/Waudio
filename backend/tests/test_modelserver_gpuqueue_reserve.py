#!/usr/bin/env python3
"""The owner keeping the GPU free for other work (backend/waudio/modelserver/gpuqueue.py, front.py; stand-ins from
gpuqueue_kit.py): while it is reserved every GPU call is told at once (503, state "reserved") and the card is emptied
once its running call ends (never cut), every pin is let go, dictation (CPU) still answers, and it is kept for a
restart (no GPU engine started at boot meanwhile); letting go, or the time running out, lets calls in again; a wrong reservation is refused plainly.

  python3 backend/tests/test_modelserver_gpuqueue_reserve.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import logging, time
from modelserver_kit import SCRATCH, timed, wait_for
from gpuqueue_kit import call, chat, server, start, stop_all
from speech_kit import wav_clip
from waits import nothing_more_for
from waudio.modelserver import config, speech
from waudio.modelserver.front import STATE_HEADER


def while_the_owner_keeps_the_gpu_free_gpu_calls_are_told_at_once():
    d = server(gpu_free_after_s=-1)
    p = d["port"]
    assert call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200
    assert call(p, "POST", "/gpu", {"reserve": 600})["status"] == 200
    assert wait_for(lambda: d["sup"].engines["llm"].state == "stopped", within=4), d["sup"].engines["llm"].state
    assert d["sup"].queue.snapshot()["0"]["pinned"] is None, "a reservation lets every pin go"
    r = chat(p, "Anyone?")
    assert r["status"] == 503 and r["headers"].get(STATE_HEADER.lower()) == "reserved" and r["s"] < 1.0, r
    assert 1 <= int(r["headers"]["retry-after"]) <= 600 and b"keeps the GPU free" in r["body"], r
    body, ctype = speech.multipart({}, [("file", "clip.wav", wav_clip(1.0), "audio/wav")])
    asr = call(p, "POST", "/v1/audio/transcriptions", body, {"Content-Type": ctype})
    assert asr["status"] == 200, asr  # dictation (CPU) answers all the same
    assert config.kept_gpu(d["sup"].cfg.status_file)["reserved_until"] > time.time(), "kept for a restart"
    assert call(p, "POST", "/gpu", {"reserve": None})["status"] == 200
    assert chat(p, "Back.")["status"] == 200
    assert "reserved_until" not in config.kept_gpu(d["sup"].cfg.status_file)


def a_running_call_ends_before_the_card_is_emptied():
    d = server(held=True, gpu_free_after_s=-1)
    p = d["port"]
    th = start(d, lambda: chat(p, "Long answer."))
    assert wait_for(lambda: d["sup"].queue.snapshot()["0"]["running"].get("llm"), within=5)
    assert call(p, "POST", "/gpu", {"reserve": True})["status"] == 200
    pin = call(p, "POST", "/gpu", {"pin": "llm"})  # the LLM is still on the card, answering: no pin keeps it there
    assert pin["status"] == 409 and b"keeps the GPU free" in pin["body"], pin
    nothing_more_for(1.0)
    assert th.got is None and d["sup"].engines["llm"].state == "ready", "the running call keeps its engine"
    d["let_go"]()
    th.join(10)
    assert th.got["status"] == 200, th.got  # never cut
    assert wait_for(lambda: d["sup"].engines["llm"].state == "stopped", within=4)


def a_timed_reservation_ends_by_itself():
    d = server(gpu_free_after_s=-1)
    p = d["port"]
    assert call(p, "POST", "/gpu", {"reserve": 2})["status"] == 200
    assert chat(p, "Not yet.")["status"] == 503
    time.sleep(2.3)
    assert chat(p, "Now.")["status"] == 200
    assert d["sup"].queue.snapshot()["0"]["reserved_until"] is None


def a_reservation_kept_from_before_a_restart_starts_no_gpu_engine():
    folder = SCRATCH / f"reserved-{time.time_ns()}"
    folder.mkdir()
    config.keep_gpu(folder / "status.json", reserved_until=0.0)  # until let go, kept from before
    started = []

    class Starts(logging.Handler):
        def emit(self, record):
            if record.getMessage().startswith("llm: stopped -> starting"):
                started.append(record)
    starts, logger = Starts(), logging.getLogger("waudio")
    logger.addHandler(starts)
    level = logger.level
    logger.setLevel(logging.INFO)
    try:
        d = server(status_file=str(folder / "status.json"), llm_ready=False)
        time.sleep(1.5)  # (the LLM starts in 1.1 s when it is started)
    finally:
        logger.removeHandler(starts)
        logger.setLevel(level)
    assert not started and d["sup"].engines["llm"].state == "stopped", (len(started), d["sup"].engines["llm"].state)
    assert chat(d["port"], "Anyone?")["status"] == 503


def a_wrong_reservation_is_refused_plainly():
    d = server()
    for bad in ("soon", 0, -5, 8 * 86400, [1]):
        r = call(d["port"], "POST", "/gpu", {"reserve": bad})
        assert r["status"] == 400 and b"reserve" in r["body"], (bad, r)


try:
    timed(while_the_owner_keeps_the_gpu_free_gpu_calls_are_told_at_once)
    timed(a_running_call_ends_before_the_card_is_emptied)
    timed(a_timed_reservation_ends_by_itself)
    timed(a_reservation_kept_from_before_a_restart_starts_no_gpu_engine)
    timed(a_wrong_reservation_is_refused_plainly)
finally:
    stop_all()
print("model server GPU queue reserve checks: ok")
