#!/usr/bin/env python3
"""The LLM section as Wbridge and the hub change, in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py),
against a stand-in Wbridge (wbridge_kit.py): stopped, Overview says so with Start, every other tab says why it is empty with a
button back, and the key stays reachable; with the hub off, Wbridge's own control and tabs still work and only the question and
the key say the hub is off; a service's HTTP 503 is amber "asleep or loading" only when Wbridge marks it wake_503, else red.

  python3 backend/tests/test_hub_page_llm_states.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, drive, wb
from waudio.server.api import Api


def stopped_every_tab_says_why_and_the_key_stays():
    (wb.folder / "stopped").write_text("")
    try:
        seen = drive("llm-stopped")
    finally:
        (wb.folder / "stopped").unlink()
    text, tone = seen["line"]
    assert text.startswith("Stopped: Wbridge isn't running") and tone == "state-line warn", seen["line"]
    assert seen["button"] == "Start" and seen["lists"] == 0 and seen["ask"] is True, seen
    assert list(seen["tabs"]) == ["models", "programs", "services", "settings"], seen["tabs"]
    for tab, (hidden, said, back, rows) in seen["tabs"].items():
        assert not hidden and back is True and rows == 0, (tab, seen["tabs"][tab])
        assert said == ["Wbridge is stopped, so there is nothing to show here."], (tab, said)
    assert seen["key"] == [True, "llm-advanced"], seen["key"]  # its field is still there, at the end of Advanced
    assert seen["back"] == ["#llm/overview", False], seen["back"]


def the_hub_off_leaves_wbridges_control_and_says_it_where_the_hub_is_needed():
    wb.start()
    api = Api(a)
    assert api.call("POST", "settings", {"section": "hub", "key": "on", "value": False})[0] == 200
    try:
        seen = drive("llm-hub-off")
    finally:
        api.call("POST", "settings", {"section": "hub", "key": "on", "value": True})
    assert seen["line"].startswith("Running.") and seen["button"] == "Restart", seen
    text, box = seen["ask"]
    assert "The hub is off" in text and box is False, seen["ask"]
    assert "The hub is off" in seen["key"] and "Not saved" not in seen["key"], seen["key"]
    assert seen["models"] > 0, seen["models"]
    assert "The hub is off" in seen["model"], seen["model"]  # Model → LLM is the hub's: it says so


def a_503_is_asleep_only_from_a_service_wbridge_marks():
    wb.start()
    was = wb.health
    wb.health = "HTTP 503, certificate pinned"  # gpubox: Wbridge's list marks it wake_503
    wb.extra_backends = {"plain": {"url": "https://plain.example", "health": "HTTP 503"}}  # no mark
    try:
        seen = drive("llm-asleep", when_ready=lambda: setattr(wb, "health", "HTTP 500"))
    finally:
        wb.health, wb.extra_backends = was, {}
    assert seen["rows"]["gpubox"] == ["gpubox: asleep or loading", "warn"], seen["rows"]["gpubox"]
    assert seen["rows"]["plain"] == ["plain: HTTP 503", "err"], seen["rows"]["plain"]
    assert (seen["facts"]["gpubox"], seen["facts"]["plain"]) == ("warn", "err"), seen["facts"]  # the Services tab's line too
    assert seen["failed"]["gpubox"] == ["gpubox: HTTP 500", "err"], seen["failed"]["gpubox"]  # any other failure stays red


try:
    timed(stopped_every_tab_says_why_and_the_key_stays)
    timed(the_hub_off_leaves_wbridges_control_and_says_it_where_the_hub_is_needed)
    timed(a_503_is_asleep_only_from_a_service_wbridge_marks)
finally:
    close()
print("LLM page state checks: ok")
