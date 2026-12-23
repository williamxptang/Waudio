#!/usr/bin/env python3
"""The Hub page as the hub's state changes, in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py):
an address typed and tested, not yet saved, keeps its answer through a redraw (a problem appearing meanwhile);
the hub switched off by the owner, the page says how to switch it on; off, or broken by a mistake in [hub], it says why
on the Overview, no tab is empty, and it can be put right from the page.

  python3 backend/tests/test_hub_page_states.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import free_port, timed
from hub_pages_kit import a, close, config, drive
from waudio.server.api import Api


def a_tested_address_not_yet_saved_keeps_its_answer_through_a_redraw():
    problem = lambda: a.hub.attention.set("server-down", "The model server hasn't answered for 3 min", "Check the model server.")
    try:
        seen = drive("typedtest", when_ready=problem)
    finally:
        a.hub.attention.clear("server-down")
    assert seen["box"].startswith("http://localhost") and seen["after"] is True, seen


def the_hub_switched_off_says_how_to_switch_it_on():
    api = Api(a)
    assert api.call("POST", "settings", {"section": "hub", "key": "on", "value": False})[0] == 200
    try:
        seen = drive("offtext")
    finally:
        api.call("POST", "settings", {"section": "hub", "key": "on", "value": True})
    assert "Switch the hub on" in seen["note"], seen["note"]


def switched_off_or_broken_it_says_why_and_can_be_put_right():
    api = Api(a)
    for broken in (False, True):
        port, was_port = free_port(), config.load()["hub"]["port"]
        was_wait = config.load()["hub"].get("wait_s", 60.0)
        if broken:  # a mistake in [hub] the page can put right: it can't start
            config.set_value("hub", "wait_s", -1)
            a.cfg = config.load()
            a.restart_hub()
            assert a.hub is None and "wait_s" in a.hub_problem, a.hub_problem
        else:
            assert api.call("POST", "settings", {"section": "hub", "key": "on", "value": False})[0] == 200
        why = a.hub_problem if broken else "The hub is switched off (Hub → Overview)"
        try:
            seen = drive("hub-off", args=[str(port), "broken" if broken else "off"])
            assert seen["why"] == why, seen["why"]
            assert seen["tabs"] == [True, True, True] and seen["on"] is True, seen
            assert seen["inSight"] == [True, True], seen  # the port and the wait: not behind a closed fold
            hub = config.load()["hub"]
            assert (hub["port"], hub["wait_s"], hub["on"]) == (was_port if broken else port, 120, True), hub
        finally:
            for key, value in (("wait_s", was_wait), ("on", True), ("port", was_port)):
                api.call("POST", "settings", {"section": "hub", "key": key, "value": value})


try:
    timed(a_tested_address_not_yet_saved_keeps_its_answer_through_a_redraw)
    timed(the_hub_switched_off_says_how_to_switch_it_on)
    timed(switched_off_or_broken_it_says_why_and_can_be_put_right)
finally:
    close()
print("hub page state checks: ok")
