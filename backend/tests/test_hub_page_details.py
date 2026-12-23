#!/usr/bin/env python3
"""Details of the hub's pages in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py):
- Hub: a connection test's answer is about the address it tested (a new address saved meanwhile hides it);
- Plugins: a plugin never approved says what it asks for, even when every plugin is off (owner.json damaged).

  python3 backend/tests/test_hub_page_details.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, data, drive, p
from waudio.server.api import Api


def a_test_answer_belongs_to_the_address_it_tested():
    api, before = Api(a), a.hub.settings.server_url
    other = f"http://localhost:{p['relay'].port}"  # the same model server by another address
    saved = []
    try:
        seen = drive("retest", when_ready=lambda: saved.append(
            api.call("POST", "settings", {"section": "hub", "key": "server_url", "value": other})[0]))
        assert saved == [200], saved
    finally:
        api.call("POST", "settings", {"section": "hub", "key": "server_url", "value": before})
    assert seen.get("shown") and seen.get("after") is False, seen


def a_plugin_never_approved_says_what_it_asks_for_when_all_are_off():
    owner = data / "plugins" / "owner.json"
    kept = owner.read_text() if owner.exists() else None
    owner.parent.mkdir(parents=True, exist_ok=True)
    owner.write_text("{ not json")
    a.restart_plugins()
    try:
        seen = drive("mayuse")
        assert "nothing" not in seen["mayUse"] and "declined" not in seen["mayUse"], seen["mayUse"]
    finally:
        owner.write_text(kept if kept is not None else "{}")  # an empty owner.json is the same as none
        a.restart_plugins()


try:
    timed(a_test_answer_belongs_to_the_address_it_tested)
    timed(a_plugin_never_approved_says_what_it_asks_for_when_all_are_off)
finally:
    close()
print("hub page detail checks: ok")
