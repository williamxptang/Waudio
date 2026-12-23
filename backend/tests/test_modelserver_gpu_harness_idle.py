#!/usr/bin/env python3
"""The GPU priority harness on a quiet card (backend/waudio/modelserver/harness.py): with an idle card emptied the card
is empty more of the time, and the LLM starts again for calls that come after a quiet spell; never emptied, it starts
once and stays.

  python3 backend/tests/test_modelserver_gpu_harness_idle.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed
from waits import realtime
from waudio.modelserver import harness

QUIET = [("chat", "llm", "live", 2.0, 5.0, 60.0)]


def an_idle_card_is_empty_more_and_starts_again_when_called():
    emptied = harness.run(3, 0.02, 1, "priority", 20, QUIET)
    kept = harness.run(3, 0.02, 1, "priority", -1, QUIET)
    if realtime("an idle card is empty for more of the time"):  # shares of the harness's scaled clock, sampled every 10 ms
        assert emptied["empty"] > kept["empty"] + 0.05, (emptied["empty"], kept["empty"])
    assert emptied["starts"] > kept["starts"] == 1, (emptied["starts"], kept["starts"])


timed(an_idle_card_is_empty_more_and_starts_again_when_called)
print("model server GPU harness idle checks: ok")
