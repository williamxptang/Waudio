#!/usr/bin/env python3
"""The model server's supervisor (backend/waudio/modelserver/supervisor.py), admission and memory, with stand-in
engines (standin_engine.py): a load the ledger refuses starts nothing, is "refused" in the status file and names who
holds the memory; the watch writes a crash down even while another engine is still starting; an engine still starting
keeps its memory reserved, so does a load back (which blocks neither the watch nor the status), and so does an engine
being ended; a refused load back says why; a slow admission (nvidia-smi) never holds up the status.

  python3 backend/tests/test_modelserver_supervisor.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, signal, sys, threading, time
import waits
from waits import realtime
from modelserver_kit import (HERE, ROOT, SCRATCH, alive, cli, http_engine, made,
                             setup, timed, toml, wait_for)
import psutil
from waudio.modelserver import engine as engine_module
import waudio.modelserver.__main__ as main_module


def a_refused_load_starts_nothing_says_refused_and_names_the_holder():
    cfg, sup, free, status = setup({"llm": http_engine(device="gpu", gpu_mib=7300),
                                    "read-aloud": http_engine(device="gpu", gpu_mib=4300, autostart=False)})
    ok, why = sup.ensure("llm")
    assert ok, why
    free["gpu"] = 8192 - 7300  # what the LLM left
    ok, why = sup.ensure("read-aloud")
    assert not ok and "llm" in why and "4300" in why, why
    assert sup.engines["read-aloud"].pid is None
    st = json.load(open(status))["engines"]
    assert st["read-aloud"]["state"] == "refused" and st["read-aloud"]["reason"] == why, st["read-aloud"]
    assert st["llm"]["state"] == "ready", st
    sup.stop_all()


def the_watch_writes_a_crash_down_even_while_another_engine_starts():
    cfg, sup, free, status = setup({"dictation": http_engine("--crash-after", "0.6"),
                                    "slow": http_engine("--start-s", "2.5", autostart=False)})
    ok, why = sup.ensure("dictation")
    assert ok, why
    starter = threading.Thread(target=sup.ensure, args=("slow",))
    starter.start()  # 2.5 s to start; the watch must not wait for it
    seen = wait_for(lambda: sup.watch_once()["dictation"] == "failed", within=2.0)
    assert seen, "the crash was seen"
    if realtime("the crash seen while the other engine still starts (its 2.5 s start)"):
        assert sup.engines["slow"].state == "starting", "the crash was seen while the other engine still started"
    st = json.load(open(status))["engines"]["dictation"]
    assert st["state"] == "failed" and "exit code 3" in st["reason"], st
    starter.join(10 * waits.SLOW)
    assert sup.engines["slow"].state == "ready", sup.engines["slow"].reason
    sup.stop_all()


def an_engine_still_starting_keeps_its_memory_reserved():
    cfg, sup, free, status = setup({"llm": http_engine("--start-s", "1.5", device="gpu", gpu_mib=3000),
                                    "read-aloud": http_engine(device="gpu", gpu_mib=4300, autostart=False)})
    free["gpu"] = 7000  # the LLM hasn't taken any of its memory yet while it starts
    starter = threading.Thread(target=sup.ensure, args=("llm",))
    starter.start()
    assert wait_for(lambda: sup.engines["llm"].state == "starting", within=2)
    ok, why = sup.ensure("read-aloud")  # 7000 - 3000 reserved - 4300 < the margin
    assert not ok and "GPU" in why, why
    starter.join(10)
    sup.stop_all()


def a_load_back_keeps_its_memory_reserved_and_blocks_nothing():
    """While an unloaded engine loads back (2 s): another GPU engine is refused (the load's memory is reserved, though
    the GPU doesn't show it taken yet), and the watch still writes a crash down."""
    cfg, sup, free, status = setup({
        "read-aloud": http_engine("--load-s", "2", device="gpu", gpu_mib=4300, autostart=False, start_timeout_s=5,
                                  unload="/v1/unload", load="/v1/load", unload_timeout_s=2),
        "llm": http_engine(device="gpu", gpu_mib=4300, autostart=False),
        "dictation": http_engine("--crash-after", "0.3")})
    free["gpu"] = 7000  # what the GPU shows: the load hasn't taken its memory yet
    for n in ("read-aloud", "dictation"):
        ok, why = sup.ensure(n)
        assert ok, why
    assert sup.unload("read-aloud") == "unloaded"
    loader = threading.Thread(target=sup.ensure, args=("read-aloud",))
    loader.start()
    try:
        assert wait_for(lambda: not alive(sup.engines["dictation"].pid), within=2)
        ok, why = sup.ensure("llm")  # 7000 - 4300 reserved < 4300 + the margin
        assert not ok and "GPU" in why, why
        watcher = threading.Thread(target=sup.watch_once)
        watcher.start()
        watcher.join(1.0)
        st = json.load(open(status))["engines"]
        assert st["dictation"]["state"] == "failed" and st["read-aloud"]["state"] == "loading", st
    finally:
        loader.join(10)
    assert sup.engines["read-aloud"].state == "ready", sup.engines["read-aloud"].reason
    sup.stop_all()


def an_engine_being_ended_still_counts_its_memory():
    """A GPU engine that never got ready is ended (2 s grace for its stubborn child): until it is gone, another GPU
    engine that would only fit in its memory is refused."""
    cfg, sup, free, status = setup({"llm": http_engine("--hang", "--child", device="gpu", gpu_mib=3000, start_timeout_s=1),
                                    "read-aloud": http_engine(device="gpu", gpu_mib=4300, autostart=False)})
    free["gpu"] = 7000  # the GPU shows the hung LLM's memory as free (it took little of it)
    starter = threading.Thread(target=sup.ensure, args=("llm",))
    starter.start()
    try:
        assert wait_for(lambda: sup.engines["llm"].ending, within=3)
        ok, why = sup.ensure("read-aloud")  # 7000 - 3000 (still held while it is ended) < 4300 + the margin
        assert not ok and "GPU" in why, why
    finally:
        starter.join(10)
    ok, why = sup.ensure("read-aloud")  # gone now: it fits
    assert ok, why
    sup.stop_all()


def a_refused_load_back_says_why_in_the_status():
    cfg, sup, free, status = setup({"read-aloud": http_engine(device="gpu", gpu_mib=4300, autostart=False,
                                                              unload="/v1/unload", load="/v1/load", unload_timeout_s=2)})
    ok, why = sup.ensure("read-aloud")
    assert ok, why
    assert sup.unload("read-aloud") == "unloaded"
    free["gpu"] = 1000
    ok, why = sup.ensure("read-aloud")
    assert not ok and "GPU" in why, why
    st = json.load(open(status))["engines"]["read-aloud"]
    assert st["state"] == "unloaded" and "refused" in st["reason"] and "GPU" in st["reason"], st
    sup.stop_all()


def a_slow_admission_never_holds_up_the_status():
    """nvidia-smi can take seconds (5 s limit) when the GPU is in trouble: while one start's admission waits for it, the
    watch still writes another engine's crash down."""
    cfg, sup, free, status = setup({"dictation": http_engine("--crash-after", "0.3"),
                                    "read-aloud": http_engine(device="gpu", gpu_mib=4300, autostart=False)})
    ok, why = sup.ensure("dictation")
    assert ok, why
    slow = threading.Event()
    quick = sup.ledger.gpu_free

    def gpu_free(card=0):  # slow only for the admission (the thread named "admitting")
        if slow.is_set() and threading.current_thread().name == "admitting":
            slow.clear()  # once: the admission's reading
            time.sleep(3)
        return quick(card)
    sup.ledger.gpu_free = gpu_free
    slow.set()
    admitting = threading.Thread(target=sup.ensure, args=("read-aloud",), name="admitting")
    assert wait_for(lambda: not alive(sup.engines["dictation"].pid), within=2)
    admitting.start()
    try:
        time.sleep(0.3)  # the admission is waiting for "nvidia-smi"
        watcher = threading.Thread(target=sup.watch_once)
        t = time.monotonic()
        watcher.start()
        watcher.join(1.5)
        st = json.load(open(status))["engines"]
        assert st["dictation"]["state"] == "failed", (st, time.monotonic() - t)
    finally:
        admitting.join(10)
    sup.stop_all()


try:
    timed(a_refused_load_starts_nothing_says_refused_and_names_the_holder)
    timed(the_watch_writes_a_crash_down_even_while_another_engine_starts)
    timed(an_engine_still_starting_keeps_its_memory_reserved)
    timed(a_load_back_keeps_its_memory_reserved_and_blocks_nothing)
    timed(an_engine_being_ended_still_counts_its_memory)
    timed(a_refused_load_back_says_why_in_the_status)
    timed(a_slow_admission_never_holds_up_the_status)
finally:
    for s in made:
        s.stop_all()
print("model server supervisor checks: ok")
