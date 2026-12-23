#!/usr/bin/env python3
"""The GPU queue with an LLM that can sleep (llama-server's context sleep: POST /sleep frees most of the card and keeps
the model; a real request wakes it, answered only once it is back; backend/waudio/modelserver/gpuqueue.py, engine.py;
stand-ins from gpuqueue_kit.py): a wake that takes longer than a quick request still wakes the engine, and a server
that stops meanwhile stops at once; a sleeping engine whose state can't be read stays asleep (never given a call that
would wake it beside another); it wakes beside an unloaded engine that still holds memory by stopping that one.

  python3 backend/tests/test_modelserver_gpuqueue_sleep.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import ASLEEP_MIB, chat, read, server, stop_all
from waudio.modelserver.front import WAIT_HEADER


def a_sleeping_engine_whose_state_cant_be_read_stays_asleep():
    d = server(("--sleepy", "--props-fail"),
               llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                    "unloaded_gpu_mib": ASLEEP_MIB})
    assert read(d["port"], "Put it to sleep.")["status"] == 200
    time.sleep(1.0)  # five health checks, each unable to read its sleep state
    assert d["sup"].engines["llm"].state == "unloaded", d["sup"].engines["llm"].state


def a_server_that_stops_during_a_wake_stops_at_once():
    d = server(("--sleepy", "--wake-s", "8"),
               llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                    "unloaded_gpu_mib": ASLEEP_MIB, "start_timeout_s": 12})
    assert read(d["port"], "Put it to sleep.")["status"] == 200
    threading.Thread(target=lambda: chat(d["port"], "wake up", headers={WAIT_HEADER: "20"}), daemon=True).start()
    assert wait_for(lambda: d["sup"].engines["llm"].state == "loading", within=3)
    t = time.monotonic()
    d["sup"].abort.set()
    assert wait_for(lambda: d["sup"].engines["llm"].state != "loading", within=2), "the wake stopped waiting"
    assert time.monotonic() - t < 2


def a_sleeping_llm_wakes_beside_an_unloaded_engine_that_still_holds_memory():
    # asleep the LLM keeps 2300 MiB; read-aloud unloaded keeps 900: the wake's 5100 + 300 don't fit until it is stopped
    d = server(("--sleepy",), tts={"unloaded_gpu_mib": 900},
               llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                    "unloaded_gpu_mib": ASLEEP_MIB})
    assert read(d["port"], "Beside the sleeping LLM.")["status"] == 200
    back = chat(d["port"], "wake up")
    assert back["status"] == 200, back["body"][:200]
    assert d["sup"].engines["llm"].state == "ready" and d["sup"].engines["read-aloud"].state == "stopped"


def a_slow_wake_still_wakes():
    d = server(("--sleepy", "--wake-s", "6"),  # longer than a quick request's 5 s
               llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                    "unloaded_gpu_mib": ASLEEP_MIB, "start_timeout_s": 10})
    p, llm = d["port"], d["sup"].engines["llm"]
    assert read(p, "Put it to sleep.")["status"] == 200 and llm.state == "unloaded"
    woke = chat(p, "wake up", headers={WAIT_HEADER: "15"})
    assert woke["status"] == 200 and llm.state == "ready", (woke["status"], llm.state, llm.reason)


try:
    timed(a_sleeping_engine_whose_state_cant_be_read_stays_asleep)
    timed(a_server_that_stops_during_a_wake_stops_at_once)
    timed(a_sleeping_llm_wakes_beside_an_unloaded_engine_that_still_holds_memory)
    timed(a_slow_wake_still_wakes)
finally:
    stop_all()
print("model server GPU queue sleep checks: ok")
