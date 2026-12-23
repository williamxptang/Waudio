#!/usr/bin/env python3
"""Settings → LLM (Wbridge) in a headless Chrome (frontend/tools/hub-pages.mjs; hub_pages_kit.py), against a stand-in
Wbridge (wbridge_kit.py): what is being typed stays while another setting changes under the page (and is dropped once typed
back to what is saved), what Wbridge says is built in or still without a key, the backends saved back with a pin and an
explicit wake_503 kept, a refusal named by its row, and a pin's note and its clearing.
(No control door, not answering, and where calls go: test_hub_page_wbridge_doors.py.)

  python3 backend/tests/test_hub_page_wbridge_backends.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome, macos
import json
from modelserver_kit import timed
from hub_pages_kit import close, drive, wb


def typing_stays_and_the_backends_are_saved_back_with_what_the_page_does_not_edit():
    wb.start()
    wb.file_error = "options.json is not a JSON object"  # (the same words shown for options, backends and profiles)
    wb.claude_login, wb.health = "saved token", "not answering"  # what Wbridge says of Claude's login and the GPU box
    step, snaps = [], []

    def at_ready():
        step.append(1)
        if len(step) == 1:  # the typing is in place; another setting changes under the page
            wb.options["GPU_URL"] = wb.saved["GPU_URL"] = "https://gpu.changed:9"
        else:  # the saved backends, looked at (a new address, the old pin kept)
            snaps.append([dict(b) for b in wb.backends])

    seen = drive("wbridge-typing", when_ready=at_ready)
    assert seen["levels"] == {"Claude": "pass", "deepseek": "pass", "gpubox": "err", "spare": "pass", "odd": "pass"}, seen["levels"]  # the GPU box not answering is red
    assert len(seen["builtIn"]) == 1 and seen["builtIn"][0].startswith("Built in, not edited here: claude, ") and "alpha" in seen["builtIn"][0], seen["builtIn"]
    # each service has its facts once, a built-in one Wbridge gives no state for too
    assert len(seen["facts"]) == len({n for n, _ in seen["facts"]}) == 9, seen["facts"]
    assert any(t.startswith("alpha: http://127.0.0.1") for _, t in seen["facts"]) and ["beta", "beta: https://beta.example:8443, certificate pinned"] in seen["facts"], seen["facts"]
    assert not any(t.startswith("lab") for t in seen["builtIn"]), seen["builtIn"]  # route.json's are editable, not listed read-only
    assert seen["keyNote"] == ["No key yet: add ROUTE_LAB=<key> to Wbridge's .env beside server.mjs."], seen["keyNote"]
    assert seen["frozen"][0] == "sonnet" and seen["frozen"][1] == "https://gpu.example:8443", seen["frozen"]  # typing isn't wiped
    assert seen["otherSaved"] == "sonnet", seen["otherSaved"]  # one field's save, another's typing
    assert "AUX_MODEL" not in wb.saved and wb.options["AUX_MODEL"] == "sonnet", (wb.saved, wb.options)  # then emptied: null removed it
    assert seen["fileErrors"] == ["options.json is not a JSON object"] * 3, seen["fileErrors"]  # Wbridge's file errors, plainly
    assert seen["notWaiting"] is False, seen["notWaiting"]  # a next-start setting with nothing waiting doesn't say "after Restart"
    lab = {"name": "lab", "kind": "openai", "url": "https://lab.example/v1", "models": ["lab-1"], "key_env": "ROUTE_LAB", "cert_sha256": "ab" * 32, "wake_503": False}
    assert wb.backends[0] == lab, wb.backends  # the pin and an explicit wake_503: false travel back unchanged
    assert seen["badRow"][0] == 1 and "backends[1]" in seen["badRow"][1], seen["badRow"]  # by its place, not by the name another row has
    assert seen["pinHidden"] is True and seen["pinShown"] is True and seen["pinGone"] is True, (seen["pinHidden"], seen["pinShown"], seen["pinGone"])
    assert snaps and snaps[0][1] == {"name": "lab2", "kind": "openai", "url": "https://new.example/v1", "models": ["l2"], "cert_sha256": "cd" * 32}, snaps
    assert wb.backends[1] == {"name": "lab2", "kind": "openai", "url": "https://newer.example/v1", "models": ["l2"]}, wb.backends  # cleared on request
    assert seen["thawed"] == "https://gpu.changed:9", seen["thawed"]  # typed back to what is saved: the page takes the change
    assert "Applies after Restart" in seen["waits"] and seen["liveOne"] is False, seen
    assert wb.options["MAIN_EFFORT"] == "high" and wb.options["MAIN_MODEL"] == "sonnet", wb.options


try:
    timed(typing_stays_and_the_backends_are_saved_back_with_what_the_page_does_not_edit)
finally:
    close()
print("wbridge page checks (backends): ok")
