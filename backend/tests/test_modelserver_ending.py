#!/usr/bin/env python3
"""The model server's engines at the edges of starting and ending (backend/waudio/modelserver/engine.py, supervisor.py,
ledger.py; backend/waudio/worker/client.py): a stop that comes between the supervisor's reservation and the start wins
(nothing starts); a start or load that raises never leaves the engine reserved; an unload in progress ends at once when
the server stops; an engine's pid shows while it is being ended; an engine that listens beyond 127.0.0.1, whatever its
command said, fails (and without psutil that is said once); a model worker runs in its own process group; a GPU reading that hangs is ended with every
process it started.

  python3 backend/tests/test_modelserver_ending.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, sys, threading, time
from waits import SLOW, in_time
from pathlib import Path
from modelserver_kit import HERE, SCRATCH, http_engine, made, setup, timed, wait_for
import psutil
from waudio.modelserver import ledger


def a_stop_before_the_start_wins():
    cfg, sup, free, status = setup({"a": http_engine(autostart=False)})
    e = sup.engines["a"]
    real_start, reserved, go = e.start, threading.Event(), threading.Event()

    def start_after_a_stop(**kw):  # the reservation is made: the owner's stop comes now, before the start begins
        reserved.set()
        go.wait(5)
        return real_start(**kw)
    e.start = start_after_a_stop
    got = {}
    t = threading.Thread(target=lambda: got.update(r=sup.ensure("a")))
    t.start()
    assert reserved.wait(5 * SLOW)
    sup.stop("a")
    go.set()
    t.join(10)
    assert got["r"][0] is False and e.state == "stopped" and e.proc is None, (got, e.state)


def a_start_or_load_that_raises_never_leaves_it_reserved():
    cases = ["start", "load"]  # the step that raises
    assert cases
    for step in cases:
        cfg, sup, free, status = setup({"a": http_engine(autostart=False, unload="/v1/unload", load="/v1/load")})
        e = sup.engines["a"]
        if step == "load":
            assert sup.ensure("a")[0] and sup.unload("a") == "unloaded"
        def boom(**kw):
            raise RuntimeError("a bug")
        setattr(e, step, boom)
        ok, why = sup.ensure("a")
        assert not ok and e.state == "failed" and "a bug" in e.reason and "a" not in sup.loading, (step, e.state, why)


def an_unload_ends_at_once_when_the_server_stops():
    cfg, sup, free, status = setup({"a": http_engine("--unload-s", "30", autostart=False, unload="/v1/unload",
                                                     load="/v1/load", unload_timeout_s=20)})
    e = sup.engines["a"]
    assert sup.ensure("a")[0]
    t = threading.Thread(target=sup.unload, args=("a",))
    t.start()
    assert wait_for(lambda: e.state == "unloading", within=3)
    t0 = time.monotonic()
    sup.stop_all()
    t.join(10)
    assert e.state == "stopped", (e.state, e.reason)
    in_time(time.monotonic() - t0, 5, "stopped within 5 s")


def an_engines_pid_shows_while_it_is_ended():
    cfg, sup, free, status = setup({"a": http_engine("--child", autostart=False)})  # a child that ignores SIGTERM
    e = sup.engines["a"]
    assert sup.ensure("a")[0]
    pid = e.pid
    t = threading.Thread(target=e.stop)
    t.start()
    assert wait_for(lambda: e.state == "stopping", within=3)
    time.sleep(0.5)  # within the 2 s grace: the stubborn child keeps the group
    mid = e.pid
    t.join(10)
    assert mid == pid and e.pid is None, (pid, mid, e.pid)


def an_engine_that_listens_beyond_this_machine_fails():
    cfg, sup, free, status = setup({"a": http_engine("--also-listen-all", autostart=False)})
    e = sup.engines["a"]
    ok, why = sup.ensure("a")
    assert not ok and e.state == "failed" and "0.0.0.0:" in e.reason and "127.0.0.1 only" in e.reason, (e.state, e.reason)


def without_psutil_the_listener_check_is_said_once():
    import logging
    from waudio.modelserver import engine as engine_module
    said = []
    class Catch(logging.Handler):
        def emit(self, record):
            said.append(record.getMessage())
    catch, kept = Catch(), sys.modules.get("psutil")
    logging.getLogger("waudio.modelserver").addHandler(catch)
    sys.modules["psutil"], engine_module._SAID_NO_PSUTIL = None, False  # as on a machine without it
    try:
        cfg, sup, free, status = setup({"a": http_engine(autostart=False)})
        e = sup.engines["a"]
        assert e._listening_elsewhere() == [] and e._listening_elsewhere() == []
    finally:
        sys.modules["psutil"] = kept
        logging.getLogger("waudio.modelserver").removeHandler(catch)
    assert len([m for m in said if "psutil" in m]) == 1, said


def a_worker_runs_in_its_own_process_group():
    from waudio.modelserver.worker import client as servers
    from waudio.worker import client as apps
    clients = [servers.Worker, apps.Worker]  # the model server's own, and the app's it was copied from
    assert clients
    for Worker in clients:
        w = Worker({"kind": "echo"}, cmd=([sys.executable, str(HERE / "standin_worker.py")], {}))
        try:
            assert os.getpgid(w.proc.pid) == w.proc.pid, (Worker.__module__, "its own group: a kill reaches all it started")
        finally:
            w.close()


def a_gpu_reading_that_hangs_is_ended_with_all_it_started():
    """A hung nvidia-smi that started a process of its own: both are ended (its whole group), none left running."""
    fake = SCRATCH / "bin"
    fake.mkdir(exist_ok=True)
    started = SCRATCH / "smi-child.pid"
    smi = fake / "nvidia-smi"
    smi.write_text(f"#!/bin/bash\nsleep 30 &\necho $! > {started}\nwait\n")
    smi.chmod(0o755)
    path, limit = os.environ["PATH"], ledger.GPU_READ_S
    os.environ["PATH"], ledger.GPU_READ_S = f"{fake}:{path}", 2.0  # time to start its own child, even on a busy Mac
    try:
        ledger.gpu_free_mib(0)
    finally:
        os.environ["PATH"], ledger.GPU_READ_S = path, limit
    child = int(started.read_text())
    def alive():  # asked once: a process gone between two questions is gone
        try:
            return psutil.Process(child).status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False
    assert wait_for(lambda: not alive(), within=3), "the process the reading started is gone too"


try:
    timed(a_stop_before_the_start_wins)
    timed(a_start_or_load_that_raises_never_leaves_it_reserved)
    timed(an_unload_ends_at_once_when_the_server_stops)
    timed(an_engines_pid_shows_while_it_is_ended)
    timed(an_engine_that_listens_beyond_this_machine_fails)
    timed(a_worker_runs_in_its_own_process_group)
    timed(without_psutil_the_listener_check_is_said_once)
    timed(a_gpu_reading_that_hangs_is_ended_with_all_it_started)
finally:
    for sup in made:
        sup.stop_all()
print("model server ending checks: ok")
