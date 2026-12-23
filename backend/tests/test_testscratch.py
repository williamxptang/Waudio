#!/usr/bin/env python3
"""The test scratch kit (testscratch.py, vendored as it is from the owner's shared kit: its self-test, adapted): a run's
short folder, which temp files and sockets land in; the sweep (on by the owner's word, 2026-12-11) removes finished
runs and keeps live ones and the newest failed one, and with it off nothing is removed; one full suite at a time on
this machine, a killed one freeing the slot; bytes
written counted; a folder left in the system temp reported. Uses project names of its own (<project>-st-a / -c) and its
own gate file, never Waudio's runs or another project's.
# needs: macos

  python3 backend/tests/test_testscratch.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import testscratch as ts  # noqa: E402
from project import PROJECT  # noqa: E402

# the self-test's own project names, this project's only (the owner's other projects run the kit's self-test too: a sweep
# here never touches their runs) and its own gate file
A, B, C = (f"{PROJECT}-st-{x}" for x in "abc")
GATE = ts.ROOT / f"{PROJECT}-st-gate.lock"
assert all(n.startswith(PROJECT + "-") for n in (A, B, C, GATE.name)), "only this project's names (a sweep never takes "\
    "another project's self-test runs)"
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("TEST_SCRATCH_RUN", "TEST_GATE_HELD", *ts.ENV)}


def child(code, sweep=True, **kw):
    return subprocess.Popen([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE)!r}); import testscratch as ts; ts.SWEEP = {sweep}\n"
                             f"A, B, C = {A!r}, {B!r}, {C!r}\n{code}"],
                            env=CLEAN_ENV, stdout=subprocess.PIPE, text=True, **kw)


def run_folder_of(proc):
    return Path(proc.stdout.readline().strip())


def a_run_gets_a_short_folder_that_temp_files_and_sockets_land_in():
    p = child("import tempfile, socket, os; r = ts.start_run(A); d = tempfile.mkdtemp(prefix='wp-'); "
              "s = socket.socket(socket.AF_UNIX); s.bind(os.path.join(d, '0123456789ab.sock')); "
              "print(r); print(d); print(os.environ['MAC_CHROMIUM_TMPDIR'])")
    out = p.communicate()[0].split("\n")
    run, made, chrome = Path(out[0]), Path(out[1]), out[2]
    assert p.returncode == 0, out
    assert run.parent == ts.ROOT / A and len(str(run)) <= ts.MAX_RUN_PATH, run
    assert made.parent == run and chrome == str(run), (made, chrome)


def the_next_run_removes_finished_runs_and_keeps_live_ones_and_the_newest_failed():
    live = child("import time; print(ts.start_run(A), flush=True); time.sleep(30)")
    live_dir = run_folder_of(live)
    link = None
    try:
        outside = Path(tempfile.mkdtemp(prefix="keep-"))  # in this file's own run folder: outside the swept project
        own, run = Path(os.environ["TMPDIR"]), Path(os.environ["TEST_SCRATCH_RUN"])  # (this file's folder: the run's, or
        assert outside.parent == own and own in (run, *(f for f in [own] if f.parent == run)), outside  # its own in it)
        (outside / "precious").write_text("x")
        link = f"{ts.ROOT / A}/link-out-{time.time_ns()}"
        os.symlink(outside, link)
        finished = []
        for mark in (False, True, True):  # each start also sweeps: the plain run goes at the next start, a failed one stays until a newer failed one exists
            p = child(f"import os; r = ts.start_run(A); (r / 'data').write_text('x'); os.symlink({str(outside)!r}, r / 'link-in-run'); "
                      f"{'ts.mark_failed(r); ' if mark else ''}print(r)")
            finished.append(Path(p.communicate()[0].strip()))
            assert finished[-1].is_dir(), "a run's own folder is gone right after it ended"
            time.sleep(1.1)  # so the two failed runs differ in age
        child("ts.start_run(A)").wait()
        assert live_dir.is_dir(), "a live run's folder was removed"
        assert not finished[0].exists() and not finished[1].exists(), "finished runs were left behind"
        gone = [f.parent / f".dead-{f.name}" for f in finished[:2]]
        assert not any(g.exists() for g in gone), "finished runs only set aside (.dead-), not removed"
        assert finished[2].is_dir(), "the newest failed run was removed"
        assert (outside / "precious").exists(), "the sweep went through a link and removed files outside the project folder"
        assert os.path.islink(link), "a link that is not a run folder was touched"
    finally:
        live.kill()
        live.wait()
        if link and os.path.islink(link):  # into this file's own run folder (moved, not deleted): none piles up
            os.rename(link, Path(os.environ["TEST_SCRATCH_RUN"]) / Path(link).name)
    assert link and not os.path.lexists(link), "its link left in the swept project's folder (they would pile up)"


def the_sweep_is_on_as_the_owner_said():
    assert ts.SWEEP is True, "the owner switched the sweep on (2026-12-11): finished runs are removed at a run's start"


def with_the_sweep_off_nothing_is_removed():
    first = Path(child("print(ts.start_run(C))", sweep=False).communicate()[0].strip())
    child("ts.start_run(C)", sweep=False).wait()
    assert first.is_dir(), "a finished run was removed although SWEEP is off"
    child("ts.start_run(C)").wait()  # then one with the sweep on: what it left is removed (nothing piles up in C)
    assert not first.exists(), "a finished run stayed with the sweep on"


def a_second_full_suite_waits_for_the_first_and_a_killed_one_frees_the_slot():
    hold = (f"import time\nwith ts.gate('first', path={str(GATE)!r}):\n    print('in', flush=True); time.sleep(30)")
    first = child(hold)
    assert first.stdout.readline().strip() == "in"
    second = child(f"import time; t = time.time()\nwith ts.gate('second', path={str(GATE)!r}):\n    print('got it after', round(time.time() - t, 1))")
    time.sleep(3)
    assert second.poll() is None, "the second run went in while the first held the slot"
    first.send_signal(signal.SIGKILL)
    first.wait()
    said = second.communicate(timeout=15)[0]
    assert "test gate: waiting for first" in said and "got it after" in said, said
    blocker = child(hold)
    assert blocker.stdout.readline().strip() == "in"
    late = child(f"with ts.gate('late', wait=1, path={str(GATE)!r}): print('in')")
    assert late.wait(timeout=20) != 0 and "in" not in late.stdout.read().split("\n"), "a run past its wait limit went in anyway"
    blocker.kill()
    blocker.wait()


def a_program_started_while_holding_the_slot_does_not_keep_it():
    # the started program takes every inheritable descriptor (close_fds=False): only the gate's own descriptor being
    # non-inheritable keeps the slot from staying with it. Both sides run as children, so a gate this check itself
    # runs under (TEST_GATE_HELD) can't make it pass
    holder = child(f"import subprocess, sys\nwith ts.gate('parent', path={str(GATE)!r}):\n"
                   "    s = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], close_fds=False, stdout=subprocess.DEVNULL)\n"
                   "    print('in', s.pid, flush=True)")
    said_in = holder.stdout.readline().split()
    assert said_in[:1] == ["in"], said_in
    started = int(said_in[1])  # (stopped at the end: a check leaves nothing running)
    holder.wait()
    after = child(f"import time; t = time.time()\nwith ts.gate('after', path={str(GATE)!r}, wait=6):\n    print(round(time.time() - t, 1))")
    said = after.communicate(timeout=20)[0].strip().split("\n")
    try:
        os.kill(started, signal.SIGTERM)
    except ProcessLookupError:
        pass
    assert after.returncode == 0 and float(said[-1]) < 3, f"a leftover program kept the slot: {said}"


def bytes_written_by_this_process_are_counted():
    before = ts.written_self()
    assert before is not None, "no write counter on this system"
    run = ts.start_run(B)  # (this file's own run: TEST_SCRATCH_RUN is set)
    with open(run / "blob", "wb") as f:
        f.write(os.urandom(20_000_000))
        f.flush()
        os.fsync(f.fileno())
    grew = ts.written_self() - before
    assert 15_000_000 <= grew <= 60_000_000, grew
    assert sys.platform != "darwin" or ts.disk_written() > 0


def a_run_over_its_write_budget_is_refused_and_one_within_it_or_uncounted_is_not():
    said = ts.over_budget(2_500_000_000, 2)
    assert said and "2.50 GB" in said and "2 GB" in said, said
    for written, budget in ((2_000_000_000, 2), (1, 0.5), (9e12, None), (None, 2)):  # at the budget, under it, no budget, not counted
        assert ts.over_budget(written, budget) is None, (written, budget)


def a_folder_left_in_the_system_temp_is_reported_and_one_in_the_run_folder_is_not():
    run = ts.start_run(B)  # (this file's own run: TEST_SCRATCH_RUN is set)
    before = ts.snapshot()
    stray = Path(tempfile.mkdtemp(prefix="selftestleak-", dir=os.environ["TEST_SCRATCH_ORIG_TMPDIR"]))
    try:
        inside = tempfile.mkdtemp(prefix="selftestleak-")
        new, _ = ts.leaks(before, ("selftestleak-",))
        assert [Path(n).name for n in new] == [stray.name], (new, inside)
        assert ts.leaks(before, ("otherprefix-",))[0] == []
    finally:
        os.rename(stray, run / stray.name)  # tidy, even when a check failed: into the run folder, swept later


if __name__ == "__main__":
    checks = [a_run_gets_a_short_folder_that_temp_files_and_sockets_land_in,
              the_next_run_removes_finished_runs_and_keeps_live_ones_and_the_newest_failed,
              with_the_sweep_off_nothing_is_removed,
              the_sweep_is_on_as_the_owner_said,
              a_second_full_suite_waits_for_the_first_and_a_killed_one_frees_the_slot,
              a_program_started_while_holding_the_slot_does_not_keep_it,
              bytes_written_by_this_process_are_counted,
              a_run_over_its_write_budget_is_refused_and_one_within_it_or_uncounted_is_not,
              a_folder_left_in_the_system_temp_is_reported_and_one_in_the_run_folder_is_not]
    for check in checks:
        check()
        print("ok  ", check.__name__.replace("_", " "))
