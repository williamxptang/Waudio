#!/usr/bin/env python3
"""Settings → Plugins, a plugin's "hosts" setting (docs/plugins.md) in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py): a summary and an Edit… window with None, Only these sites and All sites; pasted sites read as the
plugin reads them (semicolons too), a one-word entry refused and left in the box, one removed; Save saves the list,
All keeps it behind its "*", and a window closed without Save (Escape) changes nothing.

  python3 backend/tests/test_hub_page_hosts.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, drive

PID = "examples.part-only"


def value():
    return next(x for x in a.plugins.list() if x["id"] == PID)["values"]["sites"]


def a_hosts_setting_is_edited_in_its_window_and_saved_only_by_save():
    a.plugins.approve(PID)
    a.plugins.set_settings(PID, {"sites": ""})
    at_ready = []
    seen = drive("hosts", when_ready=lambda: at_ready.append(value()))
    assert seen["before"] == "None: it uses no site", seen["before"]
    assert seen["choices"] == ["None", "Only these sites", "All sites"], seen["choices"]
    assert seen["listed"] == ["news.example.com", "reddit.com", "wikipedia.org"], seen["listed"]  # A to Z
    assert "com (one word" in seen["refused"] and seen["leftInBox"] == "com", seen
    assert seen["afterRemove"] == ["news.example.com", "wikipedia.org"], seen["afterRemove"]
    assert seen["windowFits"], seen
    assert seen["stayedForRefused"], seen  # Save with a refused entry still in the box: the window says why, and stays
    assert seen["stayedAfterDrag"], seen
    assert seen["saved"].startswith("2 sites: news.example.com, wikipedia.org"), seen["saved"]
    assert at_ready == ["news.example.com, wikipedia.org"], at_ready  # the one value Save wrote
    assert seen["reopened"] == ["news.example.com", "wikipedia.org"], seen["reopened"]
    assert "never touches" in seen["allNote"] and "Allow" in seen["allNote"], seen["allNote"]
    assert seen["all"].startswith("All sites"), seen["all"]
    assert seen["afterEscape"].startswith("All sites"), seen["afterEscape"]  # None picked, then Escape: unchanged
    assert value() == "*, news.example.com, wikipedia.org", value()


try:
    timed(a_hosts_setting_is_edited_in_its_window_and_saved_only_by_save)
finally:
    close()
print("hosts setting page checks: ok")
