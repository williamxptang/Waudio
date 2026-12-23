#!/usr/bin/env python3
"""Runs Waudio's checks, each test file in its own process under a time limit: the shared plain-file runner
(harness/plain_runner.py says what it does) with Waudio's facts.

  python3 backend/tests/run.py              the fast set: every change
  python3 backend/tests/run.py --all        fast + slow: once before merging to main
  python3 backend/tests/run.py test_read    only these files (with --all, also their slow runs)
  python3 backend/tests/run.py --changed    only the files this branch's change reaches (--base=REF,
                                                                 main by default); the fast set when it can't tell
  python3 backend/tests/run.py --serial     one file at a time (debugging)

A run that already passed on exactly this state is not run again: it says so and exits 75, never 0 (TEST_AGAIN=1 runs it
anyway). The real-model runs read your models from the main checkout's config.toml.
"""
import os, signal, subprocess, sys
from pathlib import Path

import waits  # its SLOW (how much slower this machine is), not this file's SLOW runs
try:  # the owner's test kit's harness: its facts first, before any of its modules is imported
    import harness_settings
except ModuleNotFoundError as missing:  # only the public copy leaves it out (publish/export.py); here
    if missing.name != "harness_settings":  # (here test_testkit_pin.py fails on a harness file gone,
        raise                                # and test_runner_harness.py when the guards are off)
    harness_settings = None
from harness import plain_runner
from project import ALSO_READS, PROJECT, also_read  # (not scratch: importing it would start a run before the gate)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from waudio import NAME  # noqa: E402


def main_config():
    """The main checkout's config.toml (your models): a worktree's own copy is only the example's."""
    try:
        common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=HERE,
                                capture_output=True, text=True, timeout=10).stdout.strip()
        return str(Path(common).parent / "config.toml") if common else str(HERE.parents[1] / "config.toml")
    except (OSError, subprocess.SubprocessError):
        return str(HERE.parents[1] / "config.toml")


plain_runner.configure(
    __file__, project=PROJECT, app_name=NAME, waits=waits, settings=harness_settings,
    slow={  # file and its arguments -> limit in seconds: the runs with real models
        ("test_live.py", "--real"): 900,
        ("test_engine.py", "--real"): 900,
        ("test_asr_draft.py", "--real"): 900,
        ("test_breeze.py", "--real"): 300,
        ("test_tricky_text.py", "--real"): 900,
        ("test_worker_crash.py", "--real"): 60,
        ("test_memory.py", "--config", main_config()): 300,
    },
    slow_only={"test_memory.py",  # nothing to check without the real models: not in the fast set
               "test_worker_crash.py"},  # a real segfault leaves a macOS crash report each run
    # the temp names Waudio's own code and checks make: one outside the run's folder fails the run
    leak_prefixes=("wp-", "wt-", "wa-", "waudio-", "modelserver-", "plugin-checks-", "plugin-pyc-", "plugins-",
                   "fakehost-", "fake-nvidia-smi-", "ct-smoke-", "install-release-"),
    # names other programs make too (Python's default tmp…): said, never a failure
    report_prefixes=("tmp", "hub-", "host-", "held-", "deploy-"),
    source="backend/",
    extension_env="WAUDIO_EXTENSION_DIR",  # (waudio.browsers.EXTENSION_DIR; test_browsers.py keeps them alike)
)

if __name__ == "__main__":
    signal.signal(signal.SIGTERM, plain_runner._stopped)
    os.environ[ALSO_READS] = also_read(HERE, main_config(), os.environ.get("WAUDIO_CONFIG") or HERE.parents[1] / "config.toml")
    sys.exit(plain_runner.main())
sys.modules[__name__] = plain_runner  # imported (the runner's own checks): their patches reach the module that runs
