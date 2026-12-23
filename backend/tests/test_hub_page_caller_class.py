#!/usr/bin/env python3
"""A caller's GPU priority on the Hub page (frontend/js/panes/hub/access.js), in headless Chrome against a scratch app
(hub_pages_kit.py): a new caller's class is "as its kind" until the owner chooses one in its row, and the choice is
kept for that caller.
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_caller_class.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed, wait_for
from hub_pages_kit import a, close, drive


def a_callers_gpu_class_is_chosen_in_its_row():
    a.hub.callers.add("class-check")
    try:
        seen = drive("caller-class")
        assert seen["before"] == "", seen  # by its kind until the owner chooses
        assert wait_for(lambda: a.hub.callers.callers["class-check"].priority == "background", within=3), \
            a.hub.callers.callers["class-check"]
    finally:
        a.hub.callers.remove("class-check")


try:
    timed(a_callers_gpu_class_is_chosen_in_its_row)
finally:
    close()
print("hub page caller class checks: ok")
