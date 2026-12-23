#!/usr/bin/env python3
"""LLM → Settings and what the owner typed, in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a
stand-in Wbridge: a refused save and its words stay while another is saved or changes; a number box holding what isn't a
number removes nothing; one change is sent once; an option named like a secret is a password box.

  python3 backend/tests/test_hub_page_llm_kept.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb


def a_refused_save_stays_and_a_bad_number_removes_nothing():
    wb.start()
    secret = {"value": "sk-do-not-show", "in_force": "sk-do-not-show", "source": "options.json", "applies": "live"}
    wb.extra_options = {"SOME_API_KEY": secret, "MAX_TOKENS": {"value": 900, "in_force": 900, "source": "options.json", "applies": "live"}}
    try:
        seen = drive("llm-kept", when_ready=lambda: [d.__setitem__("RETRY_LIMIT", "9") for d in (wb.options, wb.saved)])
    finally:
        wb.extra_options = {}
    assert seen["ordinary"] == ["number", "900"], seen["ordinary"]  # a count of tokens is no secret
    assert seen["secret"] == ["password", "", "off", False], seen["secret"]
    for name in ("kept", "keptStill"):
        value, words = seen[name]
        assert value == "extreme" and words and "MAIN_EFFORT" in words, (name, seen[name])
    assert seen["bad"] == "That isn't a number: nothing was saved.", seen["bad"]
    puts = [json.loads(x[3]) for x in wb.seen if x[0] == "PUT" and x[1] == "/admin/options"]
    assert puts.count({"DEEPSEEK_URL": "https://saved.example"}) == 1, puts
    assert not any("WBRIDGE_GENERIC_MAX" in x for x in puts) and wb.options["WBRIDGE_GENERIC_MAX"] == 2, puts


try:
    timed(a_refused_save_stays_and_a_bad_number_removes_nothing)
finally:
    close()
print("LLM page kept-text checks: ok")
