"""Helpers for the far-worker tests (test_worker_link*.py): a worker command through delay_link.py, the
stand-in for the internet, and waiting until a far worker is gone."""
import sys
from pathlib import Path

import psutil

from waits import wait_until

TESTS = Path(__file__).resolve().parent


def through_link(worker_script, *extra, one_way_ms=40, jitter_ms=20):
    """(argv, env) that start worker_script --worker behind delay_link.py (extra: its options)."""
    return ([sys.executable, str(TESTS / "delay_link.py"), "--delay-ms", str(one_way_ms), "--jitter-ms", str(jitter_ms),
             *extra, "--", sys.executable, str(worker_script), "--worker"], {})


def gone(pid):
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def nothing_left(w, far_pid):
    """Close the worker; the far one ends too once its engine side has closed."""
    w.close()
    assert not w.alive
    wait_until(lambda: gone(far_pid), what="the far worker to exit")
