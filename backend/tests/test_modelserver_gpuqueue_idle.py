#!/usr/bin/env python3
"""An idle GPU card emptied (backend/waudio/modelserver/gpuqueue.py; stand-ins from gpuqueue_kit.py): once nothing has
run or waited on the card for the owner's idle time, every GPU engine on it is stopped, and only a call loads one again;
the owner's "unload now" stops an engine the same way and nothing brings it back; a pinned engine stays; the idle time
is the owner's (set from the Mac, kept in gpu.json and read at start; below 0: never); the idle thread lives through a
surprise; a pin on an engine that has failed is let go.

  python3 backend/tests/test_modelserver_gpuqueue_idle.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, time
from pathlib import Path
from modelserver_kit import SCRATCH, timed, wait_for
from gpuqueue_kit import call, chat, read, server, stop_all
from waudio.modelserver import config, gpuqueue


def state(d, n="llm"):
    return d["sup"].engines[n].state


def an_idle_card_is_emptied_and_only_a_call_loads_it_again():
    d = server(gpu_free_after_s=0.5)
    assert wait_for(lambda: state(d) == "stopped", within=4), state(d)
    assert "idle" in d["sup"].engines["llm"].reason, d["sup"].engines["llm"].reason  # said why
    assert d["sup"].queue.snapshot()["0"]["freed"] == {"llm": "idle"}
    time.sleep(1.5)
    assert state(d) == "stopped", "nothing but a call loads it again"
    assert call(d["port"], "POST", "/gpu", {"free_after": -1})["status"] == 200  # not emptied again while this looks
    assert state(d) == "stopped"
    assert chat(d["port"], "Back on.")["status"] == 200
    assert state(d) == "ready" and d["sup"].queue.snapshot()["0"]["freed"] == {}


def the_owners_unload_empties_the_engine_and_nothing_brings_it_back():
    d = server(gpu_free_after_s=-1)  # never by idle: only the owner's word empties it here
    p = d["port"]
    assert call(p, "POST", "/gpu", {"free": "llm"})["status"] == 200
    assert state(d) == "stopped", state(d)
    time.sleep(1.5)
    assert state(d) == "stopped" and d["sup"].queue.snapshot()["0"]["freed"] == {"llm": "owner"}
    # an engine that can unload is stopped all the same: an unloaded process still holds some of the card
    assert read(p, "Hello there.")["status"] == 200 and state(d, "read-aloud") == "ready"
    assert call(p, "POST", "/gpu", {"free": "read-aloud"})["status"] == 200
    assert state(d, "read-aloud") == "stopped", state(d, "read-aloud")


def a_pinned_engine_stays_on_an_idle_card():
    d = server(gpu_free_after_s=-1)  # pinned first, then the card may be emptied when idle
    assert call(d["port"], "POST", "/gpu", {"pin": "llm"})["status"] == 200
    assert call(d["port"], "POST", "/gpu", {"free_after": 0.3})["status"] == 200
    time.sleep(1.5)
    assert state(d) == "ready", state(d)


def the_idle_time_is_the_owners_and_kept():
    d = server(gpu_free_after_s=-1)
    p = d["port"]
    for bad in ("soon", True, None):
        assert call(p, "POST", "/gpu", {"free_after": bad})["status"] == 400, bad
    assert call(p, "POST", "/gpu", {"free_after": 0.3})["status"] == 200
    assert wait_for(lambda: state(d) == "stopped", within=3), state(d)
    status_file = d["sup"].cfg.status_file
    assert config.kept_gpu(status_file) == {"free_after_s": 0.3}, "kept for the next start"
    assert call(p, "POST", "/gpu", {"free_after": -5})["status"] == 200  # never
    assert chat(p, "On again.")["status"] == 200
    time.sleep(1.2)
    assert state(d) == "ready", "never emptied by idle now"
    # read at start: the owner's choice wins over the settings file's
    folder = SCRATCH / f"kept-{time.time_ns()}"
    folder.mkdir()
    (folder / config.GPU_FILE).write_text(json.dumps({"free_after_s": 3600}))
    d2 = server(gpu_free_after_s=0.5, status_file=str(folder / "status.json"))
    assert d2["sup"].queue.free_after_s == 3600.0


def the_idle_thread_lives_through_a_surprise():
    d = server(gpu_free_after_s=-1)
    q = d["sup"].queue
    real, broke = q.free_now, []

    def surprise(name, why="owner", idle_after=None):
        if why == "idle" and not broke:
            broke.append(1)
            raise RuntimeError("a surprise")
        return real(name, why, idle_after)
    q.free_now = surprise
    kept, gpuqueue.RETRY_AGAIN_S = gpuqueue.RETRY_AGAIN_S, 0.2  # tried again after its (short) back-off
    try:
        assert call(d["port"], "POST", "/gpu", {"free_after": 0.2})["status"] == 200
        assert wait_for(lambda: broke and state(d) == "stopped", within=5), (broke, state(d))
    finally:
        gpuqueue.RETRY_AGAIN_S = kept


def a_pin_on_an_engine_that_fails_is_let_go():
    d = server(("--crash-after", "1.0"))
    p = d["port"]
    assert call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200
    assert wait_for(lambda: state(d) == "failed", within=6), state(d)
    assert read(p, "No longer pinned.")["status"] == 200
    assert d["sup"].queue.snapshot()["0"]["pinned"] is None


try:
    timed(an_idle_card_is_emptied_and_only_a_call_loads_it_again)
    timed(the_owners_unload_empties_the_engine_and_nothing_brings_it_back)
    timed(a_pinned_engine_stays_on_an_idle_card)
    timed(the_idle_time_is_the_owners_and_kept)
    timed(the_idle_thread_lives_through_a_surprise)
    timed(a_pin_on_an_engine_that_fails_is_let_go)
finally:
    stop_all()
print("model server GPU queue idle checks: ok")
