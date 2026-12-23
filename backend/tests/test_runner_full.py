#!/usr/bin/env python3
"""The check runner (run.py) run whole on made-up test files, as a session runs it: files side by side by default
(one at a time with --serial or for files named); only a full run waits for the
machine's one test slot (saying who holds it), a pick of files goes straight in; a run's end says how much its unswept
runs hold, its Chrome copies and at most 20 files by bytes written, and a leak alone fails it.

  python3 backend/tests/test_runner_full.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, select, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner
from project import installed_python
#: what these checks start a run, or a file with a run folder of its own, from: the installed interpreter. A
#: run's named copy of it (testscratch.run_named) is that run's alone: a run with another folder judges it as
#: no copy of its own, the wrong Python (interpreter_guard.stands_for)
PYTHON = installed_python()
import testscratch
from runner_kit import folder, private_outside

CHECKS = []


def check(f):
    CHECKS.append(f)
    return f


def inner_env(**more):
    """The environment for a whole run of the runner inside this check: a run folder of its own (its intended failure
    marks that one FAILED, never this run's, and its size is that folder's), empty stand-ins for the owner's folders,
    no slot held."""
    own = tempfile.mkdtemp(prefix="inner-run-")
    env = {k: v for k, v in os.environ.items() if k != "TEST_GATE_HELD"}  # (an outer full run holds the real one)
    env.update({"TEST_SCRATCH_RUN": own, **{k: own for k in testscratch.ENV}}, WAUDIO_OWN_LOGS=tempfile.mkdtemp(),
               WAUDIO_OWN_SUPPORT=tempfile.mkdtemp(), WAUDIO_SCRATCH_WALK=own,  # (its size: its own folder's walk)
               WAUDIO_BACKGROUND_S="0.5",  # (a short look at the machine's own rate: within this file's limit)
               WAUDIO_TEST_CPU_PERCENT="0", WAUDIO_TEST_MEMORY_BUDGET=str(1 << 50),  # a machine with room, pinned: a
               WAUDIO_TEST_THERMAL_STATE="0")  # run inside this check never depends on how busy this one is
    env.update(more)
    return env


@check
def a_full_run_holds_the_machines_one_test_slot_and_a_pick_does_not():
    """A full run (no files named) waits for the one test slot every project on this Mac shares, saying who holds it;
    a pick of files goes straight in. (The real gate, on a slot file of this check's own.)"""
    d = folder({"test_quick.py": "print('quick')\n"})
    slot = Path(tempfile.mkdtemp()) / "slot.lock"
    env = inner_env(WAUDIO_TESTS_FOLDER=str(d), WAUDIO_TEST_GATE=str(slot))
    holder = subprocess.Popen([PYTHON, "-c", f"import sys, time; sys.path.insert(0, {str(Path(runner.__file__).parent)!r}); "
                               f"import testscratch\nwith testscratch.gate('holder', path={str(slot)!r}):\n    print('in', flush=True); time.sleep(30)"],
                              stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert holder.stdout.readline().strip() == "in"
        cases = [([], True), (["test_quick"], False)]  # (files named, waits for the slot?)
        assert cases
        for names, waits_for_it in cases:
            p = subprocess.Popen([PYTHON, "-u", runner.__file__, *names], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, env=env)
            said, end = "", time.monotonic() + 20
            while time.monotonic() < end and p.poll() is None and "test gate: waiting" not in said:
                if select.select([p.stdout], [], [], 0.2)[0]:
                    said += p.stdout.readline()
            if p.poll() is None and "test gate: waiting" in said:
                p.kill()  # it waits, as it should: no need to wait out the holder
            rest, _ = p.communicate(timeout=20)
            said += rest
            waited = "test gate: waiting for holder" in said
            assert waited == waits_for_it and (waits_for_it or "1 of 1 passed" in said), (names, said[-500:])
    finally:
        holder.kill()
        holder.wait()


@check
def a_change_in_the_owners_own_files_never_fails_a_run():
    """A whole run whose files all pass but one of which changed the owner's own logs and Application Support (here
    stand-in folders): it says
    so with that file and passes (the owner's app and Chrome write there all the time)."""
    logs, support = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    (logs / "waudio.log").write_text("the owner's own line\n")
    (support / "hub").mkdir()
    d = folder({"test_logs.py": f"open({str(logs / 'waudio.log')!r}, 'a').write('a line\\n')\n"
                                f"open({str(support / 'hub' / 'state.json')!r}, 'w').write('{{}}')\n"})
    out = subprocess.run([PYTHON, runner.__file__, "test_logs"], capture_output=True, text=True, timeout=120,
                         env=inner_env(WAUDIO_TESTS_FOLDER=str(d), WAUDIO_OWN_LOGS=str(logs), WAUDIO_OWN_SUPPORT=str(support)))
    assert out.returncode == 0 and "the owner's own files changed while test_logs.py ran: Application Support/hub/state.json, " \
        "logs/waudio.log" in out.stdout, out.stdout[-800:]


@check
def a_full_run_over_its_write_budget_fails_and_one_within_it_passes():
    """A full run whose own processes write more than its budget (WAUDIO_WRITE_BUDGET_GB, a check's run only; the
    project's own is WRITE_BUDGET_GB) fails, saying so; within it, it passes; a pick of files never fails on it."""
    if testscratch.written_self() is None:
        print("skipped (no per-process write counter on this system): the write budget")
        return
    d = folder({"test_heavy.py": "import os, subprocess, sys, tempfile\ndef blob(n):\n    with open(tempfile.mkstemp()[1], 'wb') as f:\n        f.write(os.urandom(n)); f.flush(); os.fsync(f.fileno())\nblob(3_000_000)\n"})
    cases = [((), "0.001", 1, True), ((), "1", 0, False), (("test_heavy",), "0.001", 0, False)]  # (files named, its
    assert cases                                                                   # budget in GB, the exit, said over?)
    for names, budget, code, over in cases:
        out = subprocess.run([PYTHON, runner.__file__, *names], capture_output=True, text=True, timeout=120,
                             env=inner_env(WAUDIO_TESTS_FOLDER=str(d), WAUDIO_WRITE_BUDGET_GB=budget,
                                           WAUDIO_TEST_GATE=str(Path(tempfile.mkdtemp()) / "slot.lock")))
        assert out.returncode == code and ("OVER BUDGET" in out.stdout) == over, (budget, out.stdout[-600:])
        said = f"its write budget: {budget} GB" if not names else "its write budget: full runs only"
        assert "the run's own processes wrote" in out.stdout and said in out.stdout, (names, out.stdout[-600:])


@check
def a_runs_end_says_its_size_copies_and_writers_and_a_leak_alone_fails_it():
    """The runner's own end: a run whose files all pass but that leaves one of Waudio's temp names outside its folder
    fails (exit 1), naming it; it says how much the unswept runs hold, the Chrome profiles copied, and its files by bytes
    written."""
    outside = private_outside()
    d = folder({"test_fine.py": "print('ok')\n",
                "test_leaks.py": f"import tempfile\nprint(tempfile.mkdtemp(prefix='wp-', dir={str(outside)!r}))\n"})
    env = inner_env(WAUDIO_TESTS_FOLDER=str(d), TEST_SCRATCH_ORIG_TMPDIR=str(outside), WAUDIO_TEST_GATE=str(Path(tempfile.mkdtemp()) / "slot.lock"))
    out = subprocess.run([PYTHON, runner.__file__], capture_output=True, text=True, env=env, timeout=120)
    said = out.stdout
    leaked = [l for l in said.splitlines() if l.startswith("LEAKED")]
    try:
        assert out.returncode == 1 and "2 of 2 passed" in said and leaked, said[-1500:]
        assert f"{env['TEST_SCRATCH_RUN']} holds" in said and "Chrome profiles copied in full or not cloned" in said, \
            said[-800:]  # (its size: its own folder's, never every unswept run's)
        if testscratch.disk_written() is not None:
            ranked = [l for l in said.splitlines() if l.startswith("  ") and " MB  test_" in l]
            assert len(ranked) == 2, ranked  # (at most 20 of them: test_runner_scratch.py)
        assert (Path(env["TEST_SCRATCH_RUN"]) / "FAILED").exists(), "its own folder kept for a look"
        own_budget = "none" if runner.WRITE_BUDGET_GB is None else f"{runner.WRITE_BUDGET_GB:g} GB"
        assert testscratch.written_self() is None or f"its write budget: {own_budget}" in said, \
            said[-600:]  # (no override: the project's own budget applies; none: report-only)
        assert not (Path(os.environ["TEST_SCRATCH_RUN"]) / "FAILED").exists(), "never this (passing) run's folder"
    finally:
        outside.rename(Path(os.environ["TEST_SCRATCH_RUN"]) / outside.name)  # into the run's folder: nothing deleted


@check
def a_full_run_runs_its_files_side_by_side_and_a_serial_or_named_run_one_at_a_time():
    """Side by side is the default (one file per CPU the machine reports, two at least here); --serial runs one file
    after another, and so does a run that names its files (a narrow run: debugging)."""
    marks = Path(tempfile.mkdtemp())
    source = ("import pathlib, sys, time\n"
              f"marks = pathlib.Path({str(marks)!r})\n"
              "(marks / (pathlib.Path(__file__).stem + '.on')).write_text('')\n"
              "end = time.monotonic() + 3\n"
              "while len(list(marks.glob('*.on'))) < 2:\n"
              "    if time.monotonic() > end:\n"
              "        sys.exit('ran alone')\n"
              "    time.sleep(0.05)\n")
    d = folder({"test_one.py": source, "test_two.py": source})
    cases = [([], 0, "2 of 2 passed"), (["--serial"], 1, "1 of 2 passed"), (["test_one", "test_two"], 1, "1 of 2 passed")]
    assert cases  # (arguments, exit, said)
    for args, code, said in cases:
        for mark in marks.iterdir():
            mark.rename(Path(tempfile.mkdtemp()) / mark.name)  # (out of the way: nothing deleted)
        out = subprocess.run([PYTHON, runner.__file__, *args], capture_output=True, text=True, timeout=120,
                             env=inner_env(WAUDIO_TESTS_FOLDER=str(d), WAUDIO_TEST_WORKERS="2",
                                           WAUDIO_TEST_GATE=str(Path(tempfile.mkdtemp()) / "slot.lock")))
        assert out.returncode == code and said in out.stdout, (args, out.stdout[-800:])


assert CHECKS
for fn in CHECKS:
    fn()
print(f"runner full-run checks: ok ({len(CHECKS)})")
