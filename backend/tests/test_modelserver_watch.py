#!/usr/bin/env python3
"""The model server's watch and stop (backend/waudio/modelserver/supervisor.py), with stand-in engines: engines are
checked at the same time, and the status file says "failed" while one is still being ended; every engine is stopped at
once; a model worker (OCR's kind) is an engine, and one that freezes is failed; a stop reaches a worker still
loading its model, and waits for an engine still being ended; the running server (its own watch) writes a crash down by itself; one
engine's surprise at start doesn't take the server down.

  python3 backend/tests/test_modelserver_watch.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, signal, sys, threading, time
from modelserver_kit import (HERE, ROOT, SCRATCH, alive, cli, http_engine, made,
                             setup, timed, toml, wait_for)
import psutil
from waudio.modelserver import engine as engine_module
import waudio.modelserver.__main__ as main_module


def engines_are_checked_at_the_same_time_and_failed_is_written_before_the_kill():
    """Two engines crash; the first one's children ignore SIGTERM (its kill takes the 2 s grace). One second into the
    watch round both are written down as failed, and the first one's stubborn child is still being ended."""
    cfg, sup, free, status = setup({"a": http_engine("--crash-after", "0.3", "--child"),
                                    "b": http_engine("--crash-after", "0.3")})
    for n in ("a", "b"):
        ok, why = sup.ensure(n)
        assert ok, why
    a_pid = sup.engines["a"].pid
    assert wait_for(lambda: not alive(a_pid) and not alive(sup.engines["b"].pid), within=2)
    watcher = threading.Thread(target=sup.watch_once)
    watcher.start()
    time.sleep(1.0)
    st = json.load(open(status))["engines"]
    still_ending = sup.engines["a"].ending
    watcher.join(10)
    assert st["a"]["state"] == "failed" and st["b"]["state"] == "failed", st
    assert still_ending, "a's kill was still going (the 2 s grace)"
    assert json.load(open(status))["engines"]["a"]["ending"] is False, "the file says it's over once it is"
    sup.stop_all()


def stopping_ends_every_engine_at_once():
    """Three engines, each with a child that ignores SIGTERM (only the SIGKILL after the 2 s grace ends it): stopped
    one after another that is over 6 s, at once a little over 2 s."""
    cfg, sup, free, status = setup({n: http_engine("--child") for n in ("a", "b", "c")})
    for n in ("a", "b", "c"):
        ok, why = sup.ensure(n)
        assert ok, why
    t = time.monotonic()
    sup.stop_all()
    took = time.monotonic() - t
    assert all(e.state == "stopped" for e in sup.engines.values())
    assert took < 4, took


def a_model_worker_is_an_engine_and_a_frozen_one_fails():
    worker = {"kind": "worker", "worker": {"kind": "echo"}, "device": "cpu", "ram_mib": 10, "start_timeout_s": 20,
              "cmd": [sys.executable, str(HERE / "standin_worker.py")]}
    cfg, sup, free, status = setup({"ocr": worker})
    ok, why = sup.ensure("ocr")
    assert ok, why
    e = sup.engines["ocr"]
    pid = e.pid
    assert e.state == "ready" and pid and alive(pid)
    assert sup.watch_once()["ocr"] == "ready"
    sup.stop("ocr")
    assert e.state == "stopped" and wait_for(lambda: not alive(pid), within=5)

    usual = engine_module.WORKER_SILENT_S
    engine_module.WORKER_SILENT_S = 1.5  # the limit, shortened for the check (the code reads it at each check)
    try:
        ok, why = sup.ensure("ocr")
        assert ok, why
        pid = e.pid
        os.kill(pid, signal.SIGSTOP)  # frozen: no more "alive"
        assert wait_for(lambda: sup.watch_once()["ocr"] == "failed", within=6), e.state
        assert "no word" in e.reason, e.reason
        assert wait_for(lambda: not alive(pid), within=8), "a frozen worker is ended, its memory back"
    finally:
        engine_module.WORKER_SILENT_S = usual
        sup.stop_all()


def a_stop_reaches_a_worker_still_loading_its_model():
    """A worker whose model takes 20 s to load: the server stops 1 s in; the start gives up at once, its process is
    gone, and nothing waits out the 20 s."""
    worker = {"kind": "worker", "worker": {"kind": "echo"}, "device": "cpu", "ram_mib": 10, "start_timeout_s": 30,
              "cmd": [sys.executable, str(HERE / "standin_worker.py")], "env": {"STANDIN_START_S": "20"}}
    cfg, sup, free, status = setup({"ocr": worker})
    starter = threading.Thread(target=sup.ensure, args=("ocr",))
    starter.start()
    assert wait_for(lambda: sup.engines["ocr"].state == "starting", within=2)
    time.sleep(1.0)
    kids = psutil.Process().children(recursive=True)
    assert kids, "the worker's process is up"
    t = time.monotonic()
    sup.stop_all()
    starter.join(15)
    assert time.monotonic() - t < 5 and not starter.is_alive(), time.monotonic() - t
    e = sup.engines["ocr"]
    assert e.state == "stopped" and "starting" in e.reason, (e.state, e.reason)
    assert wait_for(lambda: not any(alive(k.pid) for k in kids), within=3)
    assert json.load(open(status))["server"]["unfinished"] == []


