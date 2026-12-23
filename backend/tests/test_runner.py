#!/usr/bin/env python3
"""The check runner (run.py), on made-up test files in a throwaway folder: a file that fails or runs
over its limit fails the run, one over the limit is stopped with everything it started (a helper in
a session of its own too), a helper left running never holds the run, a process it can't read is passed over (never the end of the run), what a file printed before its
limit is kept, the fast set leaves out the real-model runs and --all adds them, only named files run
when named, an unknown option is refused, and every file runs at a lower priority (what it does with the test kit's
harness is checked on its own, and files side by side in test_runner_side_by_side.py). Also the waits it
lends the checks on a slow machine (waits.py: WAUDIO_TEST_SLOW, realtime()).

  python3 backend/tests/test_runner.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import contextlib, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner
import testscratch
from runner_kit import QUIET, alive, folder, states
from waits import SLOW

CHECKS = []


def check(f):
    CHECKS.append(f)
    return f


@check
def a_failing_file_fails_the_run():
    d = folder({"test_good.py": "print('ok')\n", "test_bad.py": "assert 1 == 2, 'broken'\n"})
    results = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    assert states(results) == {"test_bad.py": "failed", "test_good.py": "ok"}, states(results)
    assert "broken" in dict((n, t) for n, _, _, t in results)["test_bad.py"]


@check
def a_file_whose_tool_is_missing_is_skipped_not_failed():
    """`# needs: <tool>` with the tool absent: the file never runs (its failing body isn't reached), it is
    reported as skipped with the tool named; a file whose tools are there runs as usual."""
    d = folder({"test_lacks.py": "# needs: no-such-tool-waudio\nassert False, 'ran'\n",
                "test_has.py": "# needs: python3\nprint('ok')\n"})
    results = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    assert states(results) == {"test_lacks.py": "skipped", "test_has.py": "ok"}, states(results)
    assert "no-such-tool-waudio" in dict((n, t) for n, _, _, t in results)["test_lacks.py"]


@check
def a_file_that_needs_a_system_runs_only_on_it():
    """A file for another system isn't run here, said, and never fails a run, a strict one (CI) included: it isn't a
    missing tool. A missing tool still fails a strict run."""
    other = "linux" if sys.platform == "darwin" else "macos"
    d = folder({"test_linux.py": "# needs: linux\nprint('ok')\n", "test_mac.py": "# needs: macos\nprint('ok')\n",
                "test_both.py": f"# needs: {other}, no-such-tool-here\nprint('ok')\n"})  # another system, and a tool missing
    results = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    on = lambda yes: "ok" if yes else "other system"
    assert states(results) == {"test_linux.py": on(sys.platform.startswith("linux")), "test_mac.py": on(sys.platform == "darwin"),
                               "test_both.py": "other system"}, states(results)
    assert not runner.fails(results, strict=True), "another system's file never fails a strict run"
    assert runner.fails(results + [("test_c.py", 0.0, "skipped", "needs chrome")], strict=True), "a missing tool does"


@check
def a_skip_fails_a_strict_run_only():
    """Locally a skip is reported, not failed; with --strict or on CI it fails the run. Chrome counts as
    missing when it isn't where $CHROME says, or when there is no Chrome for Testing at all ("": never the
    current folder)."""
    skipped = [("test_x.py", 0.0, "skipped", "needs chrome"), ("test_y.py", 1.0, "ok", "")]
    assert not runner.fails(skipped) and runner.fails(skipped, strict=True)
    assert runner.fails([("test_z.py", 1.0, "failed", "")])
    d = folder({"test_c.py": "# needs: chrome\nprint('ok')\n"})
    was, runner.CHROME = runner.CHROME, str(Path(d) / "no-chrome-here")
    try:
        assert runner.missing(Path(d) / "test_c.py") == ["chrome"]
        runner.CHROME = runner.test_chrome(home=tempfile.mkdtemp())  # a home with no Chrome for Testing: ""
        assert runner.CHROME == "" and runner.missing(Path(d) / "test_c.py") == ["chrome"], "no Chrome is skipped"
    finally:
        runner.CHROME = was


@check
def a_file_over_its_limit_is_stopped_with_what_it_started():
    """The file and a process it started (holding its output open) are both gone at the limit."""
    marker = Path(tempfile.mkdtemp()) / "child.pid"
    d = folder({"test_slow.py": f"import subprocess, sys, time, pathlib\n"
                                f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                                f"pathlib.Path({str(marker)!r}).write_text(str(c.pid))\n"
                                f"time.sleep(60)\n"})
    t = time.monotonic()
    results = runner.run(runner.plan(d, slow={}, fast_limit=2), out=lambda line: None, busy=QUIET)
    took = time.monotonic() - t
    assert states(results) == {"test_slow.py": "over the limit"}, states(results)
    assert took < 10, f"the run waited {took:.0f}s for a file limited to 2s"
    assert not alive(int(marker.read_text())), "the process it started is still running"


@check
def a_process_in_a_session_of_its_own_neither_holds_the_run_nor_survives_the_limit():
    """What a harness does: start a helper in its own session, which inherits the file's output."""
    marker = Path(tempfile.mkdtemp()) / "child.pid"
    d = folder({"test_escape.py": f"import subprocess, sys, time, pathlib\n"
                                  f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
                                  f"pathlib.Path({str(marker)!r}).write_text(str(c.pid))\n"
                                  f"time.sleep(60)\n"})
    t = time.monotonic()
    results = runner.run(runner.plan(d, slow={}, fast_limit=2), out=lambda line: None, busy=QUIET)
    assert states(results) == {"test_escape.py": "over the limit"} and time.monotonic() - t < 10, states(results)
    assert not alive(int(marker.read_text())), "the helper in its own session is still running"


