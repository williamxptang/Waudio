#!/usr/bin/env python3
"""Settings → LLM → Services, the controls a service reports, in a headless Chrome (frontend/tools/hub-pages.mjs;
hub_pages_kit.py), against a stand-in Wbridge (wbridge_kit.py, neutral names: backends "alpha" with controls ["models"] and "beta"
with ["mode"]): a models control lists each model loaded or not, with a Load or Unload button that is off and says "loading…" while
it runs, and Wbridge's 409 shown plainly; a mode control shows what runs, what is next, and each mode's about, model, slots, ready
time and RAM, and switches only when a mode's button is clicked, sending that mode and nothing else; the control a backend gets comes
from its `controls` list and never from its name; every string Wbridge sends is drawn as text.

  python3 backend/tests/test_hub_page_wbridge_controls.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import a, close, drive, wb
from wbridge_kit import EVIL, Standin
from waudio.wbridge import Wbridge


def posts(w):
    return [(x[0], x[1], json.loads(x[3] or b"{}")) for x in w.seen if x[0] in ("POST", "PUT") and x[1].startswith("/admin/backends/")]


def models_load_and_unload_and_modes_switch_only_on_a_click():
    wb.start()
    wb.modes_state["next"] = "none"  # nothing waiting, said as "none" (as null and ""): no Next line, and the current mode's button says Current
    wb.action_delay = 3.0  # a load takes a while: the button is in flight meanwhile
    step, looked = [], {}

    def at_ready():
        step.append(1)
        if len(step) == 1:  # the page has drawn everything and nobody has clicked
            looked["before"] = (list(posts(wb)), list(wb.mode_calls))
        elif len(step) == 2:  # small is being unloaded by something else: a click on it gets Wbridge's 409
            wb.busy["m-small"] = "unload"
        elif len(step) == 3:  # the first switch was asked; the next one is refused
            looked["modes"] = list(wb.mode_calls)
            wb.mode_status = 409
        elif len(step) == 4:  # the other unload of m-small ends, and the engine has moved on to its next mode
            wb.busy.pop("m-small", None)
            wb.omodels[0]["loaded"] = False
            wb.modes_state.update(current="Deep", next=None)
        elif len(step) == 5:  # the backends stop answering their lists
            wb.list_fail = 502
        else:
            wb.list_fail = 0

    seen = drive("wbridge-controls", when_ready=at_ready)
    assert looked["before"] == ([], []), looked["before"]  # looking at the page loads, unloads and switches nothing
    assert seen["cards"] == [["models", "alpha"], ["mode", "beta"]], seen["cards"]  # (the other backends list no control)
    assert seen["small"] == ["Unload", False, "Unload Small", "loaded, context 8192", None], seen["small"]
    assert seen["big"] == ["Load", False, "Load Big", "not loaded", None], seen["big"]
    assert seen["inFlight"] == ["loading…", True] and seen["inFlightAfterRefresh"] == ["loading…", True], (seen["inFlight"], seen["inFlightAfterRefresh"])
    assert seen["afterPost"] == ["Unload", False], seen["afterPost"]  # right after the POST came back, not only after the next read
    assert seen["loaded"] == ["Unload", False, "loaded"], seen["loaded"]
    assert seen["conflict"] == "that model is already loading or unloading" and seen["conflictButton"] == ["Unload", False], (seen["conflict"], seen["conflictButton"])
    assert seen["modeFacts"] == "Now: FAST · Running: tiny.gguf · State: ready · Default: FAST", seen["modeFacts"]
    assert seen["modes"] == [["FAST", "Quick answers, small model", "model tiny.gguf · slots 4 · ready in 20 s · RAM 5.9 GiB", "Current", True],
                             ["Deep", "<b>Long</b> thinking", "model huge.gguf · slots 1 · ready in 90 s · RAM 46.9 GiB", "Switch to Deep", False]], seen["modes"]
    assert [p for p in posts(wb) if p[0] == "POST" and p[1].endswith("/load")] == [("POST", "/admin/backends/alpha/models/m-big/load", {})], posts(wb)
    assert looked["modes"] == [{"mode": "Deep"}] and "Next: Deep" in seen["switched"], (looked["modes"], seen["switched"])  # that mode, and nothing else
    assert seen["modeRefused"] == "the engine is busy: not now" and wb.mode_calls == [{"mode": "Deep"}, {"mode": "FAST"}], (seen["modeRefused"], wb.mode_calls)
    assert seen["conflictGone"] is True and seen["modeRefusedGone"] is True, (seen["conflictGone"], seen["modeRefusedGone"])
    assert seen["stale"] and all(seen["stale"]) and seen["staleNotes"] == 2, (seen["stale"], seen["staleNotes"])  # every Load, Unload and Switch is off, both lists say so
    assert seen["fresh"] == [[False, False, False, False, True], "Unload"], seen["fresh"]  # read again: the buttons are back (Deep is the current mode)
    assert [p for p in posts(wb) if p[1].endswith("/unload")] == [("POST", "/admin/backends/alpha/models/m-small/unload", {})], posts(wb)


def the_control_a_backend_gets_comes_from_its_controls_list_and_never_its_name():
    w = Standin()
    w.controls = {"alpha": [], "beta": ["models"], "gpubox": ["mode"]}  # the names swapped: alpha is no models backend here, beta is
    w.start()
    old, a.wbridge = a.wbridge, Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05)
    try:
        seen = drive("wbridge-controls-list")
    finally:
        a.wbridge = old
    assert seen["cards"] == [["mode", "gpubox"], ["models", "beta"]], seen["cards"]
    assert seen["alphaButtons"] == 0 and all(x.startswith("beta:") for x in seen["loadButtons"]) and len(seen["loadButtons"]) == 3, seen
    assert seen["switchButtons"] == ["gpubox:Switch to FAST", "gpubox:Switch to Deep"], seen["switchButtons"]
    assert posts(w) == [] and w.mode_calls == [], "a backend was asked to do something"


def strings_wbridge_sends_are_drawn_as_text():
    w = Standin()
    w.models["evil"] = {"tries": ["lab:lab-1"], "label": EVIL, "help": EVIL}
    w.caller_label = EVIL
    w.choices = {"mine": {"gm": "default", "aux": "default", "length": 1, "label": EVIL, "help": EVIL}}
    w.backends.append({"name": EVIL, "kind": "openai", "url": "https://x.example/v1", "models": ["m"]})  # (a name the app refuses to put in a path)
    w.controls[EVIL] = ["models"]
    w.start()
    old, a.wbridge = a.wbridge, Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05)
    try:
        seen = drive("wbridge-hostile")
    finally:
        a.wbridge = old
    assert seen["hostile"] == [0, None, 0], seen["hostile"]  # no element made, no handler run
    assert seen["modelInputs"].count(EVIL) == 2 and "null" not in seen["modelsText"], (seen["modelInputs"], seen["modelsText"][:200])  # label and help, as typed text
    assert EVIL in seen["callersText"] and EVIL in seen["callerInputs"], (seen["callersText"][:300], seen["callerInputs"])
    assert EVIL in seen["backendsText"] and "<b>Long</b> thinking" in seen["backendsText"], seen["backendsText"][:400]
    assert ["models", len(EVIL), True] in seen["cardNames"], seen["cardNames"]  # its card says what the app refused, as text
    assert [x for x in w.seen if "backends/" in x[1]] and not [x for x in w.seen if "img" in x[1]], "a hostile name reached Wbridge's path"


try:
    timed(models_load_and_unload_and_modes_switch_only_on_a_click)
    timed(the_control_a_backend_gets_comes_from_its_controls_list_and_never_its_name)
    timed(strings_wbridge_sends_are_drawn_as_text)
finally:
    close()
print("wbridge page checks (controls): ok")
