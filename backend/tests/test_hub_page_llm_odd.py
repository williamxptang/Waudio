#!/usr/bin/env python3
"""The LLM section when what it reads of Wbridge is odd, in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py), against a stand-in Wbridge: a null entry, a list that isn't one, a part that can't be drawn (Wbridge's state
line and button stay). (A read that fails, hangs or comes late: test_hub_page_llm_net.py.)

  python3 backend/tests/test_hub_page_llm_odd.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb


def odd_answers_never_take_the_state_line_or_the_button():
    wb.start()
    seen = drive("llm-odd")
    nulls, lists, thrown = seen["nulls"], seen["notAList"], seen["thrown"]
    for one in (nulls, lists, thrown):
        assert one["button"] == "Restart", one
    assert nulls["line"].startswith("Running.") and nulls["services"] >= 5 and nulls["editors"] == ["models", "choices:app1", "services"], nulls
    assert lists["line"].startswith("Running.") and lists["editors"] == [], lists  # no editor to save an empty list back
    for tab, words in (("models", "models"), ("programs", "programs"), ("services", "services"), ("settings", "settings")):
        assert any(f"Wbridge's {words} can't be read" in t for t in lists["problems"][tab]), (tab, lists["problems"][tab])
    assert thrown["line"].startswith("This can't be shown:") and thrown["services"] >= 5 and "models" in thrown["editors"], thrown


try:
    timed(odd_answers_never_take_the_state_line_or_the_button)
finally:
    close()
print("LLM page odd-answer checks: ok")
