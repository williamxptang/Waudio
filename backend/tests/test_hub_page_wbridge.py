#!/usr/bin/env python3
"""Settings → LLM (Wbridge: Overview's one button and state, Settings' options) in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a stand-in
Wbridge (wbridge_kit.py) and a stand-in launchctl: the one button follows Wbridge's state (Stopped: Start, no menu; Starting:
"Starting…" disabled; Running: Restart with Stop when idle and Stop now; Stopping: disabled), Stop now and Restart ask
first naming the calls in flight, and a refused option shows Wbridge's own words on that setting (and stays while the
page refreshes). The rest of this page is in test_hub_page_wbridge_backends.py (typing kept, backends saved), _doors.py ("no control
door yet", the switch) and test_hub_page_wbridge_probes.py (a test per backend, a refused model, Stop when idle): one file
was over the 30 s limit.

  python3 backend/tests/test_hub_page_wbridge.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive, wb
from wbridge_kit import Standin
from waudio.wbridge import Wbridge


def the_button_follows_wbridges_state_and_its_questions_name_the_calls_in_flight():
    wb.claude_login, wb.health = "saved token", "not answering"  # what Wbridge says of Claude's login and the GPU box
    wb.delay = 3.0  # Start takes a moment: "Starting…" is on the page meanwhile
    (wb.folder / "stopped").write_text("")  # Wbridge stopped
    step, then = [], []

    def at_ready():
        step.append(1)
        if len(step) == 1:
            wb.in_flight = 2  # two calls in flight
        else:
            then.append((wb.up, (wb.folder / "stopped").exists(), len(wb.runs)))  # after Stop now and Restart were asked and answered "Cancel"
            wb.in_flight = 0

    seen = drive("wbridge", when_ready=at_ready)
    assert seen["stopped"] == ["Start", False, False], seen["stopped"]
    assert seen["starting"] == ["Starting…", True, False], seen["starting"]
    assert wb.runs == [["launchctl", "kickstart", "gui/501/com.wbridge.watchdog"]], wb.runs
    assert seen["running"] == ["Restart", False, True], seen["running"]
    assert "running since" in seen["status"] and "Version 0.1.56" in seen["status"], seen["status"]
    flat = seen["status"].replace("\n", " ")
    assert "Claude: login from a saved token" in flat and "deepseek: key set, https://api.deepseek.example" in flat, flat  # Wbridge's own facts
    assert "gpubox: not answering, serving qwen-test.gguf, https://gpu.example:8443" in flat, flat
    assert seen["amber"] == ["lab: no key yet", "Programs: 28 calls, 3 fallbacks", "opencode: 25 calls, 3 fallbacks",  # Overview
                             "lab: https://lab.example/v1, no key yet"], seen["amber"]  # the Services tab's facts
    assert "chat: 12 calls, 0 fallbacks" in flat and "alpha: 12 calls, 0 fallbacks" in flat and "notes-app: 3 calls, 0 fallbacks" in flat, flat
    assert seen["main"] == "opus", seen["main"]
    # (a) an option that comes with label, help and kind shows them (the kind sent wins over the value's: "3" is a string)
    assert seen["withMeta"] == [["Main model", "The model for the main calls.", "input:text", "Main model"],
                                ["GPU box address", "Where Wbridge finds the GPU box. Used from the next call.", "input:text", "GPU box address"],
                                ["Retry limit", "How many times a failed call is tried again.", "input:number", "Retry limit"]], seen["withMeta"]
    # (b) one that comes with none shows its NAME, no help, and a kind guessed from its value
    assert seen["withoutMeta"] == [["AUX_EFFORT", "", "input:text", "AUX_EFFORT"], ["WBRIDGE_GENERIC_MAX", "", "input:number", "WBRIDGE_GENERIC_MAX"],
                                   ["cache_split", "", "select:select-one", "cache_split"], ["DEEPSEEK_URL", "", "input:text", "DEEPSEEK_URL"]], seen["withoutMeta"]
    first = [k for k in ("WBRIDGE_GENERIC_MAX",) if k in wb.options] + [k for k in ("MAIN_MODEL", "MAIN_EFFORT", "AUX_MODEL", "AUX_EFFORT") if k in wb.options]
    assert seen["order"] == first + [k for k in wb.options if k not in first], (seen["order"], list(wb.options))  # every option once, by group, else in Wbridge's order
    # (c) a backend and a group of today's counts the page has never heard of are drawn: by their fields, and by their key or label
    assert "spare: answers (idle), serving tiny.gguf, https://spare.example" in flat and "odd: https://odd.example" in flat, flat
    assert "tools: 5 calls, 0 fallbacks" in flat and "fetch: 3 calls, 0 fallbacks" in flat and "search: 2 calls, 0 fallbacks" in flat, flat
    assert "Side jobs: 4 calls, 0 fallbacks" in flat and "extras" not in flat, flat
    assert seen["menu"] == ["Stop when idle", "Stop now"] and seen["menuAgain"] == ["Stop when idle", "Stop now"], seen
    assert seen["stopNow"][0] == "Stop Wbridge now?" and "2 calls are running now" in seen["stopNow"][1], seen["stopNow"]
    assert seen["restartAsks"][0] == "Restart Wbridge?" and "2 calls are running now" in seen["restartAsks"][1], seen["restartAsks"]
    assert seen["afterCancel"] == "Restart" and then == [(True, False, 1)], (seen["afterCancel"], then)  # asked, and said no


def a_refused_option_keeps_wbridges_words_and_a_refused_toggle_goes_back():
    wb.start()  # its own: Wbridge running, whatever ran before (a no-op when it already is)
    wb.in_flight = 0
    seen = drive("wbridge-options")
    assert seen["refused"] == "MAIN_EFFORT must be one of low, medium, high, xhigh, max", seen["refused"]  # Wbridge's own words
    assert seen["kept"] == ["MAIN_EFFORT must be one of low, medium, high, xhigh, max", "extreme"], seen["kept"]
    assert seen["toggleRefused"] == ["engine_watch can't be on: no engine file here", "file"], seen["toggleRefused"]  # and it went back
    assert seen["choices"] == ["On", "Off", "Not set"], seen["choices"]
    assert seen["cacheOff"] == "off" and seen["cacheFile"] == "file", (seen["cacheOff"], seen["cacheFile"])  # the saved value, then none
    assert "cache_split" not in wb.saved, wb.saved
    assert wb.options["MAIN_EFFORT"] == "high", wb.options  # a refused value was never saved


def stop_now_is_still_there_while_it_is_stopping():
    w = Standin()
    w.start()
    w.in_flight, w.stopping = 1, "idle"  # a stop when idle under way, a hung call
    a.wbridge = Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05)
    seen = drive("wbridge-stopping")
    assert seen["button"] == ["Stopping…", True, True] and seen["menu"] == ["Stop now"], seen
    assert seen["ask"][0] == "Stop Wbridge now?" and "stopping" in seen["ask"][1], seen["ask"]
    assert [json.loads(x[3])["when"] for x in w.seen if x[1] == "/admin/stop"] == ["now"], "Stop now never reached the door"


try:
    timed(the_button_follows_wbridges_state_and_its_questions_name_the_calls_in_flight)
    timed(a_refused_option_keeps_wbridges_words_and_a_refused_toggle_goes_back)
    timed(stop_now_is_still_there_while_it_is_stopping)
finally:
    close()
print("wbridge page checks: ok")
