#!/usr/bin/env python3
"""The LLM section's editors through what changes around them, in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py), against a stand-in Wbridge: a refused save stays when Wbridge's data changes; an answered question and the
hub going off redraw only what shows them, so added rows, typed text and selects stay where they are; choices are saved over
the programs as they are now.

  python3 backend/tests/test_hub_page_llm_redraw.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import KEYCHAIN, a, close, drive, wb
from wbridge_kit import KEY
from waudio.server.api import Api


def unsaved_rows_and_refusals_stay_through_every_redraw():
    wb.start()
    api = Api(a)
    api.call("POST", "hub/key", {"name": "wbridge", "value": KEY})
    hub = lambda on: api.call("POST", "settings", {"section": "hub", "key": "on", "value": on})
    steps = iter([lambda: wb.models["fast"].__setitem__("label", "Changed outside"), lambda: hub(False),
                  lambda: setattr(wb, "caller_label", "App One, renamed")])
    try:
        seen = drive("llm-redraw", when_ready=lambda: next(steps)())
    finally:
        hub(True)
        KEYCHAIN.pop("wbridge", None)
    assert seen["note"] == "Built in: edit it and save to replace it.", seen["note"]
    assert seen["refused"] == ["opus", 1], seen["refused"]
    for name in ("afterAnswer", "afterHub"):
        assert seen[name] == ["opus", "typed label", "long", 1], (name, seen[name])
    assert "The hub is off" in seen["keyLine"], seen["keyLine"]
    puts = [(x[1], json.loads(x[3])) for x in wb.seen if x[0] == "PUT"]
    assert [p for p, _ in puts].count("/admin/models") == 1, puts
    saved = [b for p, b in puts if p == "/admin/callers"]
    assert len(saved) == 1 and saved[0]["callers"]["app1"]["label"] == "App One, renamed", saved


try:
    timed(unsaved_rows_and_refusals_stay_through_every_redraw)
finally:
    close()
print("LLM page redraw checks: ok")
