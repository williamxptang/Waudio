#!/usr/bin/env python3
"""The GPU queue when things go wrong (backend/waudio/modelserver/gpuqueue.py; stand-ins from gpuqueue_kit.py): a call
that ends badly (its answer cut off) gives its place back, so the next call is served; an engine that fails to start
is answered plainly, and asked for again within the retry gap it is told at once, not started again; a server that
stops while a call waits for its switch answers that call plainly; a freed card that still reads full a moment
longer (nvidia-smi) is waited for, not refused; an unloaded engine that still holds memory is stopped when the
card needs it; a reading cut short teaches the queue nothing; (the
sleeping LLM's own cases: test_modelserver_gpuqueue_sleep.py).

  python3 backend/tests/test_modelserver_gpuqueue_failures.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import http.client, json, threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import call, chat, read, server, stop_all



def a_call_that_ends_badly_gives_its_place_back():
    d = server(("--cut-body",))
    p = d["port"]
    before = d["sup"].queue.snapshot()["0"]["expect_s"]["llm"]["call"]
    try:
        chat(p, "cut off")  # the engine promises 1000 bytes and hangs up after 100: the caller's answer ends short
        raise AssertionError("the cut-off answer came whole")
    except http.client.IncompleteRead:
        pass
    after = read(p, "Next, please.")
    assert after["status"] == 200, after["body"][:200]
    assert not d["sup"].queue.snapshot()["0"]["running"], "no call holds the card"
    assert d["sup"].queue.snapshot()["0"]["expect_s"]["llm"]["call"] == before, "a cut-off call teaches it nothing"


def an_engine_that_fails_is_told_at_once_within_its_retry_gap():
    d = server(tts_flags=("--die-starting", "0.2"))
    p = d["port"]
    first = read(p, "Try.")
    assert first["status"] == 503 and "failed" in json.loads(first["body"])["error"]["message"], first["body"]
    t = time.monotonic()
    again = read(p, "Try again.")
    assert again["status"] == 503 and time.monotonic() - t < 0.5, (again["status"], time.monotonic() - t)
    assert "failed" in json.loads(again["body"])["error"]["message"]
    assert int(again["headers"]["retry-after"]) >= 1


def a_server_that_stops_answers_the_waiting_call():
    d = server(("--answer-s", "3.0"))
    p = d["port"]
    threading.Thread(target=lambda: chat(p, "running"), daemon=True).start()
    time.sleep(0.2)
    got = {}
    waiter = threading.Thread(target=lambda: got.update(read(p, "Waiting.")), daemon=True)
    waiter.start()
    assert wait_for(lambda: d["sup"].queue.snapshot()["0"]["waiting"], within=2)
    d["sup"].abort.set()  # the server is stopping (its stop sets this first)
    waiter.join(5)
    assert got.get("status") == 503 and "stopping" in json.loads(got["body"])["error"]["message"], got
    d["stop"].set()


def a_freed_card_that_reads_full_a_moment_longer_is_waited_for():
    d = server(lag_s=1.5)  # nvidia-smi shows the stopped LLM's memory for 1.5 s more
    got = read(d["port"], "After the switch.")
    assert got["status"] == 200, got["body"][:200]


def an_unloaded_engine_that_still_holds_memory_is_stopped_when_the_card_needs_it():
    # read-aloud unloaded keeps ~0.9 GB (breeze-server's CUDA context): the LLM's 7.4 GB + the margin don't fit beside it
    d = server(tts={"unloaded_gpu_mib": 900})
    p = d["port"]
    assert read(p, "Take the card.")["status"] == 200
    back = chat(p, "and give it back")
    assert back["status"] == 200, back["body"][:200]
    assert d["sup"].engines["read-aloud"].state == "stopped" and d["sup"].engines["llm"].state == "ready"


def a_reading_cut_short_teaches_the_queue_nothing():
    d = server(tts_flags=("--speech-cut",))
    before = d["sup"].queue.snapshot()["0"]["expect_s"]["read-aloud"]["call"]
    try:
        read(d["port"], "Cut me off.")
        raise AssertionError("the cut reading came whole")
    except http.client.IncompleteRead as e:  # the caller sees the sound end short
        assert 0 < len(e.partial) < 4 * 9600, len(e.partial)  # two pieces of four
    assert wait_for(lambda: not d["sup"].queue.snapshot()["0"]["running"], within=2)
    assert d["sup"].queue.snapshot()["0"]["expect_s"]["read-aloud"]["call"] == before, "a cut reading teaches it nothing"


try:
    timed(a_call_that_ends_badly_gives_its_place_back)
    timed(an_engine_that_fails_is_told_at_once_within_its_retry_gap)
    timed(a_server_that_stops_answers_the_waiting_call)
    timed(a_freed_card_that_reads_full_a_moment_longer_is_waited_for)
    timed(an_unloaded_engine_that_still_holds_memory_is_stopped_when_the_card_needs_it)
    timed(a_reading_cut_short_teaches_the_queue_nothing)
finally:
    stop_all()
print("model server GPU queue failure checks: ok")
