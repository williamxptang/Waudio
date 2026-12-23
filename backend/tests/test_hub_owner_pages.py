#!/usr/bin/env python3
"""The Hub and Plugins pages in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py):
- the settings page's saves: one of what is already set restarts nothing; two at once leave one hub with both,
  and the plugin host goes on, its problems still listed;
- Hub: what the owner is typing survives a redraw (a problem appearing meanwhile), but a field is empty again after
  its action (a caller added);
- Hub: the home address's Test answers in plain words; cancelling "None needed" changes nothing; a new caller's token is
  shown once, never again;
- Plugins: its folders are picked in a folder window, never typed (the default one always first);
  it says plainly a plugin runs as you and what its part adds to the browser extension; approving makes the example ready, its action's answer shows in its row, and one that changes something
  asks first (and doesn't run on Cancel).

  python3 backend/tests/test_hub_owner_pages.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed, wait_for
import tempfile
from hub_pages_kit import A, KEYCHAIN, a, close, config, data, drive, p, plugins
import os  # noqa: E402
from pathlib import Path  # noqa: E402
from waudio import browsers  # noqa: E402


def a_new_callers_token_is_shown_once():
    hub_before = a.hub
    seen = drive("hub")
    assert seen["asked"][0] == "Let programs call without a token?" and "limits wouldn't hold" in seen["asked"][1], seen["asked"]
    assert seen["tokensAfterCancel"] == "Each needs a token" and config.load()["hub"]["tokens"] == "required", seen
    assert a.hub is hub_before, "a choice cancelled, a caller added: the hub never restarted"
    assert " answered in " in seen["test"], seen["test"]
    assert seen["token"].startswith("wh_") and "pages-check" in seen["callers"], seen
    assert a.hub.callers.who(seen["token"]).name == "pages-check", "the token shown is the caller's"
    a.hub.callers.remove("pages-check"), a.hub.callers.remove("pages-two")
    assert seen["tokenSeen"] == [True, True, True, True], seen["tokenSeen"]  # unfolded, visible, with Copy and the note
    assert seen["tokenOtherTab"] is False, "gone after another tab"
    assert seen["tokenAgain"] is False, "never shown again"
    assert seen["nameAfterAdd"] == "", "a field is empty again after its action"


def a_plugin_is_approved_run_and_asked_before_a_change():
    seen = drive("plugins")
    assert seen["before"] == "Needs your approval", seen["before"]
    assert seen["runsAsYou"], "the page says plainly what a plugin can reach"
    assert seen["adds"] == ("alarms, declarativeNetRequest, declarativeNetRequestFeedback, downloads, scripting, storage, "
                            "tabs, webNavigation, all sites, a tab “Hello”"), f"the approval says what its part adds: {seen['adds']!r}"
    lay = seen["addsLayout"]  # a long list wraps under its label: the label keeps the row's width, nothing runs out of it
    assert not lay["overflows"] and lay["label"] >= lay["field"] * 0.8, lay
    assert seen["answer"], "its answer in its row"
    assert seen["asked"] == "Save today's greeting?", seen["asked"]
    assert seen["savedWithoutYes"] is False, "Cancel runs nothing"
    assert seen["nowShown"] == ["now-check"], f"Check's answer takes the status lines' place: {seen['nowShown']}"
    # redrawn, its answer came, redrawn again, still there
    assert seen["late"] == {what: [True] * 4 for what in ("check", "action", "job")}, f"an answer that comes after a redraw is shown, and stays: {seen['late']}"


def a_plugin_that_is_only_a_part_shows_no_problem():
    """Approved, a plugin with no process of its own (only a part) says where it runs, once,
    plainly: no problem line, no Check (there is nothing to ask)."""
    assert a.plugins.approve("examples.part-only") == "ready"
    built = browsers.assembled_dir()  # its part assembled into this check's own folder (scratch.py), never the owner's
    assert "examples.part-only" in (built / "parts.json").read_text(), built
    assert built.resolve().is_relative_to(Path(os.environ["TEST_SCRATCH_RUN"]).resolve()), built
    seen = drive("partonly")
    assert seen["state"] == "Ready" and seen["errors"] == [] and seen["check"] is False, seen
    assert seen["where"] and seen["where"].startswith("In ") and seen["where"].endswith("its status is in its tab there"), seen


def plugin_folders_are_picked_never_typed():
    """The default plugins folder is always listed first (no Remove); a folder is added through the system's folder
    window (stood in here) and removed with its own button; there is no box to type paths in."""
    picked = tempfile.mkdtemp(prefix="a-folder-with-a-long-name-that-holds-the-owners-plugins-")
    was = A.osd.pick_folder
    A.osd.pick_folder = lambda start=None, prompt="": picked
    try:
        seen = drive("folders")
    finally:
        A.osd.pick_folder = was
    default = str(data / "plugins" / "installed")
    assert seen["typed"] is False, "no box to type folders in"
    assert seen["before"] == [[default, False], [str(plugins), True]], seen["before"]
    assert seen["added"] == seen["before"] + [[picked, True]], seen["added"]
    assert seen["removed"] == seen["before"], seen["removed"]
    assert seen["fits"] and all(seen["fits"]), f"a whole path shows and its buttons stay in the row: {seen['fits']}"
    assert config.load()["plugins"]["dirs"] == [str(plugins), picked], "added again (the long one), saved"
    config.set_value("plugins", "dirs", [str(plugins)])  # (the next check starts as the kit set it)
    from waudio.server.api import Api
    opened, was = [], A.osd.open_path
    A.osd.open_path = opened.append
    try:
        code, r = Api(a).call("POST", "plugins/show-folder", {"path": "/etc"})
        assert r.get("ok") is False and opened == [], (r, opened)  # Finder opens only a plugins folder
        code, r = Api(a).call("POST", "plugins/show-folder", {"path": default})
        assert code == 200 and [str(x) for x in opened] == [default], (r, opened)
    finally:
        A.osd.open_path = was


def a_save_of_what_is_already_set_restarts_nothing():
    from waudio.server.api import Api
    before = a.hub
    code, _ = Api(a).call("POST", "settings", {"section": "hub", "key": "fallback", "value": a.hub.settings.fallback})
    assert code == 200 and a.hub is before


def two_saves_at_once_leave_one_hub_with_both():
    import threading, socket
    from waudio.server.api import Api
    api = Api(a)
    plugins_before = a.plugins
    saves = [("max_hops", 1), ("cooldown_s", 10.0)]
    assert saves
    runs = [threading.Thread(target=api.call, args=("POST", "settings", {"section": "hub", "key": k, "value": v}))
            for k, v in saves]
    for t in runs:
        t.start()
    for t in runs:
        t.join(20)
    assert (a.hub.settings.max_hops, a.hub.settings.cooldown_s) == (1, 10.0), "both applied"
    assert config.load()["hub"]["max_hops"] == 1 and config.load()["hub"]["cooldown_s"] == 10.0, "both saved"
    with socket.create_connection(("127.0.0.1", a.hub.port), timeout=2):
        pass  # the hub in charge is the one listening
    assert a.plugins is plugins_before and a.plugins.hub is a.hub, "the plugin host goes on, pointed at the new hub"


def a_hub_change_keeps_the_plugins_problems_listed():
    from waudio.server.api import Api
    a.hub.attention.set("plugin-examples.x", "Hello was turned off", "Look at its log.")
    hops = a.hub.settings.max_hops
    assert Api(a).call("POST", "settings", {"section": "hub", "key": "max_hops", "value": hops + 1})[0] == 200
    try:
        assert "plugin-examples.x" in [i["key"] for i in a.hub.attention.list()], a.hub.attention.list()
    finally:
        a.hub.attention.clear("plugin-examples.x")
        Api(a).call("POST", "settings", {"section": "hub", "key": "max_hops", "value": hops})


def typed_text_on_the_hub_page_survives_a_redraw():
    problem = lambda: a.hub.attention.set("server-down", "The model server hasn't answered for 3 min", "Check the model server.")
    try:
        seen = drive("typed", when_ready=problem)  # a problem appears while the owner types: the page redraws
    finally:
        a.hub.attention.clear("server-down")
    assert seen.get("redrawn") and seen.get("typed") == "half-typed", seen


try:
    timed(a_save_of_what_is_already_set_restarts_nothing)
    timed(two_saves_at_once_leave_one_hub_with_both)
    timed(a_hub_change_keeps_the_plugins_problems_listed)
    timed(typed_text_on_the_hub_page_survives_a_redraw)
    timed(a_new_callers_token_is_shown_once)
    timed(a_plugin_is_approved_run_and_asked_before_a_change)
    timed(plugin_folders_are_picked_never_typed)
    timed(a_plugin_that_is_only_a_part_shows_no_problem)
finally:
    close()
print("hub owner page checks: ok")
