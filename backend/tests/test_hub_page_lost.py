#!/usr/bin/env python3
"""The Hub page when it loses the hub (frontend/js/panes/hub.js and hub/), in a headless Chrome (hub_pages_kit.py):
what only GET hub says (a saved search key, who is allowed) is "Looking…" until it answers and the reason when it fails,
never "Not saved" or "nobody"; a new program's token on show when the hub goes off isn't there when it is back.
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_lost.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import time
from modelserver_kit import timed
from hub_pages_kit import a, close, drive
from waudio.server.api import Api
from waudio.server.hub_api import HubApi


def a_page_that_cannot_read_the_hub_says_so():
    """The saved key and who is allowed come from GET hub alone: when it fails, never "Not saved" or "nobody"."""
    real = HubApi.hub_state
    try:
        for answer, said in ((ValueError("the hub's state can't be read"), "the hub's state can't be read"), ({"on": False, "settings": {}}, "The hub is off.")):
            def lost(self):
                time.sleep(1.5)  # long enough to see what the page says meanwhile
                if isinstance(answer, Exception):
                    raise answer
                return answer
            HubApi.hub_state = lost
            seen = drive("hub-lost")
            assert "Looking…" in seen["first"] and "Not saved" not in seen["first"], seen["first"]
            assert said in seen["key"] and "Not saved" not in seen["key"], seen["key"]
            assert said in seen["allowed"] and "No program has a token" not in seen["allowed"], seen["allowed"]
    finally:
        HubApi.hub_state = real


def a_token_on_show_is_gone_when_the_hub_is_back():
    api, to = Api(a), iter((False, True))
    switch = lambda: api.call("POST", "settings", {"section": "hub", "key": "on", "value": next(to)})
    try:
        seen = drive("hub-token-off", when_ready=switch)
    finally:
        api.call("POST", "settings", {"section": "hub", "key": "on", "value": True})
        a.hub.callers.remove("off-check")
    assert seen["token"] is False, "a token shown once came back"


try:
    timed(a_page_that_cannot_read_the_hub_says_so)
    timed(a_token_on_show_is_gone_when_the_hub_is_back)
finally:
    close()
print("hub page lost checks: ok")
