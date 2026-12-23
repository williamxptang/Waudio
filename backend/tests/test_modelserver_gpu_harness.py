#!/usr/bin/env python3
"""The GPU priority harness on a busy card (backend/waudio/modelserver/harness.py: the real GPU queue, stand-in engines
at the model server's measured times, scaled): with a batch job keeping the LLM's slots full, live calls wait far less
by class than first come, first served, and no batch call is refused (a call that waited long moves up). The harness
also reports in the model server's own seconds, every class with its numbers.

  python3 backend/tests/test_modelserver_gpu_harness.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed
from waudio.modelserver import harness

BUSY = [("chat", "llm", "live", 2.0, 5.0, 120.0), ("batch", "llm", "background", 16.0, 20.0, 1800.0)]


def live_calls_wait_less_by_class_on_a_busy_card():
    by_class = harness.run(3, 0.03, 1, "priority", 60, BUSY)
    in_order = harness.run(3, 0.03, 1, "fifo", 60, BUSY)
    live, live_fifo = by_class["classes"]["live"], in_order["classes"]["live"]
    assert live["calls"] == live_fifo["calls"] > 0, (live, live_fifo)  # the same calls, both ways
    assert live["wait_p50"] * 2 < live_fifo["wait_p50"], (live, live_fifo)
    assert by_class["classes"]["background"]["refused"] == 0, by_class["classes"]["background"]
    assert set(by_class["classes"]) == {"live", "normal", "background"}
    assert "live" in harness.table([by_class, in_order]) and "fifo" in harness.table([by_class, in_order])


timed(live_calls_wait_less_by_class_on_a_busy_card)
print("model server GPU harness checks: ok")
