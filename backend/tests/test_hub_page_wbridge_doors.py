#!/usr/bin/env python3
"""The LLM section of a Wbridge that can't be controlled or doesn't answer, in a headless Chrome
(frontend/tools/hub-pages.mjs; hub_pages_kit.py), against stand-ins (wbridge_kit.py): with no control door ("no control door
yet": one plain line, no button), one that should run and doesn't answer, and that every LLM call goes to Wbridge (no switch,
no profiles or backends of the hub's own; the page says when its calls would fail).

  python3 backend/tests/test_hub_page_wbridge_doors.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive, wb
from wbridge_kit import KEY, Standin
from waudio.wbridge import Wbridge


def no_control_door_is_one_plain_line_and_no_button():
    old = Standin(door=False)  # no admin-token file, and its /admin answers 404
    old.start()
    a.wbridge = Wbridge(base=old.base, folder=old.folder, run=old.runner, uid=501, poll_s=0.05)
    seen = drive("wbridge-nodoor")
    assert seen["line"].count("Wbridge has no control door yet (it needs a newer Wbridge)") == 1, seen["line"]
    assert "Start works" not in seen["line"] and seen["button"] is False, seen  # it runs: nothing to start, and no door to stop by
    assert "isn't running" not in seen["line"] and "calls fail" not in seen["line"], seen["line"]  # it runs: LLM calls still work
    assert "err" not in seen["overview"][1], seen["overview"]
    assert list(seen["tabs"]) == ["models", "programs", "services", "settings"], seen["tabs"]
    for k, said in seen["tabs"].items():  # every other tab says in one line why it is empty
        assert len(said) == 1 and "no control door yet" in said[0] and "nothing to show" in said[0], (k, said)
    assert seen["back"] == ["#llm/overview", False], seen["back"]  # its "Open Overview" button


def a_wbridge_that_should_run_and_doesnt_answer_offers_restart_and_stop_now_with_or_without_a_door():
    dead = Standin(door=False)  # no token file either; not running, no stopped file
    a.wbridge = Wbridge(base=dead.base, folder=dead.folder, run=dead.runner, uid=501, poll_s=0.05)
    seen = drive("wbridge-down")
    assert seen["menu"] == ["Stop now"], seen["menu"]
    assert seen["stopNow"][0] == "Stop Wbridge now?", seen["stopNow"]
    assert seen["restart"][0] == "Restart Wbridge?" and "isn't answering" in seen["restart"][1] and "just starts it" in seen["restart"][1], seen["restart"]
    assert not dead.runs and not (dead.folder / "stopped").exists(), "a question answered Cancel did something"


def every_llm_call_goes_to_wbridge_so_there_is_no_switch_and_the_page_says_when_calls_would_fail():
    config.set_value("hub", "wbridge_url", wb.route)  # (the hub never opens the owner's own Wbridge)
    a.cfg = config.load()
    seen = drive("wbridge-always")
    assert any("calls fail" in t for t in seen["warn"]) and not any("key" in t for t in seen["warn"]), seen["warn"]
    assert "(optional)" in seen["keyField"] and "not needed unless" in seen["keyField"], seen["keyField"]  # said, never as a warning
    assert seen["heads"] and not {"Profiles", "Backends"} & set(seen["heads"]), seen["heads"]
    assert seen["switch"] is False, "no switch: the LLM is Wbridge's alone"
    # and a call really goes to Wbridge (its pass-through, with the key the hub holds), whatever an older file said about LLM routing
    a.hub.router.backends["wbridge"].set_key(KEY)
    wb.start()
    out = a.hub.ask_llm("fast", "Say hi.")
    assert out["backend"].startswith("wbridge") and out["text"], out
    assert [x[1] for x in wb.seen if x[0] == "POST" and x[1].startswith("/route/v1/")] == ["/route/v1/chat/completions"], wb.seen


try:
    timed(no_control_door_is_one_plain_line_and_no_button)
    timed(a_wbridge_that_should_run_and_doesnt_answer_offers_restart_and_stop_now_with_or_without_a_door)
    timed(every_llm_call_goes_to_wbridge_so_there_is_no_switch_and_the_page_says_when_calls_would_fail)
finally:
    close()
print("wbridge page checks (doors): ok")