@check
def a_process_a_file_leaves_running_is_stopped_and_fails_the_file():
    """A process a file started that still runs when it ends (a helper it never stopped; a stand-in server whose
    supervisor died, its engine in a session of its own) never holds the run: it is stopped, and the file fails
    naming it, whoever its parent is now."""
    helper = "import time; time.sleep(30)"
    cases = {  # how the file leaves it running
        "its own child": "c = subprocess.Popen([sys.executable, '-c', HELPER], start_new_session=True)\npid = c.pid\n",
        "a plugin's (its environment made anew, the run's TMPDIR, no mark)":
            "import os\nc = subprocess.Popen([sys.executable, '-c', HELPER], start_new_session=True,\n"
            "    env={'PATH': os.environ['PATH'], 'TMPDIR': os.environ['TMPDIR']})\npid = c.pid\n",
        "a plugin's whose TMPDIR is a folder in the run's": "import os\nc = subprocess.Popen([sys.executable, '-c', HELPER], "
            "start_new_session=True,\n    env={'PATH': os.environ['PATH'], 'TMPDIR': os.path.join(os.environ['TMPDIR'], 'plugin')})\npid = c.pid\n",
        "orphaned, in its own session": ("out = subprocess.run([sys.executable, '-c', 'import subprocess, sys; '\n"
                                         "    'print(subprocess.Popen([sys.executable, \"-c\", sys.argv[1]], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)', HELPER],\n"
                                         "    capture_output=True, text=True)\npid = int(out.stdout)\n"),
    }
    assert cases
    for how, leaves in cases.items():
        marker = Path(tempfile.mkdtemp()) / "child.pid"
        d = folder({"test_leaves.py": f"import pathlib, subprocess, sys\nHELPER = {helper!r}\n{leaves}"
                                      f"pathlib.Path({str(marker)!r}).write_text(str(pid))\nprint('done')\n"})
        t = time.monotonic()
        (name, _, state, tail), = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET)
        pid = int(marker.read_text())
        assert time.monotonic() - t < 10, (how, "the run waited for it")
        assert state == "failed" and "left 1 process running" in tail and "time.sleep(30)" in tail, (how, state, tail)
        assert not alive(pid), (how, "stopped")


@check
def processes_that_arent_the_runs_own_are_left_alone():
    """The runner stops only what its own files left: a process without its mark, and one with another run's, both
    started while it runs, go on (the owner's own programs, a second run at the same time)."""
    import os
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    env = {k: v for k, v in os.environ.items() if k != runner.LEAK_MARK}
    env["TMPDIR"] = env.get("TEST_SCRATCH_ORIG_TMPDIR", "/tmp")  # the owner's own program: not the run's temp folder
    d = folder({"test_leaves.py": "import subprocess, sys\n"
                                  "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)\n"})
    others = []
    try:
        (_, _, state, tail), = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None,
                                         busy=lambda: (others.extend([subprocess.Popen(sleeper, env=env),
                                                                      subprocess.Popen(sleeper, env={**env, runner.LEAK_MARK: "wt-other-0"})])
                                                       or 1.0))
        assert state == "failed" and "left 1 process running" in tail, (state, tail)  # its own: stopped, named
        assert len(others) == 2 and all(alive(o.pid) for o in others), "never another's"
    finally:
        for o in others:
            o.terminate()


