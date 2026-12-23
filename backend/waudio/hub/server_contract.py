"""The model server's contract as the hub keeps it (server_contract.json: a copy of the server's own contract.json,
packaging/linux/CONTRACT.md, kept equal by test_modelserver_contract.py until the server moves to its own repo). The hub
reads the server's header names and caller classes from here, never from the server's code: it runs, and calls the
server, without that code (server split phase 2).
"""
import json
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("server_contract.json")


@lru_cache(maxsize=1)
def load():
    """The contract as data (read once)."""
    return json.loads(FILE.read_text(encoding="utf-8"))


def header(key):
    """A header's fixed name: header("wait") -> the wait header."""
    return load()["headers"][key]["name"]


PRIORITIES = tuple(load()["priorities"])  # a GPU call's class on the model server, first to last
SAMPLE_RATE = load()["sound"]["rate"]  # read-aloud's sound from the model server: samples a second
OCR_PATH = next(s["path"] for s in load()["services"] if s["name"] == "ocr")  # where the model server reads a page
