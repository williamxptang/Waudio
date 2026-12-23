#!/usr/bin/env python3
"""Settings → LLM (a test per service, a refused model, Stop when idle) in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a stand-in
Wbridge (wbridge_kit.py): a test per backend (Claude's says it spends a real call; a redraw mid-test can't switch the
button on again), a model name Wbridge refuses shows its reason on its row, and Stop when idle ends in Start with its
forms gone.

  python3 backend/tests/test_hub_page_wbridge_probes.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive, wb
from wbridge_kit import Standin
from waudio.wbridge import Wbridge


def a_test_per_backend_and_a_refused_model_name_and_stop_when_idle():
    wb.start()
    wb.test_delay = 4.0  # a test takes a while; the page is redrawn meanwhile
    seen = drive("wbridge-tests")
    assert seen["testing"] is True and seen["testingAfterRedraw"] is True, (seen["testing"], seen["testingAfterRedraw"])  # a redraw mid-test can't re-enable it
    assert seen["testLab"] == "ok"
    assert seen["testAgain"] is True
    assert seen["claudeNote"] is True and seen["testGpubox"] == "Failed: asleep (0.12 s)" and seen["testClaude"] == "Answered in 0.12 s", seen
    assert seen["modelRefused"] == 'model "opus": the name clashes with a generic model name; choose another', seen["modelRefused"]
    assert list(wb.models) == ["fast"], wb.models  # the refused list wasn't kept
    assert seen["formsGone"] is True  # Wbridge stopped: its forms go, typing or not
    assert seen["afterStop"] == ["Start", False, False], seen["afterStop"]
    assert (wb.folder / "stopped").exists() and not wb.up, "Stop when idle didn't stop it"



EVIL = '<img src=x onerror="window.__pwn=1">"it\'s'  # a string that would inject an element, then an attribute, if it were taken as HTML


def what_wbridge_reports_beyond_what_the_page_knows_is_drawn_whole_and_as_text():
    w = Standin()
    w.extra_options = {
        'HOST"<i>1</i>': {"value": "v", "in_force": "v", "source": "default", "applies": "live", "label": EVIL, "help": "<b>help</b> 'q' \"dq\""},
        "JSON_OPT": {"value": {"a": [1, 2]}, "in_force": {"a": [1, 2]}, "source": "default", "applies": "live"},  # M1: an object
        "NULL_NUM": {"value": None, "in_force": None, "default": 5, "source": "default", "applies": "live"},  # M2: no value, a default says number
        "NULL_NONE": {"value": None, "in_force": None, "source": "default", "applies": "live"},  # nothing to go by: text
        "KIND_BOOLEAN": {"value": None, "in_force": None, "kind": "boolean", "source": "default", "applies": "live"},  # an alias for bool
        "KIND_INT": {"value": None, "in_force": None, "kind": "integer", "source": "default", "applies": "live"},
        "KIND_FLOAT": {"value": None, "in_force": None, "kind": "float", "source": "default", "applies": "live"},
        "STR_TRUE": {"value": "true", "in_force": "true", "kind": "bool", "source": "options.json", "applies": "live"}}  # a bool sent as a string
    w.extra_backends = {
        "evil": {"label": EVIL, "health": "answers", "served": "<b>m</b>", "url": "https://e.example/<i>"},
        "nokey": {"label": "nokey", "key": False, "url": "https://nk.example"},  # warn
        "healthkey": {"label": "healthkey", "health": "answers", "served": "k.gguf", "key": False, "url": "https://hk.example"},  # warn, with the key note
        "refused": {"label": "refused", "login": "refused"},  # err
        "silent": {"label": "silent", "url": "https://s.example", "served": "m.gguf"},  # no health: unknown, red, served shown
        "free": {"label": "free", "login": "keychain", "spends_call": False},  # a login, and says a test is free
        "paid": {"label": "paid", "url": "https://p.example", "health": "answers", "served": "p.gguf", "spends_call": True}}
    w.extra_today = {"by_client": {"a": {"calls": 3, "fallbacks": 0}, "b": {"label": "Bee", "calls": 2, "fallbacks": 1}},  # a map of named counts
                     'g<img src=x onerror="window.__pwn=3">': {"label": "<u>grp</u>", "calls": 1, "fallbacks": 0,
                                                              "subs": {"<s>x</s>": {"calls": 1, "fallbacks": 0}, "k": {"label": "Kay", "calls": 2, "fallbacks": 0}}},
                     "total": 7}  # a number: skipped
    w.start()
    a.wbridge = Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05)
    seen = drive("wbridge-extras")
    o = seen["opts"]
    # the hostile option: its label, help and name are text; nothing was injected, no attribute broke
    assert o['HOST"<i>1</i>'] == [EVIL, "input:text:v:" + EVIL, "<b>help</b> 'q' \"dq\"", False], o['HOST"<i>1</i>']
    assert seen["hostile"] == [0, 0, None, 0], seen["hostile"]
    # M1: an object is shown as JSON, with no control, and never sent
    assert o["JSON_OPT"][1] == "none" and '{"a":[1,2]}' in seen["jsonText"], (o["JSON_OPT"], seen["jsonText"])
    # M2: no value and no in_force: the default's kind, else text; the aliases; a bool sent as a string
    assert o["NULL_NUM"][1].startswith("input:number:"), o["NULL_NUM"]
    assert o["NULL_NONE"][1].startswith("input:text:"), o["NULL_NONE"]
    assert o["KIND_BOOLEAN"][1].startswith("select:select-one:file:"), o["KIND_BOOLEAN"]
    assert o["KIND_INT"][1].startswith("input:number:") and o["KIND_FLOAT"][1].startswith("input:number:"), (o["KIND_INT"], o["KIND_FLOAT"])
    assert o["STR_TRUE"][1].startswith("select:select-one:on:"), o["STR_TRUE"]
    assert w.extra_put == {"KIND_INT": 7} and isinstance(w.extra_put["KIND_INT"], int), w.extra_put  # a number, not "7"
    notes = {t.split(":")[0]: note for t, _, note in seen["rows"]}
    lines = {t.split(":")[0]: (t, lvl, notes.get(t.split(":")[0])) for t, lvl in seen["lines"]}  # (a built-in service with no state has a line and no row)
    short = {t.split(":")[0]: (t, lvl) for t, lvl, _ in seen["rows"]}  # Overview's line for each
    assert short["nokey"] == ("nokey: no key set", "warn") and short["healthkey"] == ("healthkey: answers, no key set", "warn"), short
    assert short["silent"] == ("silent: unknown", "err") and short["refused"] == ("refused: login refused", "err"), short
    assert not any("https://" in t for t, _ in short.values()), short  # addresses are the Services tab's
    # the backends: text, and levels warn and err
    t, lvl, note = lines[EVIL]
    assert lvl == "pass" and t == EVIL + ": answers, serving <b>m</b>, https://e.example/<i>", lines[EVIL]
    assert lines["nokey"][:2] == ("nokey: no key set, https://nk.example", "warn"), lines["nokey"]
    assert lines["healthkey"][:2] == ("healthkey: answers, serving k.gguf, no key set, https://hk.example", "warn"), lines["healthkey"]  # M3: the key note stays
    assert lines["refused"][1] == "err" and "its login was refused" in lines["refused"][0] and lines["refused"][2] is True, lines["refused"]
    assert lines["silent"][:2] == ("silent: unknown, serving m.gguf, https://s.example", "err"), lines["silent"]  # M3: no health is red, served shown
    # M4: the real-call note follows spends_call, else the login
    assert lines["free"][2] is False and lines["paid"][2] is True and lines["refused"][2] is True, (lines["free"], lines["paid"])
    # today's counts: a map of named counts is drawn as its children, their own label wins, a number is skipped, text stays text
    text = seen["text"].replace("\n", " ")
    assert "a: 3 calls, 0 fallbacks" in text and "Bee: 2 calls, 1 fallback" in text, text
    assert "by_client" not in text and "total" not in text, text
    assert "<u>grp</u>: 1 call, 0 fallbacks" in text and "<s>x</s>: 1 call, 0 fallbacks" in text and "Kay: 2 calls, 0 fallbacks" in text, text

try:
    timed(a_test_per_backend_and_a_refused_model_name_and_stop_when_idle)
    timed(what_wbridge_reports_beyond_what_the_page_knows_is_drawn_whole_and_as_text)
finally:
    close()
print("wbridge page checks (probes): ok")