@check
def a_run_inside_a_run_never_stops_the_run_that_started_it():
    """A run started by a check (the runner's own checks start one) ends by stopping what its files left: never the
    runner that started that check, though it carries no file's mark and the run's folder is its TMPDIR (a runner
    started again from its named copy, testscratch.run_named, had both from its start), even when the inner run ends
    within a second of the outer one's start."""
    inner = folder({"test_ok.py": "print('ok')\n"})
    outer = folder({"test_starts_a_run.py": "import os, subprocess, sys\n"
                                           f"r = subprocess.run([sys.executable, {str(runner.HERE / 'run.py')!r}, 'test_ok'], "
                                           f"env={{**os.environ, 'WAUDIO_TESTS_FOLDER': {str(inner)!r}}})\n"
                                           "sys.exit(r.returncode)\n"})
    env = {k: v for k, v in os.environ.items() if k != runner.LEAK_MARK}  # unmarked, its TMPDIR the run's folder
    env.update(WAUDIO_TESTS_FOLDER=str(outer), TMPDIR=os.environ.get("TEST_SCRATCH_RUN") or tempfile.gettempdir())
    r = subprocess.run([sys.executable, str(runner.HERE / "run.py"), "test_starts_a_run"], capture_output=True,
                       text=True, timeout=120 * SLOW, env=env)
    assert r.returncode == 0 and "1 of 1 passed" in r.stdout, (r.returncode, r.stdout[-3000:], r.stderr[-2000:])


@check
def a_process_the_runner_cant_read_is_passed_over_and_never_ends_the_run():
    """macOS refuses to show some processes' environment, and one ending while it is read can come back as a
    SystemError (psutil's proc_environ, wrapping a PermissionError) instead of psutil's own error: either way that
    process isn't the run's to stop, and the run goes on. The process list is a stand-in: the OS can't be made to
    refuse or race on demand."""
    class Proc:
        def __init__(self, pid, environ):
            self.pid, self.info, self._environ = pid, {"create_time": 2.0}, environ

        def environ(self):
            return self._environ()

    def racing():
        raise SystemError("<built-in function proc_environ> returned a result with an exception set")

    def refused():
        raise runner.psutil.AccessDenied(7)

    procs = [Proc(5, racing), Proc(6, refused), Proc(7, lambda: {runner.LEAK_MARK: "run-1"})]
    held = runner.psutil.process_iter
    runner.psutil.process_iter = lambda attrs=None: iter(procs)
    try:
        assert [p.pid for p in runner.left_running("run-1", since=1.0)] == [7]
    finally:
        runner.psutil.process_iter = held


@check
def what_a_file_printed_before_its_limit_is_kept():
    d = folder({"test_talks.py": "import time\nprint('got as far as step 3')\ntime.sleep(60)\n"})
    results = runner.run(runner.plan(d, slow={}, fast_limit=2), out=lambda line: None, busy=QUIET)
    (_, _, state, tail), = results
    assert state == "over the limit" and "got as far as step 3" in tail, tail


@check
def every_file_and_what_it_starts_runs_at_a_lower_priority():
    """So a test run never slows the Waudio in use: the file, and a process it starts, are YIELD_NICE below the runner."""
    d = folder({"test_nice.py": "import os, subprocess, sys\nprint('file', os.nice(0))\n"
                                "print('child', subprocess.run([sys.executable, '-c', 'import os; print(os.nice(0))'], capture_output=True, text=True).stdout.strip())\n"})
    (_, _, state, tail), = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    import os
    want = min(os.nice(0) + runner.YIELD_NICE, 19)  # 19: the lowest priority macOS and Linux give
    assert want > os.nice(0) or os.nice(0) == 19, ("a test run must start below the runner", runner.YIELD_NICE)
    assert state == "ok" and f"file {want}" in tail and f"child {want}" in tail, (want, tail)


