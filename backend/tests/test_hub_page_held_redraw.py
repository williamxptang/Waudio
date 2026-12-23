#!/usr/bin/env python3
"""An open ⚙︎ on a voice model's card on the model server (frontend/js/panes/model/common.js, main.js), in headless Chrome
against a scratch app (hub_pages_kit.py) and its stand-in model server: it stays open, with what was set in it, while the
page holds back a redraw for it (its section's, when the server's state changes; the window's, when a hub setting on the page
changes), and each held redraw comes once it closes. The waits are the page's own polls, never a fixed sleep. The hub's
probe of the server is held still (the clock, stood in for): its view can't change mid-check and hold a window redraw of its
own. The server's LLM mode and the setting are put back.
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_held_redraw.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.hub import router
router.PROBE_EVERY_S = 3600.0  # before the kit starts the hub: its first look only, none during the check
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive
from waudio.server.api import Api


def an_open_gear_outlives_a_held_redraw():
    fallback = config.load()["hub"]["fallback"]
    tts = config.load()["hub"]["tts"]
    found = Api(a).call("GET", "server", {})[1]["modes"]["llm"]["mode"]
    done = False
    assert Api(a).call("POST", "settings", {"section": "hub", "key": "tts", "value": ["server", "mac"]})[0] == 200
    try:
        seen = drive("held-redraw")
        assert seen["keptOpen"] == "0.7" and seen["markKept"] and seen["sectionRedrew"], seen  # the section's own redraw, held, then come
        assert seen["keptOpenWindow"] == "0.8" and seen["windowRedrew"], seen  # and the window's
        assert seen["modeBack"], "the model server's LLM left in Fast"
        done = True
    finally:  # both put back (the driver puts them back too; this is for when it failed), checked only when nothing else
        mode = Api(a).call("POST", "server/mode", {"mode": found, "engine": "llm"})[0]  # failed first: its error stays
        kept = Api(a).call("POST", "settings", {"section": "hub", "key": "fallback", "value": fallback})[0]
        route = Api(a).call("POST", "settings", {"section": "hub", "key": "tts", "value": tts})[0]
        if done:
            assert (mode, kept, route) == (200, 200, 200), (mode, kept, route)
        elif (mode, kept, route) != (200, 200, 200):
            print(f"and putting back the mode, fallback and tts failed too: {(mode, kept, route)}", file=sys.stderr)


try:
    timed(an_open_gear_outlives_a_held_redraw)
finally:
    close()
print("hub page held redraw checks: ok")
