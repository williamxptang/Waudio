#!/usr/bin/env python3
"""The LLM section's controls in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a stand-in
Wbridge: an open ▾ menu stays through a redraw and closes on Escape; the control pressed keeps the focus; test results go when
Wbridge stops; a double click starts once; the refused key's link opens Settings with Advanced open; a link clicked before the
page's first answer throws nothing.

  python3 backend/tests/test_hub_page_llm_controls.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb


def the_controls_keep_the_focus_and_old_results_go():
    wb.start()

    def stop():
        (wb.folder / "stopped").write_text("")
        wb.halt()

    steps = iter([lambda: setattr(wb, "in_flight", 2), stop])
    try:
        seen = drive("llm-controls", when_ready=lambda: next(steps)())
    finally:
        wb.in_flight = 0
    assert seen["opened"] == seen["stillOpen"] == [True, "true", False], (seen["opened"], seen["stillOpen"])
    assert seen["escaped"] == [False, "false", True], seen["escaped"]
    assert seen["starts"] == 1, seen["starts"]
    assert seen["oldResults"] and set(seen["oldResults"]) == {1}, seen["oldResults"]
    assert seen["historyFocus"] == "calls", seen["historyFocus"]


def a_refused_keys_link_and_an_early_click():
    wb.start()
    assert drive("llm-refused")["open"] == ["#llm/settings", True, False]
    assert drive("llm-early")["errors"] == []


try:
    timed(the_controls_keep_the_focus_and_old_results_go)
    timed(a_refused_keys_link_and_an_early_click)
finally:
    close()
print("LLM page control checks: ok")
