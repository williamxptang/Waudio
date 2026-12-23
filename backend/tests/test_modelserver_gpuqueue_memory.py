#!/usr/bin/env python3
"""The GPU queue and what the LLM keeps across a switch (backend/waudio/modelserver/gpuqueue.py; stand-ins from
gpuqueue_kit.py): every prompt slot is saved before the LLM is freed, and only the one that held a prompt is restored,
after the switch back and before the next call; an LLM that can sleep (context sleep) is put to sleep, not stopped,
with read-aloud beside it, and is woken in place by a real request; the owner's pinned LLM, asleep, is never stopped
to make room.

  python3 backend/tests/test_modelserver_gpuqueue_memory.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import ASLEEP_MIB, CARD_MIB, call, calls, chat, read, server, stop_all


def slotted():
    d = server(("--slot-files",), llm={"keep_slots": True})
    p = d["port"]
    assert chat(p, "a long prompt")["status"] == 200
    assert read(p, "A switch.")["status"] == 200
    assert chat(p, "the same prompt again")["status"] == 200
    got = calls(d)
    return d, got, next(c for c in got if c["path"] == "/v1/audio/speech")


def every_slot_is_saved_before_a_switch():
    d, got, reading = slotted()
    saves = [c for c in got if "action=save" in c["path"]]
    total = json.loads(call(d["sup"].engines["llm"].spec.port, "GET", "/props")["body"])["total_slots"]
    assert len(saves) == total and all(c["at"] < reading["at"] for c in saves), saves


def only_the_slot_that_held_a_prompt_comes_back_after_the_switch():
    d, got, reading = slotted()
    restores = [c for c in got if "action=restore" in c["path"]]
    assert [c["path"].split("?")[0] for c in restores] == ["/slots/0"], restores
    again = [c for c in got if c["path"] == "/v1/chat/completions"][-1]
    assert reading["at"] < restores[0]["at"] < again["at"], "restored after the switch back, before the next call"


def sleepy():
    return server(("--sleepy", "--wake-s", "0.2"),
                  llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                       "unloaded_gpu_mib": ASLEEP_MIB})


def an_llm_that_can_sleep_sleeps_with_read_aloud_beside_it():
    d = sleepy()
    p, llm = d["port"], d["sup"].engines["llm"]
    pid = llm.pid
    assert read(p, "Beside the sleeping LLM.")["status"] == 200
    assert llm.state == "unloaded" and llm.pid == pid, (llm.state, "put to sleep, not stopped")
    assert d["sup"].engines["read-aloud"].state == "ready" and d["peak"]["mib"] <= CARD_MIB, d["peak"]


def a_sleeping_llm_is_woken_in_place_by_a_real_request():
    d = sleepy()
    p, llm = d["port"], d["sup"].engines["llm"]
    pid = llm.pid
    assert read(p, "Beside the sleeping LLM.")["status"] == 200
    woke = chat(p, "wake up")
    assert woke["status"] == 200 and llm.pid == pid, "woken in place"
    assert any(c["path"] == "/tokenize" for c in calls(d)), "woken by a real request"


def a_pinned_llm_asleep_is_never_stopped_to_make_room():
    """The owner pinned the LLM; it fell asleep by itself (llama-server's own idle sleep), so it holds only its sleeping
    memory; read-aloud doesn't fit beside it even so: the LLM is kept as it is, and read-aloud is refused."""
    d = server(("--sleepy",), tts={"gpu_mib": 6500},  # 2300 asleep + 6500 > the 8 GB card
               llm={"unload": "/sleep", "load": '/tokenize {"content":"x"}', "loaded": "/props !is_sleeping",
                    "unloaded_gpu_mib": ASLEEP_MIB})
    p, llm = d["port"], d["sup"].engines["llm"]
    assert call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200
    pid = llm.pid
    assert call(llm.spec.port, "POST", "/sleep", {})["status"] == 200  # its own idle sleep
    assert wait_for(lambda: llm.state == "unloaded", within=5), llm.state
    assert read(p, "No room beside it.")["status"] == 503
    assert llm.state == "unloaded" and llm.pid == pid, (llm.state, "kept asleep, never stopped")


try:
    timed(every_slot_is_saved_before_a_switch)
    timed(only_the_slot_that_held_a_prompt_comes_back_after_the_switch)
    timed(an_llm_that_can_sleep_sleeps_with_read_aloud_beside_it)
    timed(a_sleeping_llm_is_woken_in_place_by_a_real_request)
    timed(a_pinned_llm_asleep_is_never_stopped_to_make_room)
finally:
    stop_all()
print("model server GPU queue memory checks: ok")
