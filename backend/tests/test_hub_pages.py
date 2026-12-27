#!/usr/bin/env python3
"""The Model pages in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py):
- ASR: "Where it runs" draws the route (the model server, then this Mac, each with its health word) and the model server's own state in
  words; "Show an error" and "Local" are saved as the hub's route and redrawn;
- the LLM section: in the sidebar between Speech and History, its tabs named in the address (#llm alone or unknown: Overview), the tab
  open, typed text and folds kept through a redraw, a question answered by Wbridge, the old #model/llm links led on;
- Model → LLM: the model server's own, no inner tabs: Lite / Fast (Fast asked first, a cancel keeps Lite, Enter chooses as a click does,
  then changed on the model server when it is idle) and no ⚙︎;
- Hub → Model server: "When something fails or is busy" (folded; worded for dictation, read-aloud and page reading), its five settings, a choice saved.

  python3 backend/tests/test_hub_pages.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
from modelserver_kit import timed, wait_for
from hub_pages_kit import KEYCHAIN, a, close, config, drive, p, wb
from hub_kit import STANDIN_LLM
from wbridge_kit import KEY
from waudio.server.api import Api

server = a.hub.router.shown("server")
assert server != "Model server", "the stand-in has a name of its own: the pages must write it"


def the_route_is_drawn_and_the_owners_choice_saved():
    seen = drive("route")
    assert seen["before"] == [[server, "Ready"], ["Local", "Ready"]], seen["before"]  # this Mac's own: Local
    name, tags = seen["onModelServer"]
    assert p["sup"].engines["dictation"].spec.model_name() == "", "the stand-in names no model: the unnamed card is shown"
    assert name == "Model not named", seen["onModelServer"]  # never its engine's id
    assert seen["underLabel"] == [True, True], seen["underLabel"]  # under its label, the label full width
    assert any(t.startswith("Ready") for t in tags), seen["onModelServer"]  # its state, in the page's words (hub.js: serverWords)
    assert [s[0] for s in seen["errorOnly"]] == [server], seen["errorOnly"]
    assert [s[0] for s in seen["reclicked"]] == [server], "a choice clicked again changes nothing"  # (the hub just restarted: maybe "Checking…")
    assert [s[0] for s in seen["mac"]] == ["Local"], seen["mac"]
    assert config.load()["hub"]["asr"] == ["mac"], "saved as the hub's route"
    assert a.hub.settings.asr == ["mac"], "the hub runs with it at once"


def the_llm_section_has_its_tabs_keeps_them_through_a_redraw_and_answers_a_question():
    wb.start()
    KEYCHAIN.pop("wbridge", None)
    # the hub was started again by the check before, and nothing it routes asks the server now: its name is the one carried over
    assert a.hub.router.shown("server") == server, a.hub.router.shown("server")
    seen = drive("llm", when_ready=lambda: Api(a).call("POST", "hub/key", {"name": "wbridge", "value": KEY}))
    try:
        assert seen["nav"][:6] == ["General", "Dictate", "Speech", "mac-driver", "LLM", "History"], seen["nav"]  # the first group, in this order
        assert seen["navOn"] == "LLM", seen["navOn"]
        assert seen["header"] == ["LLM", "Language models for your programs, through Wbridge on this Mac."], seen["header"]
        assert seen["tabs"] == [["overview", "Overview", "true"], ["models", "Models", "false"], ["programs", "Programs", "false"],
                                ["services", "Services", "false"], ["settings", "Settings", "false"]], seen["tabs"]  # #llm: Overview
        text, tone = seen["line"]
        assert text == "Running. Calls running now: 0. Today: 49 calls." and tone == "state-line pass", "no key saved is no warning: " + str(seen["line"])
        assert seen["keyNote"] is True, "that no key is saved, and when it is needed, is said"
        assert seen["services"][:3] == ["Claude: logged in", "deepseek: set up", "gpubox: answers"], seen["services"]
        assert seen["folds"] == [["llm-today", False], ["llm-ask", False]], seen["folds"]  # both folded until opened
        assert seen["hash"] == "#llm/services" and seen["shownPanels"] == ["services"], (seen["hash"], seen["shownPanels"])
        assert "gpubox: answers, serving qwen-test.gguf, https://gpu.example:8443" in seen["facts"], seen["facts"]
        assert seen["keptTab"] == ["models"], "the tab open stays through a redraw"
        assert seen["keptHelp"] == "typed help", "typed in a hidden tab's editor, kept: " + str(seen["keptHelp"])
        assert seen["keptTyping"] == ["Typed, not asked yet", "fast"], seen["keptTyping"]  # typed, never asked: kept through the redraw
        assert seen["keptFolds"] == [True, True], seen["keptFolds"]
        assert seen["keyNoteGone"] is True, "a key saved: nothing said about it"
        answer, meta = seen["answer"]
        assert answer == "from wbridge" and meta.startswith("Wbridge answered in"), seen["answer"]
        assert [x for x in wb.seen if x[1] == "/route/v1/chat/completions"], "the question went to Wbridge's pass-through"
        links = seen["links"]
        for hash, tab in (("#llm/settings", "settings"), ("#llm/programs", "programs"), ("#llm", "overview"), ("#llm/nothing", "overview")):
            assert links[hash] == [hash, tab, "LLM", True], (hash, links[hash])
        for old in ("#model/llm/wbridge", "#model/llm/overview"):  # the old places: the LLM section's Overview
            assert links[old] == ["#llm/overview", "overview", "LLM", True], (old, links[old])
        for old in ("#model/llm/server", "#model/llm"):  # the model server's own: Model → LLM, no inner tabs
            assert links[old] == [old, None, "Model", False], (old, links[old])
        assert seen["modelTabs"] == 0 and seen["modelNote"] and seen["opened"] == "#llm/overview", (seen["modelTabs"], seen["modelNote"], seen["opened"])
    finally:
        KEYCHAIN.pop("wbridge", None)


def the_model_server_tab_switches_servers_mode_after_asking():
    seen = drive("llm-server")
    assert seen["now"].startswith(f"The LLM ({STANDIN_LLM}): Ready on its GPU"), seen
    assert seen["modes"] == [f"{STANDIN_LLM}, Lite", f"{STANDIN_LLM}, Fast"], seen["modes"]  # as the server names them
    assert seen["underLabel"] == [True, True], seen["underLabel"]  # its cards under its label, the label full width
    assert seen["keyed"] and all(seen["keyed"]), seen["keyed"]  # each choice card: in the tab order, says if it's chosen
    assert seen["gears"] == 0 and seen["gearsInButtons"] == 0, seen  # no options here (Wbridge keeps the LLM's), no button in a card
    assert seen["afterCancel"] == [f"{STANDIN_LLM}, Lite"], "a cancelled switch leaves Lite in use"
    assert "Fast" in seen["asked"] and STANDIN_LLM in seen["asked"], seen["asked"]  # asked first (Enter on the card), naming what it switches to
    assert "Changes to Fast" in seen["after"] or "next" in seen["after"], seen["after"]  # the page says so
    q = p["sup"].queue
    assert wait_for(lambda: q.modes()["llm"]["mode"] == "fast", within=10), q.modes()


def the_hub_page_holds_what_happens_when_a_backend_fails_and_the_llm_page_no_longer_does():
    was = config.load()["hub"]["cooldown_s"]
    try:
        seen = drive("hub-fails")
        assert "When something fails or is busy" in seen["heads"], seen["heads"]
        assert seen["labels"] == ["Try the next one", "How many more to try", "Rest a failed backend for",
                                  "Give up on a silent backend after", "Wait for a busy server"], seen["labels"]
        assert "dictation, read-aloud and page reading" in seen["tryNext"], seen["tryNext"]
        assert seen["rest"] == "60" and a.hub.settings.cooldown_s == 60.0 and config.load()["hub"]["cooldown_s"] == 60, seen
    finally:
        Api(a).call("POST", "settings", {"section": "hub", "key": "cooldown_s", "value": was})


try:
    timed(the_route_is_drawn_and_the_owners_choice_saved)
    timed(the_llm_section_has_its_tabs_keeps_them_through_a_redraw_and_answers_a_question)
    timed(the_model_server_tab_switches_servers_mode_after_asking)
    timed(the_hub_page_holds_what_happens_when_a_backend_fails_and_the_llm_page_no_longer_does)
finally:
    close()
print("hub page checks: ok")
