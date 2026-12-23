#!/usr/bin/env python3
"""Only one thread at a time asks macOS for the keyboard's input source: two at once and macOS ends the whole
process. Each keyboard listener asks as it starts, on its own thread, and the app re-reads the paste key.

  python3 backend/tests/test_keyboard_layout.py
"""
# needs: macos
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pynput._util import darwin
from pynput.keyboard import _darwin as pynput_keys

from waudio.platforms import macos

inside, most, asked, guard = 0, 0, [], threading.Lock()


def slowly(who, answer):
    """answer(), slow enough that another thread not kept waiting is seen inside as well."""
    def ask(*args):
        global inside, most
        with guard:
            inside += 1
            most = max(most, inside)
            asked.append(who)
        time.sleep(0.05)
        try:
            return answer(*args)
        finally:
            with guard:
                inside -= 1
    return ask


def a_listener_starts():
    """What pynput's keyboard listener does first on its thread (its _run looks the name up in its module)."""
    assert pynput_keys.Listener._run.__globals__ is vars(pynput_keys)
    with pynput_keys.keycode_context() as (kind, layout):
        got.append(layout)
        together.wait(10)  # both listeners run on, each with its answer: only the question waits its turn


got, together, wrong = [], threading.Barrier(2), []


def kept(fn):
    def run():
        try:
            fn()
        except BaseException as e:
            wrong.append(repr(e))
    return run


darwin.CarbonExtra.TISCopyCurrentKeyboardInputSource = staticmethod(
    slowly("listener", darwin.CarbonExtra.TISCopyCurrentKeyboardInputSource))
macos._lookup_paste_key = slowly("app", macos._lookup_paste_key)
macos._input_source = slowly("app", macos._input_source)
threads = [threading.Thread(target=kept(f), daemon=True) for f in (a_listener_starts, a_listener_starts, macos.refresh_paste_key)]
for t in threads:
    t.start()
for t in threads:
    t.join(20)
assert not wrong and not any(t.is_alive() for t in threads), wrong
assert asked.count("listener") == 2 and asked.count("app") == 3, asked
assert len(got) == 2 and all(got), "a listener got no keyboard layout"
assert most == 1, f"{most} threads asked macOS for the input source at once"
print("keyboard layout checks: ok")