@check
def a_runner_already_at_a_low_priority_still_runs_its_files():
    """Started at the lowest priority already (a run inside a niced job): its files still run, there. (macOS refuses
    os.nice at the lowest; Linux clamps it at 19 without a word, so this check can fail only on macOS.)"""
    d = folder({"test_ok.py": "print('ran')\n"})
    code = (f"import os, sys; sys.path.insert(0, {str(Path(runner.__file__).parent)!r}); import run; from pathlib import Path; "
            f"os.setpriority(os.PRIO_PROCESS, 0, 20); "  # the lowest: where nice -n 10 twice lands (os.nice then fails)
            f"print(run.run(run.plan(Path({str(d)!r}), slow={{}}), out=lambda l: None, busy=lambda: 1.0)[0][2])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip().splitlines()[-1:] == ["ok"], (out.stdout[-300:], out.stderr[-600:])


@check
def an_unknown_option_is_refused_before_anything_runs():
    """A typo (--al) must not quietly run the fast set instead."""
    r = subprocess.run([sys.executable, str(runner.HERE / "run.py"), "--al"], capture_output=True, text=True, timeout=10)
    assert r.returncode != 0 and "unknown option: --al" in r.stderr and "passed" not in r.stdout, (r.returncode, r.stdout, r.stderr)


@check
def the_fast_set_leaves_out_the_slow_runs_and_all_adds_them():
    d = folder({"test_a.py": "", "test_b.py": "", "test_models_only.py": ""})
    slow = {("test_a.py", "--real"): 600, ("test_models_only.py", "--config", "x.toml"): 300}
    kw = dict(slow=slow, fast_limit=30, slow_only={"test_models_only.py"})
    fast = [(f.name, args, limit) for f, args, limit in runner.plan(d, **kw)]
    every = [(f.name, args, limit) for f, args, limit in runner.plan(d, every=True, **kw)]
    assert fast == [("test_a.py", (), 30), ("test_b.py", (), 30)], fast
    assert every == fast + [("test_a.py", ("--real",), 600), ("test_models_only.py", ("--config", "x.toml"), 300)], every


@check
def named_files_run_alone_with_their_slow_runs_on_all_and_an_unknown_name_is_refused():
    d = folder({"test_a.py": "", "test_b.py": ""})
    slow = {("test_a.py", "--real"): 600}
    named = [(f.name, args) for f, args, _ in runner.plan(d, names=["test_b"], slow=slow)]
    assert named == [("test_b.py", ())], named
    with_slow = [(f.name, args) for f, args, _ in runner.plan(d, every=True, names=["test_a"], slow=slow)]
    assert with_slow == [("test_a.py", ()), ("test_a.py", ("--real",))], with_slow
    try:
        runner.plan(d, names=["test_nope"])
    except SystemExit as e:
        assert "test_nope.py" in str(e), e
    else:
        raise AssertionError("an unknown test file was accepted")


@check
def every_slow_run_names_a_test_file_that_exists_and_every_file_runs():
    assert runner.SLOW, "the slow set is empty"
    for (name, *args), limit in runner.SLOW.items():
        assert (runner.HERE / name).is_file() and args and limit > runner.FAST_LIMIT_S, (name, args, limit)
    assert runner.SLOW_ONLY <= {name for name, *_ in runner.SLOW}, "a file left out of the fast set never runs"


@check
def a_skipped_real_time_check_is_counted_not_failed():
    """A file that skipped a real-time check (waits.realtime) passes, even a strict run, and the summary
    counts the skip, even when the file printed much more after it."""
    d = folder({"test_timing.py": f"print({runner.waits.SKIPPED_REALTIME!r} + 'a pause')\nprint('x' * 5000)\n"})
    results = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    assert states(results) == {"test_timing.py": "ok"}, states(results)
    assert runner.realtime_skips(results) == 1 and not runner.fails(results, strict=True)


def waits_with(env, code):
    """Run code after `from waits import *` with env set: its output."""
    import os
    p = subprocess.run([sys.executable, "-c", "from waits import *\n" + code], cwd=runner.HERE, capture_output=True,
                       text=True, timeout=20, env={**os.environ, "WAUDIO_NO_REALTIME": "", "WAUDIO_TEST_SLOW": "", **env})
    assert p.returncode == 0, p.stderr
    return p.stdout


@check
def a_slow_machine_waits_longer_and_skips_real_time_checks_out_loud():
    """WAUDIO_TEST_SLOW=3: a wait of 0.1 s still sees a thing that takes 0.2 s; without it, it doesn't; and each
    fast file gets 3 times the time. WAUDIO_NO_REALTIME: realtime() is False and says what it skipped; unset, it is True and silent."""
    late = "import time\nt = time.monotonic()\ntry:\n    wait_until(lambda: time.monotonic() - t > 0.2, timeout=0.1); print('saw it')\nexcept AssertionError: print('gave up')\n"
    assert waits_with({"WAUDIO_TEST_SLOW": "3"}, late).strip() == "saw it"
    assert waits_with({}, late).strip() == "gave up"
    limit = "import run\nprint(run.fast_limit() / run.FAST_LIMIT_S)"
    assert waits_with({"WAUDIO_TEST_SLOW": "3"}, limit).strip() == "3.0" and waits_with({}, limit).strip() == "1.0"
    assert waits_with({"WAUDIO_NO_REALTIME": "1"}, "print(realtime('a pause'))") == SKIP_LINE + "False\n"
    assert waits_with({}, "print(realtime('a pause'))") == "True\n"


SKIP_LINE = runner.waits.SKIPPED_REALTIME + "a pause\n"


@check
def a_busy_machine_stretches_a_files_waits_and_limit_and_skips_its_real_time_checks():
    """busy() before each file: on a busy machine the file gets that many times its limit and its waits
    (WAUDIO_TEST_SLOW) and skips its real-time checks (WAUDIO_NO_REALTIME); on a quiet one, neither."""
    d = folder({"test_busy.py": "import os, time\nprint(os.environ.get('WAUDIO_TEST_SLOW'), os.environ.get('WAUDIO_NO_REALTIME'))\n"
                                "time.sleep(1.5)\n"})
    import os
    inherited = f"{os.environ.get('WAUDIO_TEST_SLOW')} {os.environ.get('WAUDIO_NO_REALTIME')}"  # (a run of this file
    stretched = f"{max(runner.waits.SLOW, 2.0):g} 1"  # on a busy machine has its own stretch, never made smaller)
    cases = [(2.0, "ok", stretched), (1.0, "over the limit", inherited)]  # (the stretch, its state, what it saw)
    assert cases
    for stretch, state, saw in cases:
        results = runner.run(runner.plan(d, slow={}, fast_limit=1), out=lambda line: None, busy=lambda: stretch)
        assert states(results) == {"test_busy.py": state} and results[0][3].startswith(saw), (stretch, results)


@check
def a_strict_run_tells_each_file_it_is_strict():
    """--strict or CI makes the run strict (the runner's own word, fails()); each file it starts sees WAUDIO_STRICT=1 then,
    and never a leftover one in a run that isn't."""
    rows = [(["--strict"], {}, True), ([], {"CI": "1"}, True), ([], {}, False), (["--all"], {"CI": ""}, False)]
    assert rows
    for argv, environ, want in rows:
        assert runner.is_strict(argv, environ) is want, (argv, environ)
    d = folder({"test_env.py": "import os\nprint('STRICT=' + str(os.environ.get('WAUDIO_STRICT')))\n"})
    was = os.environ.get(runner.STRICT_ENV)
    try:
        for strict, saw in ((True, "STRICT=1"), (False, "STRICT=None")):
            runner.export_strict(strict)
            results = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
            assert states(results) == {"test_env.py": "ok"} and saw in results[0][3], (strict, results)
    finally:
        os.environ.pop(runner.STRICT_ENV, None)
        if was is not None:
            os.environ[runner.STRICT_ENV] = was


@check
def how_busy_the_machine_is_comes_from_its_load_per_core():
    cases = [  # (load, cores, stretch)
        (2.0, 10, 1.0), (7.4, 10, 1.0),  # quiet: under 0.75 per core
        (7.5, 10, 1.5), (12.0, 12, 2.0), (40.0, 12, 4.0), (200.0, 10, runner.BUSY_MOST),  # busy, at most BUSY_MOST
    ]
    assert cases
    for load, cores, stretch in cases:
        assert runner.busy_factor(load, cores) == stretch, (load, cores, runner.busy_factor(load, cores))


if __name__ == "__main__":
    assert CHECKS
    for fn in CHECKS:
        fn()
    print(f"runner checks: ok ({len(CHECKS)})")
