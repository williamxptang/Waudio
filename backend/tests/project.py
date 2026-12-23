"""This project's name in the shared test scratch root and the test slot (scratch.py, run.py), and which Python a run's
check runs on: importing it starts nothing."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import testscratch  # (its names only: importing it starts nothing either)

PROJECT = "waudio"
ALSO_READS = "WAUDIO_CHECKS_ALSO_READ"  # in a run's environment, which the kit's "already passed on this state" compares


def also_read(root, *files):
    """One hash of what the checks read that the kit's green_key doesn't see: git's tags (test_version.py) and the settings
    files the real-model runs read (git ignores them). A changed one makes the next run a new one, never "not run"."""
    digest = hashlib.sha256()
    try:
        tags = subprocess.run(["git", "for-each-ref", "refs/tags"], cwd=root, capture_output=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):  # (no git: then the kit has no key either, and refuses nothing)
        tags = b""
    digest.update(tags)
    for f in files:
        digest.update(repr((str(f), Path(f).read_bytes() if Path(f).is_file() else None)).encode())
    return digest.hexdigest()


def installed_python(executable=None):
    """The Python a check runs on, as installed: for the run's named copy (testscratch.run_named: a Python carrying the
    run's name in this run folder's .python/<key>/bin/, its path and prefix gone when the run is swept), the last
    interpreter the run started again from; any other Python is itself. The kit's interpreter_guard.stands_for, for a
    copy without the kit's harness (the public one). Give this, not sys.executable, to anything that keeps the path past
    the run (an app built to start it)."""
    executable = str(executable or sys.executable)
    name, run = os.environ.get(testscratch.NAME_ENV), os.environ.get("TEST_SCRATCH_RUN")
    started_from = [path for path in os.environ.get(testscratch.TRIED_ENV, "").split(os.pathsep) if path]
    copy = Path(executable)
    if (name and run and started_from and copy.name == name and copy.parent.name == "bin"
            and os.path.realpath(copy.parent.parent.parent) == os.path.realpath(Path(run) / ".python")):
        return started_from[-1]
    return executable
