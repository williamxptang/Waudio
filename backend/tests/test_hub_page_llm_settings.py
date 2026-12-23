#!/usr/bin/env python3
"""LLM → Settings in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a stand-in Wbridge
(wbridge_kit.py): its options in three groups, each option once, one the page has never heard of under Advanced, the key
last; a folded group says, without being opened, that one in it waits for a Restart, is typed and not saved, or wasn't taken;
a fold stays open through a redraw.

  python3 backend/tests/test_hub_page_llm_settings.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, drive, wb
from wbridge_kit import KEY
from waudio.server.api import Api

GENERAL = ["WBRIDGE_GENERIC_MAX", "WBRIDGE_CODEX", "WBRIDGE_AGY"]
DEFAULTS = ["MAIN_MODEL", "MAIN_EFFORT", "AUX_MODEL", "AUX_EFFORT"]


def the_options_are_grouped_and_a_closed_fold_says_what_needs_a_look():
    wb.start()
    flag = {"value": None, "in_force": None, "kind": "bool", "source": "default", "applies": "live"}
    waits = {"value": "x", "in_force": "y", "source": "options.json", "applies": "next start", "pending_restart": True}
    wb.extra_options = {"WBRIDGE_AGY": flag, "WBRIDGE_CODEX": flag, "MAIN_EFFORT": {**waits, "pending_restart": False},
                        "MAIN_MODEL": waits, "FUTURE_OPT": waits}  # (FUTURE_OPT: one no page has heard of)
    try:
        seen = drive("llm-settings", when_ready=lambda: Api(a).call("POST", "hub/key", {"name": "wbridge", "value": KEY}))
    finally:
        wb.extra_options = {}
    every = list(dict.fromkeys([*wb.options, "WBRIDGE_AGY", "WBRIDGE_CODEX", "MAIN_EFFORT", "MAIN_MODEL", "FUTURE_OPT"]))
    assert sorted(seen["all"]) == sorted(every) and len(seen["all"]) == len(every), seen["all"]  # each exactly once
    assert seen["general"] == GENERAL, seen["general"]
    assert seen["defaults"] == DEFAULTS, seen["defaults"]
    assert seen["advanced"] == [k for k in every if k not in GENERAL + DEFAULTS] and "FUTURE_OPT" in seen["advanced"], seen["advanced"]
    assert seen["titles"] == ["Wbridge's settings", "Main defaults", "Advanced"], seen["titles"]
    assert seen["keyLast"] is True and seen["closed"] == [False, False], seen
    assert seen["waiting"] == [" · Applies after Restart"] * 2, seen["waiting"]
    assert "not saved yet" in seen["unsaved"] and "not saved yet" not in seen["typedBack"], (seen["unsaved"], seen["typedBack"])
    assert seen["refused"].startswith(" · a change wasn't saved"), seen["refused"]
    assert seen["open"] == [True, False, "#llm/settings", False], seen["open"]


try:
    timed(the_options_are_grouped_and_a_closed_fold_says_what_needs_a_look)
finally:
    close()
print("LLM page settings checks: ok")
