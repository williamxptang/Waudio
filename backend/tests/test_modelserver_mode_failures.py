#!/usr/bin/env python3
"""An engine's mode that won't start, on the model server (backend/waudio/modelserver/gpuqueue.py; stand-ins from
gpuqueue_kit.py): the LLM that didn't start again in its new mode is said in the model server's modes (the LLM page shows it),
until it starts fine.

  python3 backend/tests/test_modelserver_mode_failures.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import time
from modelserver_kit import SCRATCH, timed, wait_for
from gpuqueue_kit import call, chat, server, stop_all


def a_mode_that_wont_start_is_said():
    d = server(llm_modes={"lite": (), "fast": ("--die-starting", "0.2")})
    p, q = d["port"], d["sup"].queue
    assert chat(p, "wake")["status"] == 200  # running in lite
    call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})
    assert wait_for(lambda: q.modes()["llm"]["problem"], within=10), q.modes()
    said = q.modes()["llm"]["problem"]
    assert said.startswith("It didn't start again in fast") and "exit" not in said and "code" not in said, said


def a_good_start_since_clears_a_mode_problem():
    once = SCRATCH / f"die-once-{time.time_ns()}"
    d = server(llm_modes={"lite": (), "fast": ("--die-starting-once", str(once))})
    p, q = d["port"], d["sup"].queue
    assert chat(p, "wake")["status"] == 200
    call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})
    assert wait_for(lambda: q.modes()["llm"]["problem"], within=10), q.modes()
    assert chat(p, "again")["status"] == 200  # fast starts fine this time
    assert q.modes()["llm"]["problem"] is None, q.modes()


try:
    timed(a_mode_that_wont_start_is_said)
    timed(a_good_start_since_clears_a_mode_problem)
finally:
    stop_all()
print("model server mode failure checks: ok")
