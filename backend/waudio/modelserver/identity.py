"""The model server's own name and version, read without the app's code (server split phase 3): its name is the one its
contract's fixed header names carry (contract.json), its version the first line of the VERSION file above it (the repo's
today; the server's own repo's after the move).
"""
import re
from pathlib import Path

from . import contract

NAME = contract.header("wait").split("-")[1]  # X-<name>-Wait


def _version(here=Path(__file__).resolve().parent):
    """The first line of the nearest VERSION file above this folder that is a version (A.B.C); "unknown" with none (a
    VERSION file of something else on the way up is passed by)."""
    for folder in here.parents:
        f = folder / "VERSION"
        if f.is_file():
            first = f.read_text(errors="replace").split("\n", 1)[0].strip()
            if re.fullmatch(r"\d+\.\d+\.\d+", first):
                return first
    return "unknown"


VERSION = _version()