def a_stop_waits_for_an_engine_still_being_ended():
    """An engine crashed and its stubborn child is in its 2 s grace: a stop of everything that comes now waits for it,
    so nothing of it is left when the stop returns."""
    pidfile = SCRATCH / f"ending-{time.monotonic_ns()}.pid"  # the stand-in's pids, written before it can crash
    cfg, sup, free, status = setup({"a": http_engine("--crash-after", "0.3", "--child", "--pidfile", str(pidfile))})
    ok, why = sup.ensure("a")
    assert ok, why
    leader, *group = map(int, pidfile.read_text().split())
    assert group, "the stand-in's children"
    assert wait_for(lambda: not alive(leader), within=2)
    watcher = threading.Thread(target=sup.watch_once)
    watcher.start()
    assert wait_for(lambda: sup.engines["a"].ending, within=2)
    sup.stop_all()
    gone = wait_for(lambda: not any(alive(p) for p in group), within=0.5)  # (a moment: a killed process the kernel no
    watcher.join(10)                                                   # longer counts may still be ending)
    assert gone, [p for p in group if alive(p)]


class LateKill:
    """os as the engine sees it, with a SIGKILL that lands 2 s after it is sent (a busy machine: a killed process still
    shows a while after the signal)."""

    def __getattr__(self, name):
        return getattr(os, name)

    def killpg(self, pgid, sig):
        if sig != signal.SIGKILL:
            return os.killpg(pgid, sig)

        def land():
            try:
                os.killpg(pgid, sig)
            except (ProcessLookupError, PermissionError):  # (gone, or only its zombies left)
                pass
        threading.Timer(2, land).start()


def a_stop_returns_only_once_its_killed_group_is_gone():
    """An engine whose children outlast the grace (they ignore SIGTERM) is SIGKILLed; the stop returns only once the
    kernel has taken every member, however late the signal lands. (Without the wait for the group: its leader leaves on
    SIGTERM, so the stop's wait for the leader returns at once, and the children still run when the stop returns, until
    the late signal lands 2 s on.)"""
    pidfile = SCRATCH / f"late-kill-{time.monotonic_ns()}.pid"
    cfg, sup, free, status = setup({"a": http_engine("--child", "--pidfile", str(pidfile))})
    ok, why = sup.ensure("a")
    assert ok, why
    _, *group = map(int, pidfile.read_text().split())
    assert group, "the stand-in's children"
    engine_module.os = LateKill()
    try:
        sup.stop_all()
    finally:
        engine_module.os = os
    # gone when the stop returns, or a moment after (one the kernel no longer counts may still be ending): never only
    # once the late signal lands
    assert wait_for(lambda: not any(alive(p) for p in group), within=0.5), [p for p in group if alive(p)]

def the_running_server_writes_a_crash_down_by_itself():
    """The server as it runs (its own watch, no hand-driven rounds): a crash is in the status file within a watch
    round or so."""
    cfg, sup, free, status = setup({"a": http_engine("--crash-after", "0.5")})
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == "ready", within=5)
        pid = sup.engines["a"].pid
        assert wait_for(lambda: not alive(pid), within=2)
        died = time.monotonic()
        assert wait_for(lambda: json.load(open(status))["engines"]["a"]["state"] == "failed",
                        within=cfg.check_every_s + 1.5), json.load(open(status))["engines"]["a"]
        assert "exit code 3" in json.load(open(status))["engines"]["a"]["reason"]
    finally:
        stop.set()
        t.join(20)


def one_engines_surprise_doesnt_take_the_server_down():
    """An unexpected error while one autostart engine starts: that engine is failed with the error, the next one still
    starts, and the server keeps running."""
    cfg, sup, free, status = setup({"b": http_engine(), "a": http_engine()})
    admit = sup.ledger.admit

    def admit_or_break(spec, *args, **kw):
        if spec.name == "b":
            raise RuntimeError("something nobody expected")
        return admit(spec, *args, **kw)
    sup.ledger.admit = admit_or_break
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == "ready", within=5), sup.engines["a"].state
        assert t.is_alive(), "the server still runs"
        b = sup.engines["b"]
        assert b.state == "failed" and "nobody expected" in b.reason, (b.state, b.reason)
    finally:
        stop.set()
        t.join(20)


try:
    timed(engines_are_checked_at_the_same_time_and_failed_is_written_before_the_kill)
    timed(stopping_ends_every_engine_at_once)
    timed(a_model_worker_is_an_engine_and_a_frozen_one_fails)
    timed(a_stop_reaches_a_worker_still_loading_its_model)
    timed(a_stop_waits_for_an_engine_still_being_ended)
    timed(a_stop_returns_only_once_its_killed_group_is_gone)
    timed(the_running_server_writes_a_crash_down_by_itself)
    timed(one_engines_surprise_doesnt_take_the_server_down)
finally:
    for s in made:
        s.stop_all()
print("model server watch checks: ok")
