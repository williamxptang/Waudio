#!/usr/bin/env python3
"""History's two tabs in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py): #history opens Dictations, the
search text stays when a dictation arrives, the calls are asked for only while the Calls tab is open, and with the hub off
that tab says so and asks nothing. (What an open Calls tab does: test_hub_page_history_calls.py.)

  python3 backend/tests/test_hub_page_history_tabs.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, drive
from waudio.server.api import Api


def dictations_opens_first_and_the_calls_are_asked_for_only_while_their_tab_is_open():
    a.store.add("alpha one two")
    a.store.add("beta three four")
    seen = drive("history-tabs", when_ready=lambda: a.store.add("alpha five six"))
    tabs = ["Dictations", "Calls"]
    assert seen["first"] == ["#history", "dictations", tabs], seen["first"]
    assert seen["askedOnDictations"] == 0, seen["askedOnDictations"]
    assert seen["search"] == ["alpha", 2], seen["search"]  # kept through the redraw, its matches with the new one
    assert seen["calls"] == ["#history/calls", "calls", tabs] and seen["never"] is True and seen["askedOnCalls"] >= 1, seen
    assert seen["askedAfterLeaving"] == 0 and seen["back"][:2] == ["#history/dictations", "dictations"], seen


def with_the_hub_off_the_calls_tab_says_so():
    api = Api(a)
    assert api.call("POST", "settings", {"section": "hub", "key": "on", "value": False})[0] == 200
    try:
        seen = drive("history-off")
    finally:
        api.call("POST", "settings", {"section": "hub", "key": "on", "value": True})
    assert seen["said"].startswith("The hub is off") and seen["asked"] == 0, seen


try:
    timed(dictations_opens_first_and_the_calls_are_asked_for_only_while_their_tab_is_open)
    timed(with_the_hub_off_the_calls_tab_says_so)
finally:
    close()
print("history tabs page checks: ok")
