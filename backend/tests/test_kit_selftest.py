#!/usr/bin/env python3
"""The test kit's own checks of testscratch.py (selftest.py, carried byte for byte from the kit's
release, its block "check"), run as it ships: a plain script. It uses project names and a slot file of its own (from its folder's
path), so it never touches this project's runs; test_testscratch.py is this project's adapted copy beside it.

  python3 backend/tests/test_kit_selftest.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import ast
import subprocess
import sys
from pathlib import Path

from waits import SLOW

SELFTEST = Path(__file__).resolve().parent / "selftest.py"


def the_kits_own_checks_of_testscratch_pass():
    r = subprocess.run([sys.executable, str(SELFTEST)], capture_output=True, text=True, timeout=25 * SLOW)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    listed = next(node.value.elts for node in ast.walk(ast.parse(SELFTEST.read_text()))
                  if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "checks")
    ran = [line for line in r.stdout.splitlines() if line.startswith("ok  ")]
    assert listed and len(ran) == len(listed), (len(listed), r.stdout)  # each of its checks said ok: none left out


the_kits_own_checks_of_testscratch_pass()
print("kit selftest checks: ok")
