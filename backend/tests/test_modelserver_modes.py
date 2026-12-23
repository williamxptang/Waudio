#!/usr/bin/env python3
"""An engine's modes on the model server (backend/waudio/modelserver/config.py, gpuqueue.py; stand-ins from gpuqueue_kit.py):
the owner's mode for the LLM (lite / fast) waits for the running call, then the LLM runs in it (never mid-answer); a
wrong mode is refused plainly; a choice made during a change is where it ends; a call during a change waits for it; a
resting LLM stays resting through a change, a sleeping one is ended (never woken). (What is kept and named:
test_modelserver_modes_kept.py.)

  python3 backend/tests/test_modelserver_modes.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, threading, time
from modelserver_kit import SCRATCH, timed, wait_for
from gpuqueue_kit import call, chat, read, server, stop_all



def choice(q):
    """The LLM's mode status without its models (what each choice runs: test_modelserver_config names them)."""
    return {k: v for k, v in q.modes()["llm"].items() if k != "models"}

def a_mode_change_waits_for_the_running_call_then_the_llm_runs_in_it():
    pids = {m: SCRATCH / f"mode-{m}-{time.time_ns()}.pid" for m in ("lite", "fast")}
    d = server(llm_modes={m: ("--pidfile", str(f)) for m, f in pids.items()}, held=True)
    p, q = d["port"], d["sup"].queue
    assert q.modes()["llm"]["mode"] == "lite" and wait_for(pids["lite"].exists, within=5)
    got = {}
    running = threading.Thread(target=lambda: got.update(chat(p, "a long answer")), daemon=True)
    running.start()
    assert wait_for(lambda: q.snapshot()["0"]["running"].get("llm"), within=5)
    asked = call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})
    assert asked["status"] == 200 and json.loads(asked["body"])["when"] == "next idle", asked["body"]
    time.sleep(0.5)
    assert choice(q) == {"mode": "lite", "modes": {"lite": "the lite way", "fast": "the fast way"},
                                "next": "fast", "problem": None}, "never mid-answer"
    d["let_go"]()
    running.join(10)
    assert got.get("status") == 200, got  # the answer whole
    assert wait_for(lambda: q.modes()["llm"]["mode"] == "fast" and pids["fast"].exists()
                    and d["sup"].engines["llm"].state == "ready"
                    and q.modes()["llm"]["next"] is None, within=10), q.modes()  # the change ended (its slots back too)
    st = json.loads(call(p, "GET", "/status")["body"])
    assert st["modes"]["llm"]["mode"] == "fast" and st["modes"]["llm"]["next"] is None, st["modes"]


def a_wrong_mode_is_refused_plainly():
    d = server(llm_modes={"lite": (), "fast": ()})
    p = d["port"]
    bad = [{"mode": {"llm": "turbo"}}, {"mode": {"read-aloud": "fast"}}, {"mode": "fast"}, {"mode": {"llm": 1}},
           {"mode": {"llm": "fast", "read-aloud": "x"}}]
    assert bad
    for body in bad:
        assert call(p, "POST", "/gpu", body)["status"] == 400, body
    assert d["sup"].queue.modes()["llm"]["next"] is None


def a_choice_made_during_a_change_is_where_it_ends():
    d = server(llm_modes={"lite": (), "fast": ()})  # the LLM stand-in starts in 1.1 s: the change takes a moment
    p, q = d["port"], d["sup"].queue
    assert call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})["status"] == 200
    assert wait_for(lambda: q.changing.get("llm") == "fast", within=5), "the change began"
    back = call(p, "POST", "/gpu", {"mode": {"llm": "lite"}})
    assert json.loads(back["body"])["when"] == "next idle", back["body"]  # never "stays": it is on its way to fast
    assert wait_for(lambda: choice(q) == {"mode": "lite", "modes": q.modes()["llm"]["modes"], "next": None, "problem": None}
                    and d["sup"].engines["llm"].state == "ready", within=15), q.modes()


def a_call_during_a_change_waits_for_it():
    d = server(llm_modes={"lite": (), "fast": ()})
    p, q = d["port"], d["sup"].queue
    assert call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})["status"] == 200
    assert wait_for(lambda: (q.snapshot()["0"]["switching"] or "").startswith("changing llm"), within=5)
    got = chat(p, "asked mid-change")
    assert got["status"] == 200 and q.modes()["llm"]["mode"] == "fast", (got["status"], q.modes())  # answered by fast


def a_resting_llm_stays_resting_through_a_change():
    d = server(llm_modes={"lite": (), "fast": ()})
    p, q = d["port"], d["sup"].queue
    assert call(p, "POST", "/gpu", {"free": "llm"})["status"] == 200
    assert call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})["status"] == 200
    assert wait_for(lambda: q.modes()["llm"]["mode"] == "fast", within=10)
    assert d["sup"].engines["llm"].state == "stopped", "it starts in fast when it is next asked, not now"


def a_sleeping_llm_is_ended_by_a_change_never_woken():
    d = server(llm={"unload": "/v1/unload", "load": "/v1/load"}, llm_modes={"lite": (), "fast": ()})
    p, q = d["port"], d["sup"].queue
    assert read(p, "Make room.")["status"] == 200  # read-aloud needs the card: the LLM sleeps (the owner's unload stops it)
    assert wait_for(lambda: d["sup"].engines["llm"].state == "unloaded", within=5), d["sup"].engines["llm"].state
    assert call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})["status"] == 200
    assert wait_for(lambda: q.modes()["llm"]["mode"] == "fast", within=10)
    assert d["sup"].engines["llm"].state == "stopped", "its old-mode process ended; the next call starts fast"


try:
    timed(a_mode_change_waits_for_the_running_call_then_the_llm_runs_in_it)
    timed(a_wrong_mode_is_refused_plainly)
    timed(a_choice_made_during_a_change_is_where_it_ends)
    timed(a_call_during_a_change_waits_for_it)
    timed(a_resting_llm_stays_resting_through_a_change)
    timed(a_sleeping_llm_is_ended_by_a_change_never_woken)
finally:
    stop_all()
print("model server mode checks: ok")
