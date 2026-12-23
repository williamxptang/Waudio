#!/usr/bin/env python3
"""Read aloud in the browser while it reads (browser/tools/reader-test.mjs, against a stand-in for the app, in a
throwaway headless Chrome): following the reading (Highlight / Scroll with the reading: off by default, the block
playing marked and kept in view, gone on ■). The run the reader files share is reader_kit.py; a choice changed
mid-reading is test_reader_change.py, the rest test_reader_page.py. Each run within the fast set's 30 s.

  python3 backend/tests/test_reader_follow.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node, chrome
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from reader_kit import reads_aloud


if __name__ == "__main__":
    reads_aloud("follow")
    print("reader follow checks: ok")
