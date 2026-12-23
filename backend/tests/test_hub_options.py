#!/usr/bin/env python3
"""The owner's options per voice model (backend/waudio/hub/options.py): only read-aloud's sampling (temperature, top_p,
top_k) is kept here, checked whole (known ones, their kinds and ranges); every other service's, and the LLM's (Wbridge
keeps its own), are refused.

  python3 backend/tests/test_hub_options.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.hub import options as options_module
from waudio.hub.options import OptionsError, check


def options_are_checked_whole_per_service():
    cases = [  # (service, options, words the refusal names); None: taken
        ("tts", {"temperature": 0.8, "top_p": 1, "top_k": 50}, None),
        ("tts", {}, None),
        ("tts", {"temperature": 3}, "temperature"),
        ("tts", {"top_p": float("nan")}, "top_p"),
        ("tts", {"thinking": True}, "thinking"),  # not a voice model's
        ("tts", {"top_k": 1.5}, "top_k"),
        ("tts", {"top_k": True}, "top_k"),
        ("tts", ["temperature"], "table"),
        ("asr", {"temperature": 1}, "temperature"),  # dictation takes none
        ("llm", {"effort": "high"}, "effort"),  # the LLM's are Wbridge's: none here
        ("llm", {"temperature": 1}, "temperature"),
    ]
    assert cases
    for service, options, words in cases:
        try:
            check(service, options)
            assert words is None, (service, options, "taken")
        except OptionsError as e:
            assert words and words in str(e), (service, options, str(e))


def the_llm_has_no_options_kept_here_any_more():
    assert set(options_module.TTS_OPTIONS) == {"temperature", "top_p", "top_k"}
    for options in ({"temperature": 0.5}, {"top_p": 0.9, "top_k": 40}):  # the old LLM options (an LLM service) are no service here
        for service in ("llm", "chat"):
            try:
                check(service, options)
            except OptionsError:
                continue
            raise AssertionError(f"{service} options were taken: the LLM's are Wbridge's")


options_are_checked_whole_per_service()
the_llm_has_no_options_kept_here_any_more()
print("hub options checks: ok")
