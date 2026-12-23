#!/usr/bin/env python3
"""Read aloud in the browser: a mood the app gives only some voice ages (its mood_ages) is never sent with a voice of
another age; the app refusing one all the same ("mood not for this age") reads again without it; the popup's Mood menu
offers only the moods that suit the chosen voice (browser/tools/reader-test.mjs --only=age; see test_reader_follow.py).

  python3 backend/tests/test_reader_mood_age.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reader_kit import reads_aloud

reads_aloud("age")
print("reader mood age checks: ok")
