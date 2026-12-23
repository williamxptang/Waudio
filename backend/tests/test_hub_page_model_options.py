#!/usr/bin/env python3
"""A voice model's options on the pages (frontend/js/panes/model/choices.js, the ⚙︎ on its card on the model server), in
headless Chrome against a scratch app (hub_pages_kit.py): the button is a text-style gear (the page's own colour); it offers
read-aloud's sampling only (no effort, no thinking: the LLM's options are Wbridge's); they are kept (shown again once the
page redraws from what was saved) and reset to the model's own, which leaves nothing in config.toml; no button sits inside a
card that is itself a button. (An open ⚙︎ through a redraw: test_hub_page_held_redraw.py; the voice page's buttons:
test_hub_page_voice_buttons.py; the model server's LLM cards, which have none: test_hub_pages.py.)
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_model_options.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive
from waudio.server.api import Api


def setting(key, value):
    assert Api(a).call("POST", "settings", {"section": "hub", "key": key, "value": value})[0] == 200, (key, value)


def a_voice_models_options_are_kept_and_reset():
    was = config.load()["hub"]["tts"]
    setting("tts", ["server", "mac"])
    try:
        seen = drive("model-options")
        assert seen["gearText"] == "\u2699\ufe0e", seen["gearText"]  # text style, never an emoji's colours
        assert seen["underLabel"] == [True, True], seen["underLabel"]  # its cards under its label, the label full width
        assert seen["labels"] == ["Temperature", "Top-p", "Top-k"], seen["labels"]  # a voice's sampling, nothing of an LLM's
        assert seen["shownAgain"] == "0.4", seen["shownAgain"]  # kept: drawn again from what was saved
        assert not (config.load()["hub"].get("model_options") or {}).get("tts"), "reset: nothing left"
        assert seen["gearsInButtons"] == 0, seen  # every button beside its card, never inside one
    finally:
        setting("model_options", {})
        setting("tts", was)


try:
    timed(a_voice_models_options_are_kept_and_reset)
finally:
    close()
print("hub page model option checks: ok")
