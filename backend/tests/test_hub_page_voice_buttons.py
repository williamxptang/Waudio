#!/usr/bin/env python3
"""The voice model page's buttons (frontend/js/panes/model/tts.js), in headless Chrome against a scratch app
(hub_pages_kit.py): the card in use has its Load / Unload and its ⚙︎ beside it, and no button sits inside a card that
is itself a button (a keyboard or a screen reader can't reach a button inside one). The page reads the check's own
empty models and voices folders, never the owner's, and its model is a stand-in's folder (a config.json, no weights).
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_voice_buttons.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import tempfile
from pathlib import Path
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive
from waudio.server.api import Api


def read_setting(key, value):
    assert Api(a).call("POST", "settings", {"section": "read", "key": key, "value": value})[0] == 200, (key, value)


def the_voice_cards_buttons_sit_beside_it():
    was = {k: config.load()["read"][k] for k in ("model", "models_dir", "voices_dir")}
    voice = Path(tempfile.mkdtemp()) / "stand-in-voice"
    voice.mkdir()
    (voice / "config.json").write_text('{"model_type": "qwen3_tts"}')
    try:
        read_setting("models_dir", tempfile.mkdtemp())
        read_setting("voices_dir", tempfile.mkdtemp())
        read_setting("model", str(voice))
        seen = drive("voice-buttons")
        assert seen["card"] == str(voice), seen  # the card in use is the stand-in's
        assert seen["beside"] == [1, 1], seen  # its Load / Unload and its ⚙︎, in the row beside it
        assert seen["inCards"] == 0, seen  # no button inside a card that is itself a button
    finally:
        # the settings file put back, as the trust check does (the settings API refuses the example's model folder when it
        # isn't on this Mac); the running app keeps the stand-in's until it closes, just below, with this file's process
        for k, v in was.items():
            config.set_value("read", k, v)


try:
    timed(the_voice_cards_buttons_sit_beside_it)
finally:
    close()
print("hub page voice button checks: ok")
