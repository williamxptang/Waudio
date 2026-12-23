#!/usr/bin/env python3
"""An idle GPU card emptied, at its edges (backend/waudio/modelserver/gpuqueue.py; stand-ins from gpuqueue_kit.py): an
old settings file that names a home engine (gpu_home) still starts, says it is no longer used, and its idle card is
emptied all the same; an engine whose emptying keeps failing is tried less and less often, never four times a second;
the reason an engine was emptied is said only while it is off (started again by anything, it isn't); an owner's
choice that can't be written to gpu.json (a full disk) still holds until a restart; two choices at once leave gpu.json and the queue saying the same.

  python3 backend/tests/test_modelserver_gpuqueue_idle_edges.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import logging, threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import call, chat, server, stop_all
from waudio.modelserver import config, gpuqueue


class Said(logging.Handler):
    def __init__(self, words):
        super().__init__()
        self.words, self.at = words, []

    def emit(self, record):
        if self.words in record.getMessage():
            self.at.append(time.monotonic())


def listening(words):
    said, logger = Said(words), logging.getLogger("waudio.modelserver")
    logger.addHandler(said)
    return said, logger


def an_old_home_engine_setting_still_starts_and_the_card_is_emptied():
    said, logger = listening("gpu_home is no longer used")
    try:
        d = server(gpu_home="llm", gpu_home_after_s=0, gpu_free_after_s=0.4)
    finally:
        logger.removeHandler(said)
    assert said.at, "it says the setting is no longer used"
    assert wait_for(lambda: d["sup"].engines["llm"].state == "stopped", within=4), d["sup"].engines["llm"].state


def an_engine_whose_emptying_keeps_failing_is_tried_less_and_less():
    said, logger = listening("emptying llm failed")
    kept = gpuqueue.RETRY_AGAIN_S
    gpuqueue.RETRY_AGAIN_S = 0.2  # its gaps: 0.2, 0.4, 0.8 … s
    try:
        d = server(gpu_free_after_s=-1)
        q = d["sup"].queue

        def broken(name, why="owner", idle_after=None):
            raise RuntimeError("a stop that raises, every time")
        q.free_now = broken
        assert call(d["port"], "POST", "/gpu", {"free_after": 0})["status"] == 200
        time.sleep(2.0)
    finally:
        gpuqueue.RETRY_AGAIN_S = kept
        logger.removeHandler(said)
    assert 2 <= len(said.at) <= 5, len(said.at)  # tried again, but never every quarter second (that would be ~8)
    gaps = [b - a for a, b in zip(said.at, said.at[1:])]
    assert gaps and all(later >= earlier * 0.9 for earlier, later in zip(gaps, gaps[1:])), gaps


def the_reason_an_engine_was_emptied_holds_only_while_it_is_off():
    d = server(gpu_free_after_s=0.3)
    sup = d["sup"]
    assert wait_for(lambda: sup.queue.snapshot()["0"]["freed"] == {"llm": "idle"}, within=4)
    call(d["port"], "POST", "/gpu", {"free_after": -1})
    assert sup.ensure("llm")[0]  # started again, but not by a call (as a mode change restarts it)
    assert sup.queue.snapshot()["0"]["freed"] == {}, sup.queue.snapshot()["0"]["freed"]


def a_choice_that_cant_be_kept_still_holds_now():
    d = server(gpu_free_after_s=-1)
    q = d["sup"].queue
    real = gpuqueue.keep_gpu

    def full_disk(*a, **k):
        raise OSError(28, "No space left on device")
    gpuqueue.keep_gpu = full_disk
    try:
        assert call(d["port"], "POST", "/gpu", {"free_after": 0.3})["status"] == 200
        assert call(d["port"], "POST", "/gpu", {"reserve": True})["status"] == 200
    finally:
        gpuqueue.keep_gpu = real
    assert q.free_after_s == 0.3 and q.reserved_until == 0, (q.free_after_s, q.reserved_until)
    assert chat(d["port"], "Reserved?")["status"] == 503
    assert call(d["port"], "POST", "/gpu", {"reserve": None})["status"] == 200


def two_choices_at_once_leave_the_file_and_the_queue_agreeing():
    d = server(gpu_free_after_s=-1)
    q = d["sup"].queue
    real = gpuqueue.keep_gpu

    def slow_disk(*a, **k):  # the write done, the queue told a moment later: as a slow disk spreads them
        real(*a, **k)
        time.sleep(0.03)
    gpuqueue.keep_gpu = slow_disk
    try:
        for _ in range(12):
            go = threading.Barrier(2)
            ts = [threading.Thread(target=lambda v=v: (go.wait(), q.reserve(v))) for v in (True, None)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(5)
            kept = "reserved_until" in config.kept_gpu(d["sup"].cfg.status_file)
            assert kept == (q.reserved_until is not None), (kept, q.reserved_until)
    finally:
        gpuqueue.keep_gpu = real
        q.reserve(None)


try:
    timed(an_old_home_engine_setting_still_starts_and_the_card_is_emptied)
    timed(an_engine_whose_emptying_keeps_failing_is_tried_less_and_less)
    timed(the_reason_an_engine_was_emptied_holds_only_while_it_is_off)
    timed(a_choice_that_cant_be_kept_still_holds_now)
    timed(two_choices_at_once_leave_the_file_and_the_queue_agreeing)
finally:
    stop_all()
print("model server GPU queue idle edge checks: ok")
