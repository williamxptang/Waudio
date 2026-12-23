#!/usr/bin/env python3
"""Settings → LLM, the Models, Programs and Services tabs, in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py), against a stand-in Wbridge (wbridge_kit.py, neutral names: caller "app1", backends "alpha" and "beta"): the four
tabs and what each shows (Overview is where it opens); Models with their source, a built-in one replaceable and not removable,
aliases read-only; Callers with label and help, the template caller shown with no choices, a choice saved by sending the GET's own
body back; and Wbridge's own refusal of a save that would break a caller's choice shown next to what was saved (models, choices,
backends), nothing written.

  python3 backend/tests/test_hub_page_wbridge_tabs.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb

BROKEN = 'this would break app1\'s choices (choice "mine": gm model "labonly" would have no working backend); change the choice first'


def the_four_tabs_show_models_callers_and_a_refused_save_says_which_choice_it_would_break():
    wb.start()
    wb.models["labonly"] = {"tries": ["lab:lab-1"]}  # a model of route.json that one of app1's choices needs
    wb.models["mine"] = {"tries": ["lab:lab-1"]}  # a model named as a choice is: a refusal about the choice must not land on this row
    wb.choices = {"mine": {"gm": "labonly", "aux": "default", "length": "long", "weight": 3, "flag": True}}  # (weight and flag: Wbridge's, the page doesn't know them)
    snap = []

    def at_ready():  # the first choice saved: what Wbridge was sent and what it kept
        body = json.loads([x for x in wb.seen if x[0] == "PUT" and x[1] == "/admin/callers"][-1][3])
        snap.append((body, json.loads(json.dumps(wb.choices))))

    seen = drive("wbridge-tabs", when_ready=at_ready)
    assert seen["tablistLabel"] == "LLM sections", seen["tablistLabel"]
    assert seen["labels"] == ["Overview", "Models", "Programs", "Services", "Settings"] and seen["start"] == ["overview"] and seen["statusHasState"] is True, seen
    assert seen["models"] == ["models"] and seen["programs"] == ["programs"], seen
    rows = {r[0]: r for r in seen["modelRows"]}
    assert list(rows) == ["default", "deepseek", "local", "claude", "fast", "labonly", "mine"], list(rows)
    assert rows["default"][1:3] == [True, False] and rows["default"][3].startswith("Built in: "), rows["default"]  # replaceable, not removable
    assert rows["fast"][1:] == [False, True, "route.json."], rows["fast"]
    assert seen["aliases"] == ["quick → local"], seen["aliases"]
    assert seen["callerHead"][0][:2] == ["generic", "Programs"] and seen["callerHead"][0][3:] == [False, True], seen["callerHead"]  # the template: no choices
    assert seen["callerHead"][1][:3] == ["app1", "App One", "App one's Model box names one of these choices."] and seen["callerHead"][1][3] is True, seen["callerHead"]
    assert seen["choiceRows"] == [["main", "short", "default", False], ["mine", "long", "labonly", True]]
    assert seen["lengthOptions"] == ["", "dynamic", "short", "long", "none"], seen["lengthOptions"]  # length is one of Wbridge's four words, seen["choiceRows"]
    body, kept = snap[0]
    assert body["callers"]["generic"]["label"] == "Programs" and body["callers"]["app1"]["label"] == "App One", body  # the GET's own body went back
    assert body["callers"]["app1"]["choices"]["main"]["length"] == "long" and kept["main"]["length"] == "long" and kept["mine"]["gm"] == "labonly", (body, kept)
    assert body["callers"]["app1"]["choices"]["mine"]["weight"] == 3 and body["callers"]["app1"]["choices"]["mine"]["flag"] is True, body  # an untouched field keeps its type
    assert seen["choiceRefused"] == ["main", 'choice "main": gm names "nope", which is not a model app1 can run'], seen["choiceRefused"]  # next to that choice
    assert wb.choices["main"]["gm"] == "default", wb.choices  # nothing was written
    assert seen["modelRefusedOnRows"] == [], seen["modelRefusedOnRows"]  # it names choice "mine", and a model "mine" is no place for it
    assert seen["modelRefused"] == BROKEN and seen["modelRefusedStays"] == BROKEN, (seen["modelRefused"], seen["modelRefusedStays"])
    assert "labonly" in wb.models, wb.models
    assert seen["backendRefused"] == BROKEN and [b["name"] for b in wb.backends] == ["lab", "lab2"], (seen["backendRefused"], wb.backends)
    assert seen["replaced"] == [["claude:replacement", "route.json.", True]], seen["replaced"]  # a built-in replaced: now route.json's
    assert wb.models["local"] == {"tries": ["claude:replacement"], "params": {}}, wb.models["local"]
    assert wb.models["fast"] == {"tries": ["lab:lab-1", "claude:claude-sonnet-5-5"], "params": {"temperature": 0.5}, "label": "Fast one"}, wb.models["fast"]  # what the page doesn't edit
    assert not [x for x in wb.seen if "/admin/profiles" in x[1]], "the old /admin/profiles was asked"


try:
    timed(the_four_tabs_show_models_callers_and_a_refused_save_says_which_choice_it_would_break)
finally:
    close()
print("wbridge page checks (tabs): ok")
