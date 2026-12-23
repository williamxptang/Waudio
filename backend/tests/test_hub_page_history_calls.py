#!/usr/bin/env python3
"""History → Calls while it is open, in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py): a dictation
arriving doesn't redraw it (no flicker), and a call made meanwhile shows in it.
(#history, the two tabs, and that the calls are asked for only while their tab is open: test_hub_page_history_tabs.py.)

  python3 backend/tests/test_hub_page_history_calls.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import KEYCHAIN, a, close, drive, wb
from wbridge_kit import KEY
from waudio.server.api import Api


def an_open_calls_tab_is_not_redrawn_by_a_dictation_and_shows_a_new_call():
    wb.start()
    api = Api(a)
    api.call("POST", "hub/key", {"name": "wbridge", "value": KEY})
    steps = iter([lambda: a.store.add("gamma"), lambda: api.call("POST", "hub/llm-test", {"profile": "fast", "prompt": "Say hi."})])
    try:
        seen = drive("history-calls", when_ready=lambda: next(steps)())
    finally:
        KEYCHAIN.pop("wbridge", None)
    assert seen["askedOnCalls"] >= 1 and seen["still"] is True, seen  # a dictation and a later read: nothing drawn again
    assert "waudio" in seen["table"] and "LLM" in seen["table"] and "Answered" in seen["table"], seen["table"]


try:
    timed(an_open_calls_tab_is_not_redrawn_by_a_dictation_and_shows_a_new_call)
finally:
    close()
print("history calls page checks: ok")
