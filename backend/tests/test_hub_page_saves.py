#!/usr/bin/env python3
"""The Hub page's saves (frontend/js/panes/hub/), in headless Chrome against a scratch app (hub_pages_kit.py): every
setting saved from its own control on its own tab, with its section, key and value; a caller's cap and GPU priority
from its Limits, and its removal asked first; the token rule asked first; switched off there, no tab is empty.
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_saves.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import free_port, timed
from hub_pages_kit import a, close, config, drive, p
from waudio.server.api import Api


def every_setting_is_saved_from_its_control():
    keys = ("port", "server_url", "server_away", "fallback", "max_hops", "cooldown_s", "timeout_s", "wait_s", "tokens", "on")
    was = {k: (config.load().get("hub") or {}).get(k) for k in keys}
    port, home = free_port(), f"http://localhost:{p['relay'].port}"
    for name in ("tabs-check", "tabs-two"):
        a.hub.callers.add(name)
    saved = []
    real = a.set_option
    a.set_option = lambda section, key, value: (saved.append((section, key, value)), real(section, key, value))[1]
    try:
        seen = drive("hub-settings", args=[str(port), home])
        check = a.hub.callers.callers["tabs-check"]
        assert (check.daily_calls, check.priority) == (500, "live"), check
        assert "tabs-two" not in a.hub.callers.callers, "removed from its Limits"
        assert seen["removeAsked"][0] == "Remove tabs-two?", seen
        assert seen["asked"][0] == "Let programs call without a token?" and "without a token" in seen["local"], seen
        assert seen["offTabs"] == [True, True, True], seen["offTabs"]  # switched off: no tab empty
        assert saved == [("hub", "port", port), ("hub", "server_away", "https://100.64.0.9:8080"), ("hub", "fallback", False),
                         ("hub", "max_hops", 0), ("hub", "cooldown_s", 120), ("hub", "timeout_s", 300), ("hub", "wait_s", 30),
                         ("hub", "server_url", home), ("hub", "tokens", "local"), ("hub", "tokens", "required"),
                         ("hub", "on", False), ("hub", "on", True)], saved
    finally:
        a.set_option = real
        for name in ("tabs-check", "tabs-two"):
            a.hub.callers.remove(name)
        api = Api(a)
        for k, v in was.items():
            if v is not None:
                api.call("POST", "settings", {"section": "hub", "key": k, "value": v})


try:
    timed(every_setting_is_saved_from_its_control)
finally:
    close()
print("hub page save checks: ok")
