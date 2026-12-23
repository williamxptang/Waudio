#!/usr/bin/env python3
"""The Hub page's three tabs (frontend/js/panes/hub.js and hub/), in headless Chrome against a scratch app
(hub_pages_kit.py):
- #hub/<tab> names the tab; bare or unknown opens Overview, where a problem's link must land; every group is on its tab, folds closed;
- typed text stays through a tab switch and a redraw, with the open folds, the open Limits row and the key's box;
- the search key added, tested, replaced and removed; a one-hour pass ended.
(Every setting's save: test_hub_page_saves.py; the hub off or broken: test_hub_page_states.py.)
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_tabs.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed, wait_for
from hub_pages_kit import KEYCHAIN, a, close, drive

PANELS = ["overview", "server", "access"]
on = lambda tab: [[tab], [tab]]  # [the selected tab, the panel shown]


def its_address_names_the_tab():
    seen = drive("hub-links")
    assert seen["start"] == on("access"), seen
    assert seen["server"] == on("server") and seen["unknown"] == on("overview") and seen["bare"] == on("overview"), seen
    assert seen["clickedHash"] == "#hub/overview" and seen["back"] == on("overview"), seen


def what_the_owner_opened_and_typed_stays():
    for name in ("tabs-check", "tabs-two"):
        a.hub.callers.add(name)
    KEYCHAIN["server:search"] = "none sk-kept"
    a.hub.forget_search_key()
    a.hub.callers.add("examples.hello-hub", kind="plugin")
    was = a.hub.grants.describe
    problem = lambda: a.hub.attention.set("server-down", "The model server hasn't answered for 3 min", "Check the model server.")
    try:
        KEYCHAIN["server:search"] = f"{a.hub.settings.server_cert_sha256} sk-kept"  # saved for the server as trusted now
        a.hub.forget_search_key()
        a.hub.grants.describe = lambda pid: "Hello"
        a.hub.grants.prompt.fn = lambda title, text, timeout: True
        ask = a.hub.grants.ask("claude-code", "examples.hello-hub", "maple-tiger-seven")
        assert wait_for(lambda: a.hub.grants.poll(ask)["state"] != "pending", within=5)
        seen = drive("hub-tabs", when_ready=problem)
    finally:
        a.hub.attention.clear("server-down")
        a.hub.grants.describe = was
        for g in a.hub.grants.list():
            a.hub.grants.revoke(g["id"])
        KEYCHAIN.pop("server:search", None)
        a.hub.forget_search_key()
        for name in ("tabs-check", "tabs-two", "examples.hello-hub"):
            a.hub.callers.remove(name)
    assert seen["tabs"] == [["overview", "Overview"], ["server", "Model server"], ["access", "Who can use it"]], seen["tabs"]
    assert seen["tablist"] == ["tablist", "Hub sections"], seen["tablist"]
    nothing, server, allowed = seen["lines"]
    assert nothing == "Nothing needs you.", nothing
    assert server.startswith(f"{a.hub.router.shown('server')}: connected at home."), server
    assert allowed.startswith("Allowed: 1 plugin, 2 other programs."), allowed
    assert seen["serverName"] == a.hub.router.shown("server") != "Model server", seen["serverName"]  # as the server calls itself
    assert seen["heads"] == {"overview": ["Now", "Advanced"], "server": ["Connection", "When something fails or is busy"],
                             "access": ["Rule", "Allowed", "Allow a program", "One-hour passes"]}, seen["heads"]
    assert seen["folded"] == [["Advanced", False], ["When something fails or is busy", False], ["Allow a program", False]], seen["folded"]
    assert seen["openedServer"] == on("server") and seen["openedAccess"] == on("access"), seen
    assert seen["keptOnSwitch"] == "https://half.typed", seen["keptOnSwitch"]
    kept = seen["kept"]
    assert kept["tab"] == on("access"), kept
    assert (kept["name"], kept["away"]) == ("half-typed", "https://half.typed"), kept
    assert kept["folds"] == [True, True, True] and kept["limits"] == ["tabs-check"], kept
    assert kept["searchBox"] is True and kept["speak"] is True, kept
    assert kept["explained"] == 1, kept
    assert seen["otherLimits"] == ["tabs-two"], seen["otherLimits"]
    assert seen["limitsOfPlugin"] is False, "a plugin has no Remove"


def the_search_key_is_added_tested_replaced_and_removed():
    KEYCHAIN.pop("server:search", None)
    a.hub.forget_search_key()
    held = []
    try:
        seen = drive("hub-key", when_ready=lambda: held.append(KEYCHAIN.get("server:search", "")))
    finally:
        left = KEYCHAIN.pop("server:search", None)
        a.hub.forget_search_key()
    assert "Not saved, and not needed unless" in seen["before"] and seen["boxAtFirst"] is False, seen
    assert seen["saved"].startswith("Search key") and "Saved" in seen["saved"] and seen["boxAfterSave"] is False, seen
    assert seen["tested"] and seen["boxOnReplace"] is True, seen
    assert held and held[0].endswith("sk-second"), held
    assert seen["removeAsked"][0] == "Remove the search key?" and left is None, (seen, left)


def a_one_hour_pass_is_ended():
    was = a.hub.grants.describe
    try:
        a.hub.grants.describe = lambda pid: "Hello"
        a.hub.grants.prompt.fn = lambda title, text, timeout: True
        ask = a.hub.grants.ask("passer", "examples.hello-hub", "maple-tiger-seven")
        assert wait_for(lambda: a.hub.grants.poll(ask)["state"] != "pending", within=5)
        assert len(a.hub.grants.list()) == 1, a.hub.grants.list()  # one pass open: the one to end
        seen = drive("hub-passes")
        assert seen["row"][:2] == ["grant.passer", "examples.hello-hub"] and seen["row"][-1] == "End", seen["row"]
        for said in ("code matches", "an hour at most", "10 minutes unused", "still ask you each time"):
            assert said in seen["note"], (said, seen["note"])
        assert "None now." in seen["after"] and not a.hub.grants.list(), (seen["after"], a.hub.grants.list())
    finally:
        a.hub.grants.describe = was


try:
    timed(its_address_names_the_tab)
    timed(what_the_owner_opened_and_typed_stays)
    timed(the_search_key_is_added_tested_replaced_and_removed)
    timed(a_one_hour_pass_is_ended)
finally:
    close()
print("hub page tab checks: ok")
