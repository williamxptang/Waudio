#!/usr/bin/env python3
"""A far model worker on a slow link (backend/waudio/worker/client.py), through delay_link.py, a stand-in
for the internet that takes no more than its rate (as TCP: a fast sender waits). A big answer crossing a
slow link is not taken for a lost link (bytes arriving count, not only whole messages), and neither is a
slow uplink (a message goes in 8 kB pieces, each one's progress counts).

  python3 backend/tests/test_worker_link_rate.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from far_link import nothing_left, through_link
import numpy as np
from waudio.worker import protocol
from waudio.worker.client import Worker

HERE = Path(__file__).resolve()


class Far:
    """Answers with 15 s of sound at once (a whole piece read aloud); takes a page and says its size."""
    methods = ("big", "take")

    def __init__(self, start):
        self.info = {"pid": os.getpid()}

    def big(self, args, arrays, call):
        return None, [protocol.audio(np.zeros(24000 * 15, np.float32))]

    def take(self, args, arrays, call):
        return int(arrays[0].nbytes), []


def link(*extra):
    return through_link(HERE, *extra)

def a_big_answer_crossing_a_slow_link_is_not_taken_for_silence():
    """15 s of sound (720 kB as 16-bit) on a 2 Mbit/s link takes ~3 s, longer than the link deadline: what
    keeps arriving counts, not only whole messages."""
    w = Worker({"kind": "far"}, cmd=link("--rate-mbps", "2"), timeout=30, over_network=True)
    try:
        _, (audio,) = w.call("big")
        assert len(audio) == 24000 * 15
    finally:
        nothing_left(w, w.info["pid"])


def a_slow_uplink_is_not_taken_for_a_stalled_one():
    """240 kB up a 200 kbit/s link takes ~10 s; past the pipe's own 64 kB the sender waits on the link, every
    piece (8 kB, 0.3 s) well within the link deadline: not a stall."""
    w = Worker({"kind": "far"}, cmd=link("--rate-mbps", "0.2"), timeout=30, over_network=True)
    try:
        page = np.random.default_rng(1).integers(0, 256, 240_000, dtype=np.uint8)
        assert w.call("take", {}, [page], timeout=60)[0] == 240_000
    finally:
        nothing_left(w, w.info["pid"])


if sys.argv[1:] == ["--worker"]:
    from waudio.worker.__main__ import main
    main({"far": Far})
    sys.exit(0)

a_big_answer_crossing_a_slow_link_is_not_taken_for_silence()
a_slow_uplink_is_not_taken_for_a_stalled_one()
print("worker link rate checks: ok")
