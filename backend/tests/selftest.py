"""Checks of testscratch.py. Run: python3 selftest.py
Uses project names and a gate file of this copy's own (from its folder's path), so two projects' copies never sweep each
other's runs; what a check makes ends up inside a run folder, and at the end this copy's folders and gate file go, for
good (test scratch under /tmp/ts): no later run sweeps a name that only this copy uses, so nothing piles up in /tmp/ts."""
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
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

_ID = hashlib.sha256(str(HERE).encode()).hexdigest()[:6]
A, B, C = f"st{_ID}a", f"st{_ID}b", f"st{_ID}c"  # this copy's own project names
GATE = Path(f"/tmp/ts/st{_ID}-gate.lock")
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("TEST_SCRATCH_RUN", "TEST_GATE_HELD", "TEST_SCRATCH_ORIG_TMPDIR", *ts.ENV)}
# these checks keep several runs alive at once: none takes one of the machine's small-run slots, or it would wait for its own
CLEAN_ENV["TEST_SLOT_HELD"] = "0"


def child(code, sweep=True, **kw):
    return subprocess.Popen([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE)!r}); import testscratch as ts; ts.SWEEP = {sweep}\n{code}"],
                            env=CLEAN_ENV, stdout=subprocess.PIPE, text=True, **kw)


def run_folder_of(proc):
    return Path(proc.stdout.readline().strip())


def a_run_gets_a_short_folder_that_temp_files_and_sockets_land_in():
    p = child(f"import tempfile, socket, os; r = ts.start_run({A!r}); d = tempfile.mkdtemp(prefix='wp-'); "
              "s = socket.socket(socket.AF_UNIX); s.bind(os.path.join(d, '0123456789ab.sock')); "
              "print(r); print(d); print(os.environ['MAC_CHROMIUM_TMPDIR'])")
    out = p.communicate()[0].split("\n")
    run, made, chrome = Path(out[0]), Path(out[1]), out[2]
    assert p.returncode == 0, out
    assert run.parent == Path("/tmp/ts") / A and len(str(run)) <= ts.MAX_RUN_PATH, run
    assert made.parent == run and chrome == str(run), (made, chrome)


def the_next_run_removes_finished_runs_and_keeps_live_ones_and_the_newest_failed():
    mine = ts.start_run(B)  # this process's own run, in another project than the one swept below
    live = child(f"import time; print(ts.start_run({A!r}), flush=True); time.sleep(30)")
    live_dir = run_folder_of(live)
    link = f"/tmp/ts/{A}/link-out-{time.time_ns()}"
    outside = None
    try:
        outside = Path(tempfile.mkdtemp(prefix="keep-", dir=mine))
        (outside / "precious").write_text("x")
        os.symlink(outside, link)
        finished = []
        for mark in (False, True, True):  # each start also sweeps: the plain run goes at the next start, a failed one stays until a newer failed one exists
            p = child(f"import os; r = ts.start_run({A!r}); (r / 'data').write_text('x'); os.symlink({str(outside)!r}, r / 'link-in-run'); "
                      f"{'ts.mark_failed(r); ' if mark else ''}print(r)")
            finished.append(Path(p.communicate()[0].strip()))
            assert finished[-1].is_dir(), "a run's own folder is gone right after it ended"
            time.sleep(1.1)  # so the two failed runs differ in age
        child(f"ts.start_run({A!r})").wait()
        assert live_dir.is_dir(), "a live run's folder was removed"
        assert not finished[0].exists() and not finished[1].exists(), "finished runs were left behind"
        assert not any((f.parent / f".dead-{f.name}").exists() for f in finished[:2]), "finished runs were only set aside (.dead-), not removed"
        assert finished[2].is_dir(), "the newest failed run was removed"
        assert (outside / "precious").exists(), "the sweep went through a link and removed files outside the project folder"
        assert os.path.islink(link), "a link that is not a run folder was touched"
    finally:
        live.kill()
        live.wait()
        if os.path.islink(link):
            os.rename(link, mine / Path(link).name)  # tidy: into this process's run folder, removed with it by a later run
        if outside is not None:
            shutil.rmtree(outside, ignore_errors=True)  # its own folder: it would stay until this project's next run sweeps its run folder


def with_the_sweep_off_nothing_is_removed():
    first = Path(child(f"print(ts.start_run({C!r}))", sweep=False).communicate()[0].strip())
    child(f"ts.start_run({C!r})", sweep=False).wait()
    assert first.is_dir(), "a finished run was removed although SWEEP is off"
    child(f"ts.start_run({C!r})").wait()  # tidy: one run with the sweep on, so this project's folder never holds more than one


WINDOWS_PRELUDE = ("import contextlib, ctypes, ctypes.util, hashlib, json, os, pathlib, re, secrets, shutil, subprocess, sys, tempfile, time\n"
                   "sys.modules['fcntl'] = None\ndel os.getuid\nif hasattr(os, 'O_NOFOLLOW'): del os.O_NOFOLLOW\nsys.platform = 'win32'\n")


