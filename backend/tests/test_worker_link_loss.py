#!/usr/bin/env python3
"""A model worker whose link is lost (backend/waudio/worker/client.py), through delay_link.py, a stand-in
for the internet. A link that goes silent (nothing arrives, nothing closes) ends the call at the link
deadline (the plan's ~2 s); one that died while idle is seen at once by the next call; a link that closes
ends the call at once; either way no process is left behind, the far worker included, and a far worker
whose engine has gone silent ends itself. (Starting and the handshake: test_worker_link_start.py.)

  python3 backend/tests/test_worker_link_loss.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import realtime, wait_until
from far_link import gone, nothing_left, through_link
import numpy as np
from waudio.worker import client, protocol
from waudio.worker.client import Worker, WorkerDied

HERE = Path(__file__).resolve()


class Endless:
    """Makes a chunk every 50 ms until stopped, and says which process it runs in."""
    methods = ("chunks",)

    def __init__(self, start):
        self.info = {"pid": os.getpid()}

    def chunks(self, args, arrays, call):
        n = 0
        while not call.stopped():
            time.sleep(0.05)
            n += 1
            call.emit("chunk", {"n": n}, [protocol.audio(np.full(1200, 0.1, np.float32))])
        return n, []


def link(*extra):
    return through_link(HERE, *extra)

def a_link_that_goes_silent_ends_the_call_within_the_link_deadline():
    assert client.LINK_TIMEOUT_S <= 2.0  # Plan 5's target: a lost link noticed within ~2 s
    w = Worker({"kind": "endless"}, cmd=link("--silence-after", "1.5"), timeout=30, over_network=True)
    far = w.info["pid"]
    heard = []
    try:
        w.call("chunks", events={"chunk": lambda args, arrays: heard.append((args["n"], time.monotonic()))})
        raise AssertionError("no error")
    except WorkerDied as e:
        assert "silent" in str(e), e
    gave_up = time.monotonic()
    assert heard and [n for n, _ in heard] == list(range(1, len(heard) + 1))
    if realtime("how soon a silent link is noticed"):
        after = gave_up - heard[-1][1]  # from the last word that got through (a chunk; a heartbeat at most 0.5 s later)
        assert client.LINK_TIMEOUT_S - 0.1 <= after <= client.LINK_TIMEOUT_S + 0.6, after
    nothing_left(w, far)


def a_link_that_died_while_idle_is_seen_at_once_by_the_next_call():
    w = Worker({"kind": "endless"}, cmd=link("--silence-after", "1.0"), timeout=30, over_network=True)
    far = w.info["pid"]
    time.sleep(1.0 + client.LINK_TIMEOUT_S + 0.5)  # idle, and the link has been dead for longer than its deadline
    t = time.monotonic()
    try:
        w.call("chunks", events={"chunk": lambda args, arrays: None})
        raise AssertionError("no error")
    except WorkerDied as e:
        assert "silent" in str(e), e
    if realtime("how soon a link dead while idle is noticed"):
        assert time.monotonic() - t < 0.3, time.monotonic() - t  # no fresh wait: nothing was heard for long already
    nothing_left(w, far)


def a_link_that_stalls_while_a_page_goes_up_ends_the_call():
    """The cable is cut mid-upload: nothing more is taken in, the engine's write blocks with its buffers full.
    The stalled write is seen from outside and ends the call; nothing hangs."""
    t0 = time.monotonic()
    w = Worker({"kind": "endless"}, cmd=link("--silence-after", "2.0"), timeout=30, over_network=True)
    far = w.info["pid"]
    time.sleep(max(0.0, t0 + 2.3 - time.monotonic()))  # the link is cut by now
    page = np.random.default_rng(0).integers(0, 256, 8_000_000, dtype=np.uint8)  # 8 MB that won't fit any buffer
    t = time.monotonic()
    try:
        w.call("chunks", {}, [page], events={"chunk": lambda args, arrays: None})
        raise AssertionError("no error")
    except WorkerDied as e:
        assert "stalled" in str(e) or "silent" in str(e), e
    if realtime("how soon a stalled upload is noticed"):
        assert time.monotonic() - t < client.LINK_TIMEOUT_S + 1.0, time.monotonic() - t
    nothing_left(w, far)


def a_far_worker_whose_engine_goes_silent_ends_itself():
    """Its memory isn't held for an engine that is gone (a cut link, a Mac asleep): it ends after "watch"."""
    w = Worker({"kind": "endless", "watch": 1.5}, cmd=link("--silence-after", "1.0"), timeout=30, over_network=True)
    far = w.info["pid"]
    try:
        wait_until(lambda: gone(far), timeout=1.0 + 1.5 + 2.0, what="the far worker to end itself")
    finally:
        w.close()


def a_link_that_closes_ends_the_call_at_once():
    w = Worker({"kind": "endless"}, cmd=link("--close-after", "1.0"), timeout=30, over_network=True)
    far = w.info["pid"]
    t = time.monotonic()
    try:
        w.call("chunks", events={"chunk": lambda args, arrays: None})
        raise AssertionError("no error")
    except WorkerDied:
        pass
    if realtime("how soon a closed link is noticed"):
        assert time.monotonic() - t < 1.0 + 0.8, time.monotonic() - t
    nothing_left(w, far)


if sys.argv[1:] == ["--worker"]:
    from waudio.worker.__main__ import main
    main({"endless": Endless})
    sys.exit(0)

a_link_that_goes_silent_ends_the_call_within_the_link_deadline()
a_link_that_died_while_idle_is_seen_at_once_by_the_next_call()
a_link_that_closes_ends_the_call_at_once()
a_far_worker_whose_engine_goes_silent_ends_itself()
a_link_that_stalls_while_a_page_goes_up_ends_the_call()
print("worker link loss checks: ok")
