#!/usr/bin/env python3
"""The check runner (run.py) running files side by side, on made-up test files in a throwaway folder: up to the number
of workers (one per CPU the machine reports, pinned here), one more only while the machine has room (its CPUs not near
full, the running files' memory inside the dial's budget; one file always runs), a file marked `# alone:` and a
real-model run with nothing beside them, and what a file leaves running charged to it alone, also when runs inside two
files of one run do it.

  python3 backend/tests/test_runner_side_by_side.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import contextlib, os, subprocess, sys, tempfile, types
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner
import testscratch
from runner_kit import QUIET, folder, pair, pinned, room, states, without_kit

CHECKS = []


def check(f):
    CHECKS.append(f)
    return f


@check
def a_machine_too_hot_starts_nothing_more_and_fails_the_run():
    """Critical heat (macOS's own judgement, pinned here): the run starts no file, says each is not run, and fails."""
    d = folder({"test_one.py": "print('one')\n", "test_two.py": "print('two')\n"})
    said = []
    with room(), pinned(runner.THERMAL_ENV, "3"):
        results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=said.append, busy=QUIET, workers=2)
    assert states(results) == {"test_one.py": "not run", "test_two.py": "not run"} and runner.fails(results), results
    assert any("too hot" in line for line in said), said


@check
def a_run_side_by_side_judges_how_busy_the_machine_is_once_before_its_files_start():
    """How busy the machine is (busy(): its stretch on a busy one), asked before each file of a run one at a time, but
    once for a run side by side: before its first file adds to the load, never later, when the load (a minute's
    average) is mostly its own, its alone files' turn included."""
    d = folder({"test_a.py": "print('a')\n", "test_b.py": "print('b')\n", "test_c.py": "# alone: one more turn\nprint('c')\n"})
    cases = [(1, 3), (3, 1)]  # (workers, times asked)
    assert cases
    for workers, asked in cases:
        calls = []
        with room():
            results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None,
                                 busy=lambda: calls.append(1) or 1.0, workers=workers)
        assert set(states(results).values()) == {"ok"} and len(calls) == asked, (workers, len(calls), results)


@check
def a_file_starts_beside_others_only_while_the_machine_has_room_and_one_always_runs():
    """The dial: a run whose memory budget is spent, whose CPUs are near full, or whose machine is warm (serious; each
    pinned here), starts no file beside a running one, and still runs every file, one at a time; without the kit (the
    public copy) its memory budget is read from psutil's figures, the same way."""
    cases = [(runner.BUDGET_ENV, "0", True), (runner.CPU_ENV, "100", True), (runner.THERMAL_ENV, "2", True),  # serious
             (runner.BUDGET_ENV, "", False)]  # (what is pinned, at what ("": not pinned), the kit's dial there: else
    # psutil's figures, a machine whose memory is all in use)
    assert cases
    for name, value, kit in cases:
        marks = Path(tempfile.mkdtemp())
        d = folder(pair(marks, wait=1.5))
        with room(), pinned(name, value), without_kit(kit):
            results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET, workers=2)
        assert states(results) == {"test_one.py": "failed", "test_two.py": "ok"}, (name, kit, results)


if __name__ == "__main__":
    assert CHECKS
    for fn in CHECKS:
        fn()
    print(f"runner dial checks: ok ({len(CHECKS)})")