def where_windows_lacks_the_unix_parts_a_run_still_starts_without_them():
    """No fcntl, no user ids, sys.platform "win32" (faked before the kit loads): it loads, a run starts under the system
    temp folder, nothing is swept, the slot lets it through, and no named copy or restart is tried."""
    temp = tempfile.mkdtemp(prefix="win-", dir=ts.start_run(B))  # inside this process's own run, so it goes with it
    env = {**CLEAN_ENV, "TMPDIR": temp, "TMP": temp, "TEMP": temp, ts.NAME_ENV: f"{A}-tests", ts.TRIED_ENV: ""}
    code = (f"{WINDOWS_PRELUDE}sys.path.insert(0, {str(HERE)!r}); import testscratch as ts\n"
            f"ts.sweep(ts.ROOT / {A!r}); r = ts.start_run({A!r}); calls = []; os.execv = lambda *a: calls.append('execv')\n"
            "real = ts.named_python; ts.named_python = lambda *a, **k: calls.append('named copy') or real(*a, **k)\n"
            f"ts.run_named({A!r})\ninside = False\nwith ts.gate({A!r}, path=r / 'slot.lock', wait=1):\n    inside = True\n"
            "print(json.dumps([str(r), os.environ['TMPDIR'], calls, inside, sorted(p.name for p in r.iterdir()), os.environ['TEST_SCRATCH_ORIG_TMPDIR']]))")
    runs = []
    for _ in range(2):
        p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr
        run, tmpdir, calls, inside, made, orig = json.loads(p.stdout)
        assert Path(run).parent == Path(temp) / "ts" / A and tmpdir == run, (run, tmpdir)
        assert (calls, inside, made) == ([], True, []), (calls, inside, made)
        runs.append(Path(run))
    assert runs[0] != runs[1] and runs[0].is_dir(), "with no lock to tell a finished run from a live one, a run was swept"
    inner = subprocess.run([sys.executable, "-c", f"{WINDOWS_PRELUDE}sys.path.insert(0, {str(HERE)!r}); import testscratch as ts; print(ts.ROOT)"],
                           env={**env, "TMPDIR": run, "TMP": run, "TEMP": run, "TEST_SCRATCH_ORIG_TMPDIR": orig}, capture_output=True, text=True, timeout=30)
    assert Path(inner.stdout.strip()) == Path(temp) / "ts", ("a process started inside a run has another root", inner.stdout, inner.stderr)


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
    word, started = holder.stdout.readline().split()
    assert word == "in"
    holder.wait()
    try:
        after = child(f"import time; t = time.time()\nwith ts.gate('after', path={str(GATE)!r}, wait=6):\n    print(round(time.time() - t, 1))")
        said = after.communicate(timeout=20)[0].strip().split("\n")
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(started), signal.SIGTERM)  # the started program is this check's own: never left running
    assert after.returncode == 0 and float(said[-1]) < 3, f"a leftover program kept the slot: {said}"


def bytes_written_by_this_process_are_counted():
    before = ts.written_self()
    assert before is not None, "no write counter on this system"
    run = ts.start_run(B)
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


def a_folder_left_in_the_system_temp_is_reported_under_its_own_prefix_only():
    run = ts.start_run(B)
    before = ts.snapshot()
    stray = Path(tempfile.mkdtemp(prefix="selftestleak-", dir=os.environ["TEST_SCRATCH_ORIG_TMPDIR"]))
    try:
        new, _ = ts.leaks(before, ("selftestleak-",))
        assert [Path(n).name for n in new] == [stray.name], new
        assert ts.leaks(before, ("otherprefix-",))[0] == [], "a leftover was reported under a prefix it does not have"
    finally:
        os.rename(stray, run / stray.name)  # tidy: into the run folder, removed with it by a later run


def _alive(run):
    """Someone holds this run's lock: a run of this same copy that is still going."""
    try:
        fd = os.open(run / ".lock", os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def remove_own_folders():
    """This copy's project folders and gate file, for good, once its checks have all passed: a project folder in which a
    run is still alive (this copy's suite run twice at once) stays, for that run's own end to take."""
    for fd in ts._held:  # this process's own runs are over
        os.close(fd)
    ts._held.clear()
    for name in (A, B, C):
        root = ts.ROOT / name
        if not root.is_dir() or root.is_symlink():
            continue
        births = os.open(root / ".births", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(births, fcntl.LOCK_EX)  # no run of this copy is made meanwhile
        try:
            if not any(_alive(entry) for entry in root.iterdir() if entry.is_dir() and not entry.is_symlink()):
                shutil.rmtree(root, ignore_errors=True)  # removes links themselves, never what they point at; the
                                                         # test of this self-test names anything left
        finally:
            os.close(births)
    for gate_file in (GATE, GATE.with_suffix(".info")):
        with contextlib.suppress(FileNotFoundError):
            gate_file.unlink()


if __name__ == "__main__":
    os.environ["TEST_SLOT_HELD"] = "0"  # (as CLEAN_ENV: this process's own runs take none either)
    checks = [a_run_gets_a_short_folder_that_temp_files_and_sockets_land_in,
              the_next_run_removes_finished_runs_and_keeps_live_ones_and_the_newest_failed,
              with_the_sweep_off_nothing_is_removed,
              where_windows_lacks_the_unix_parts_a_run_still_starts_without_them,
              a_second_full_suite_waits_for_the_first_and_a_killed_one_frees_the_slot,
              a_program_started_while_holding_the_slot_does_not_keep_it,
              bytes_written_by_this_process_are_counted,
              a_run_over_its_write_budget_is_refused_and_one_within_it_or_uncounted_is_not,
              a_folder_left_in_the_system_temp_is_reported_under_its_own_prefix_only]
    for check in checks:
        check()
        print("ok  ", check.__name__.replace("_", " "))
    remove_own_folders()  # only once every check passed: a failed one leaves its folders to be looked at
