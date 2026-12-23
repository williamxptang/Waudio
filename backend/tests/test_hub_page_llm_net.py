#!/usr/bin/env python3
"""The LLM section when a read of Wbridge doesn't arrive well, in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py), against a stand-in Wbridge: one read that fails (what is typed and the tabs stay); a read that never
answers (given up on, the poll goes on); an older answer arriving late (dropped).

  python3 backend/tests/test_hub_page_llm_net.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb


def a_failed_hung_or_late_read_loses_nothing_and_the_poll_goes_on():
    wb.start()
    seen = drive("llm-net")
    failed = seen["failed"]
    assert failed["button"] == "Restart" and "Couldn't read Wbridge just now: gone" in failed["line"], failed
    assert failed["editors"] == ["models", "choices:app1", "services"] and failed["services"] >= 5, failed
    assert seen["failedTyped"] == seen["after"] == "kept through a failed read", (seen["failedTyped"], seen["after"])
    assert seen["resumed"] is True and seen["older"] is False, (seen["resumed"], seen["older"])


try:
    timed(a_failed_hung_or_late_read_loses_nothing_and_the_poll_goes_on)
finally:
    close()
print("LLM page read checks: ok")
