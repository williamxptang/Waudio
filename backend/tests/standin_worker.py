#!/usr/bin/env python3
"""A stand-in model worker for the model server's checks: the real worker protocol (the model server's own worker, waudio.modelserver.worker) with one tiny
handler, so a worker engine (OCR's kind) can be started, watched and stopped without a model; its "ocr" kind reads a
page as one block saying the picture's size, and fails on a 1 x 1 one. STANDIN_START_S in its
environment: the "model" takes that many seconds to load (a slow start).

  python backend/tests/standin_worker.py
"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Echo:
    methods = ("echo",)

    def __init__(self, start):
        time.sleep(float(os.environ.get("STANDIN_START_S", "0")))
        self.info = {}

    def echo(self, args, arrays, call):
        return args, []


class Ocr:
    methods = ("read",)

    def __init__(self, start):
        self.info = {}

    def read(self, args, arrays, call):
        h, w = arrays[0].shape[:2]
        if (w, h) == (1, 1):  # a page it can't read: the worker answers with its error
            raise ValueError("the stand-in can't read a one-pixel page")
        return {"blocks": [{"label": "text", "kind": "text", "text": f"a page {w} x {h}"}]}, []


from waudio.modelserver.worker.__main__ import main
main({"echo": Echo, "ocr": Ocr})
