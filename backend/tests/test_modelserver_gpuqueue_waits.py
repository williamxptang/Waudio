#!/usr/bin/env python3
"""How long a call waits in the GPU queue (backend/waudio/modelserver/gpuqueue.py; stand-ins from gpuqueue_kit.py): a
call that would wait longer than its limit is answered 503 at once with Retry-After and the reason, counting a full
slot on the engine it wants (and calls queued together share its free slots); one whose wait turns out longer than expected is answered 503 when its limit comes, never
kept; the queue learns how long a start takes; an engine that fits beside the one running calls starts at once, without waiting for them.

  python3 backend/tests/test_modelserver_gpuqueue_waits.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, threading
from modelserver_kit import timed, wait_for
from gpuqueue_kit import call, calls, chat, in_order, read, server, stop_all
from waudio.modelserver.front import WAIT_HEADER
from waits import SLOW, realtime


def the_last_is_answered(threads):
    """The last call sent has its answer while the first one's is still held."""
    threads[-1].join(10 * SLOW)
    assert threads[-1].got is not None and threads[0].got is None, [t.got for t in threads]


def a_call_that_would_wait_too_long_is_told_at_once():
    d = server(held=True)
    p = d["port"]
    out = in_order(d, [lambda: chat(p, "long"), lambda: read(p, "Too long a wait.", headers={WAIT_HEADER: "1"})],
                   meanwhile=the_last_is_answered)
    late = out[1]
    assert late["status"] == 503, (late["status"], late["body"][:200])
    if realtime("a call that would wait too long is told within 0.5 s"):
        assert late["s"] < 0.5, late["s"]
    assert int(late["headers"]["retry-after"]) >= 2, late["headers"]
    assert "would wait about" in json.loads(late["body"])["error"]["message"], late["body"]  # told before its limit
    assert out[0]["status"] == 200
    assert not calls(d, "/v1/audio/speech"), "the refused call never reached read-aloud"


def a_full_slot_counts_in_the_wait():
    d = server(llm={"slots": 1, "call_s": 20.0}, held=True)
    p = d["port"]
    out = in_order(d, [lambda: chat(p, "holding the one slot"), lambda: chat(p, "next", headers={WAIT_HEADER: "0.5"})],
                   meanwhile=the_last_is_answered)
    assert out[1]["status"] == 503 and b"would wait about" in out[1]["body"], (out[1]["status"], out[1]["body"][:200])
    if realtime("a full slot's wait told within 0.4 s"):
        assert out[1]["s"] < 0.4, out[1]["s"]
    assert out[0]["status"] == 200


def a_call_still_queued_at_its_limit_is_told_then():
    # the queue expects a 0.2 s answer, a 1 s free and a 0.5 s start (1.7 s, under the 2 s limit); this answer is held past it
    d = server(llm={"call_s": 0.2}, held=True)
    p = d["port"]
    out = in_order(d, [lambda: chat(p, "long"), lambda: read(p, "Waiting.", headers={WAIT_HEADER: "2"})],
                   meanwhile=the_last_is_answered)
    late = out[1]
    assert late["status"] == 503 and late["s"] >= 1.9, (late["status"], late["s"])  # never before its limit
    if realtime("a call still queued at its 2 s limit is told then (by 2.6 s)"):
        assert late["s"] < 2.6, late["s"]
    assert "still queued" in json.loads(late["body"])["error"]["message"], late["body"]
    assert not calls(d, "/v1/audio/speech")
    assert not d["sup"].queue.snapshot()["0"]["waiting"], "it left the queue"


def an_engine_that_fits_beside_starts_at_once():
    d = server(tts={"gpu_mib": 400}, held=True)  # 7400 + 400 of 8192, the 300 margin kept
    p = d["port"]
    # read-aloud answers while the LLM's answer is still held: it didn't wait for the LLM's call
    out = in_order(d, [lambda: chat(p, "running"), lambda: read(p, "Beside it.")], meanwhile=the_last_is_answered)
    assert [o["status"] for o in out] == [200, 200]
    assert d["sup"].engines["llm"].state == "ready", "nothing was freed"


def calls_queued_together_share_the_free_slots_in_the_estimate():
    # read-aloud reads (1.2 s); three LLM calls come at once behind it. Each is expected to wait for the reading, the
    # free (~1 s) and the LLM's start (1.1 s), not for the LLM calls ahead too (they run beside it, 4 slots): a 3 s
    # limit lets all three in (an estimate counting the calls ahead would say ~3.6 s and turn the last two away)
    d = server(tts_flags=("--speech-gap", "0.3"), llm={"slots": 4, "call_s": 1.0})
    p = d["port"]
    assert read(p, "Take the card first.")["status"] == 200  # read-aloud on the card, the LLM stopped
    reading = threading.Thread(target=lambda: read(p, "A longer reading."), daemon=True)
    reading.start()
    assert wait_for(lambda: d["sup"].queue.snapshot()["0"]["running"].get("read-aloud"), within=2)
    out = in_order(d, [lambda i=i: chat(p, f"call {i}", headers={WAIT_HEADER: "3"}) for i in range(3)])
    reading.join(10)
    if realtime("three calls let in by an estimate of their waits under a 3 s limit"):
        assert [o["status"] for o in out] == [200, 200, 200], [o["body"][:160] for o in out]


def the_queue_learns_how_long_a_start_takes():
    # read-aloud takes 1 s to start; the queue is told 0.1 s: after one switch it expects more than it did
    d = server(tts_flags=("--start-s", "1.0"), tts={"ready_s": 0.1})
    assert read(d["port"], "Start me.")["status"] == 200
    learned = json.loads(call(d["port"], "GET", "/gpu")["body"])["0"]["expect_s"]["read-aloud"]["ready"]
    assert learned >= 0.25, learned  # 0.1 + 0.3 x (1.0 - 0.1) = 0.37


try:
    timed(a_call_that_would_wait_too_long_is_told_at_once)
    timed(calls_queued_together_share_the_free_slots_in_the_estimate)
    timed(the_queue_learns_how_long_a_start_takes)
    timed(a_full_slot_counts_in_the_wait)
    timed(a_call_still_queued_at_its_limit_is_told_then)
    timed(an_engine_that_fits_beside_starts_at_once)
finally:
    stop_all()
print("model server GPU queue wait checks: ok")
