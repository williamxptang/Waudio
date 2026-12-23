#!/usr/bin/env python3
"""Starting a far model worker and what crosses to it (backend/waudio/worker/client.py), through
delay_link.py, a stand-in for the internet. A far worker slow to start (connecting, a cold start, a long
model load, a warm-up holding Python's lock) still starts; a worker of another protocol version, or one that
says none, is refused at the handshake, and so is an engine of another version by the worker. (A lost link:
test_worker_link_loss.py; a slow one: test_worker_link_rate.py.)

  python3 backend/tests/test_worker_link_start.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from waits import SLOW
import os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from far_link import nothing_left, through_link
import numpy as np
import psutil
from waudio.worker import client, protocol
from waudio.worker.client import Worker, WorkerMismatch

HERE = Path(__file__).resolve()


class Slow:
    """Loads for load_s seconds, then warms up for warm_s with Python's lock held (compiling kernels: no
    heartbeat meanwhile); answers with 15 s of sound at once (a whole piece read aloud); takes a page."""
    methods = ("big", "take")

    def __init__(self, start):
        time.sleep(float(start.get("load_s", 0)))  # a long model load
        hold(float(start.get("warm_s", 0)))
        self.info = {"pid": os.getpid()}

    def big(self, args, arrays, call):
        return None, [protocol.audio(np.zeros(24000 * 15, np.float32))]

    def take(self, args, arrays, call):
        return int(arrays[0].nbytes), []


def hold(seconds):
    """Keep Python's lock this long: no other thread (the heartbeat) runs meanwhile."""
    old = sys.getswitchinterval()
    sys.setswitchinterval(30)
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pass
    finally:
        sys.setswitchinterval(old)


def link(*extra):
    return through_link(HERE, *extra)

def a_far_worker_slow_to_start_still_starts():
    """Silent for longer than the link deadline before it can say anything (connecting, a cold Python start,
    before its heartbeat runs), then a long model load: the start has a deadline of its own."""
    argv, _ = link()
    w = Worker({"kind": "slow", "load_s": 1.0}, cmd=(argv, {"WAUDIO_TEST_COLD_S": str(client.LINK_TIMEOUT_S + 1.0)}),
               timeout=30, over_network=True)
    try:
        assert w.alive and w.info["pid"]
    finally:
        nothing_left(w, w.info["pid"])


def a_warm_up_at_the_start_may_outlast_the_link_deadline():
    """A model compiling its kernels as it starts holds Python's lock (no heartbeat) longer than the link deadline:
    the start's allowance covers it, and its calls then keep the 2 s deadline."""
    w = Worker({"kind": "slow", "warm_s": client.LINK_TIMEOUT_S + 1.0}, cmd=link(), timeout=30, over_network=True)
    try:
        assert w.call("take", {}, [np.zeros(10, np.uint8)])[0] == 10
    finally:
        nothing_left(w, w.info["pid"])


def a_worker_of_another_protocol_is_refused_at_the_handshake():
    old = os.environ.get("WAUDIO_TEST_PROTOCOL")
    os.environ["WAUDIO_TEST_PROTOCOL"] = str(protocol.PROTOCOL - 1)  # the far worker is a version behind
    try:
        Worker({"kind": "slow"}, cmd=link(), timeout=30, over_network=True)
        raise AssertionError("no error")
    except WorkerMismatch as e:
        assert f"protocol {protocol.PROTOCOL - 1}" in str(e) and f"protocol {protocol.PROTOCOL}" in str(e), e
    finally:
        os.environ.pop("WAUDIO_TEST_PROTOCOL") if old is None else os.environ.update(WAUDIO_TEST_PROTOCOL=old)
    assert not [p for p in psutil.Process().children() if p.status() != psutil.STATUS_ZOMBIE]


SAYS_NO_PROTOCOL = """
import sys, time
sys.path.insert(0, ".")
from waudio.worker import protocol
inp, out = sys.stdin.buffer, sys.stdout.buffer
protocol.recv(inp)
protocol.send(out, {"op": "ready", "info": {}})  # a worker from before protocols
time.sleep(3600)
"""


def a_worker_that_says_no_protocol_is_refused():
    try:
        Worker({"kind": "slow"}, cmd=([sys.executable, "-c", SAYS_NO_PROTOCOL], {}), timeout=30)
        raise AssertionError("no error")
    except WorkerMismatch as e:
        assert "protocol None" in str(e) and f"protocol {protocol.PROTOCOL}" in str(e), e
    assert not [p for p in psutil.Process().children() if p.status() != psutil.STATUS_ZOMBIE]


def an_engine_of_another_protocol_is_refused_by_the_worker():
    p = subprocess.Popen([sys.executable, str(HERE), "--worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=client.BACKEND)
    try:
        for start in ({"op": "start", "kind": "slow"},  # no version at all: an engine from before versions
                      {"op": "start", "kind": "slow", "protocol": protocol.PROTOCOL + 1, "version": "9.9.9"}):
            protocol.send(p.stdin, start)
            while (msg := protocol.recv(p.stdout))[0]["op"] == "alive":
                pass
            assert msg[0]["op"] == "error" and msg[0]["type"] == "WorkerMismatch", msg[0]
        protocol.send(p.stdin, {"op": "quit"})
        assert p.wait(5 * SLOW) == 0
    finally:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()


if sys.argv[1:] == ["--worker"]:
    time.sleep(float(os.environ.pop("WAUDIO_TEST_COLD_S", 0)))  # a cold start: nothing said yet, no heartbeat
    if os.environ.get("WAUDIO_TEST_PROTOCOL"):
        protocol.PROTOCOL = int(os.environ["WAUDIO_TEST_PROTOCOL"])
    from waudio.worker.__main__ import main
    main({"slow": Slow})
    sys.exit(0)

a_far_worker_slow_to_start_still_starts()
a_warm_up_at_the_start_may_outlast_the_link_deadline()
a_worker_of_another_protocol_is_refused_at_the_handshake()
a_worker_that_says_no_protocol_is_refused()
an_engine_of_another_protocol_is_refused_by_the_worker()
print("worker link start checks: ok")
