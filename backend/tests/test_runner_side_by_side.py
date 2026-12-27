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
from runner_kit import QUIET, alive, folder, pair, pinned, room, states, without_kit

CHECKS = []


def check(f):
    CHECKS.append(f)
    return f


@check
def files_start_one_at_a_time_so_each_shows_before_the_next():
    """Side by side, one file starts per look at the machine (a quarter second): what it takes shows in the next
    look, and a whole batch never starts before the dial has seen any of it."""
    starts = Path(tempfile.mkdtemp())
    body = ("import pathlib, psutil, time\n"  # (when the runner started it: not when its Python got going, which varies)
            f"pathlib.Path({str(starts)!r}, pathlib.Path(__file__).stem).write_text(str(psutil.Process().create_time()))\n"
            "time.sleep(2)\n")
    d = folder({"test_a.py": body, "test_b.py": body, "test_c.py": body})
    with room():
        results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET, workers=3)
    assert set(states(results).values()) == {"ok"}, results
    at = sorted(float(f.read_text()) for f in starts.iterdir())
    assert len(at) == 3 and all(later - earlier >= 0.2 for earlier, later in zip(at, at[1:])), at


@check
def files_run_side_by_side_up_to_the_number_of_workers():
    """With two workers, two files run at the same time; with one, one after the other."""
    cases = [(2, 15, {"test_one.py": "ok", "test_two.py": "ok"}),  # (workers, how long each waits, each file's state)
             (1, 1.5, {"test_one.py": "failed", "test_two.py": "ok"})]
    assert cases
    for workers, wait, expected in cases:
        marks = Path(tempfile.mkdtemp())
        d = folder(pair(marks, wait))
        with room():
            results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET, workers=workers)
        assert states(results) == expected, (workers, results)


@check
def the_number_of_workers_is_one_per_cpu_the_machine_reports():
    """No fixed count: one worker per CPU (the owner's standard), at least one; WAUDIO_TEST_WORKERS pins it, in a check's
    run only."""
    cases = [(18, None, True, 18), (1, None, True, 1), (None, None, True, os.cpu_count() or 1), (18, "3", True, 3),
             (18, "3", False, 18)]  # (cpus, pin, a run a check started, workers): a real run never takes the pin
    assert cases
    for cpus, pin, checks_run, workers in cases:
        with pinned(runner.WORKERS_ENV, pin or ""):  # ("": not pinned)
            got = runner.workers(cpus, checks_run=checks_run)
            assert got == workers, (cpus, pin, checks_run, got)
    cases = [({"TEST_SCRATCH_RUN": "/tmp/ts/waudio/abc123"}, False),  # (its environment, a check's run?): a real run
             ({"TEST_SCRATCH_RUN": "/tmp/ts/waudio/abc123", "WAUDIO_TESTS_FOLDER": "/tmp/made-up"}, True)]  # restarted
    assert cases                                                     # from its named copy has a run folder too
    for env, checks_run in cases:
        with pinned("TEST_SCRATCH_RUN", env["TEST_SCRATCH_RUN"]), pinned("WAUDIO_TESTS_FOLDER", env.get("WAUDIO_TESTS_FOLDER", "")):
            assert runner.a_checks_run() == checks_run, (env, runner.a_checks_run())
    with pinned(runner.WORKERS_ENV, "lots"):  # a pin that is no number is refused in plain words, never a traceback
        try:
            runner.workers(18)
        except SystemExit as refused:
            assert runner.WORKERS_ENV in str(refused), refused
        else:
            raise AssertionError("a pin that is no number was taken")


@check
def a_file_marked_alone_and_a_real_model_run_have_nothing_beside_them():
    """A file whose first lines say `# alone: <why>`, and a real-model run (a slow run, with its arguments), run with
    no other file beside them; the others still run side by side."""
    times = Path(tempfile.mkdtemp())
    start = "import pathlib, psutil, sys, time\nstart = psutil.Process().create_time()\n"
    end = (f"(pathlib.Path({str(times)!r}) / (pathlib.Path(__file__).stem + '-' + '-'.join(sys.argv[1:]))).write_text(f'{{start}} {{time.time()}}')\n")
    body = start + "time.sleep(1)\n" + end
    marks = Path(tempfile.mkdtemp())  # the others wait for each other: a busy machine can start one seconds after another
    meet = (start + f"marks = pathlib.Path({str(marks)!r})\n(marks / pathlib.Path(__file__).stem).write_text('')\n"
            "until = time.monotonic() + 15\nwhile len(list(marks.iterdir())) < 2 and time.monotonic() < until:\n    time.sleep(0.05)\n" + end)
    d = folder({"test_a.py": meet, "test_b.py": meet, "test_c.py": meet,
                "test_lonely.py": "# alone: it measures real time\n" + body, "test_model.py": body})
    with room():
        results = runner.run(runner.plan(d, every=True, slow={("test_model.py", "--real"): 20}, fast_limit=20),
                             out=lambda line: None, busy=QUIET, workers=4)
    assert set(states(results).values()) == {"ok"}, results
    spans = {f.name: tuple(map(float, f.read_text().split())) for f in times.iterdir()}
    assert len(spans) == 6, spans
    overlaps = lambda a, b: a[0] < b[1] and b[0] < a[1]
    for lone in ("test_lonely-", "test_model---real"):
        assert not any(overlaps(spans[lone], span) for name, span in spans.items() if name != lone), (lone, spans)
    assert any(overlaps(spans[a], spans[b]) for a in ("test_a-", "test_b-", "test_c-")
               for b in ("test_a-", "test_b-", "test_c-") if a < b), ("the others side by side", spans)


@check
def a_process_left_running_is_charged_to_the_file_that_left_it_when_files_run_side_by_side():
    """Each file has a temp folder of its own: a plugin's process it leaves (no mark, its TMPDIR the file's) fails
    that file alone, never the file running beside it."""
    marker = Path(tempfile.mkdtemp()) / "child.pid"
    d = folder({"test_leaves.py": "import os, pathlib, subprocess, sys, time\n"
                                  "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True,\n"
                                  "    env={'PATH': os.environ['PATH'], 'TMPDIR': os.environ['TMPDIR']})\n"
                                  f"pathlib.Path({str(marker)!r}).write_text(str(c.pid))\n"
                                  "time.sleep(1.5)\n",  # (it ends after the file beside it, which sees its process)
                "test_beside.py": "import pathlib, time\n"
                                  f"while not pathlib.Path({str(marker)!r}).exists():\n    time.sleep(0.05)\n"})
    with room():
        results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET, workers=2)
    assert states(results) == {"test_leaves.py": "failed", "test_beside.py": "ok"}, results
    assert not alive(int(marker.read_text())), "stopped"


@check
def runs_inside_two_files_of_one_run_never_take_each_others_processes():
    """Two files of one run each start a run of their own (the runner's checks do), side by side: each inner run's
    files get folders inside the file's own TMPDIR, so a process one leaves (a plugin's: no mark, its TMPDIR its
    file's) fails that file alone, never the other run's file that ends while it still runs."""
    shared = Path(tempfile.mkdtemp())  # the run's folder both files are in
    marker = Path(tempfile.mkdtemp()) / "child.pid"
    leaves = folder({"test_leaves.py": "import os, pathlib, subprocess, sys, time\n"
                                       "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True,\n"
                                       "    env={'PATH': os.environ['PATH'], 'TMPDIR': os.environ['TMPDIR']})\n"
                                       f"pathlib.Path({str(marker)!r}).write_text(str(c.pid))\ntime.sleep(1.5)\n"})
    beside = folder({"test_beside.py": "import pathlib, time\n"
                                       f"while not pathlib.Path({str(marker)!r}).exists():\n    time.sleep(0.05)\n"})
    code = ("import sys; sys.path.insert(0, {here!r}); import run; from pathlib import Path; "
            "r = run.run(run.plan(Path({d!r}), slow={{}}, fast_limit=20), out=lambda line: None, busy=lambda: 1.0); "
            "print(r[0][2])")
    procs = []
    for n, d in enumerate((leaves, beside)):
        own = shared / f"f{n}"  # each file's own TMPDIR in the run's folder, as the runner gives it
        own.mkdir()
        procs.append(subprocess.Popen([sys.executable, "-c", code.format(here=str(runner.HERE), d=str(d))],
                                      stdout=subprocess.PIPE, text=True,
                                      env={**os.environ, "TEST_SCRATCH_RUN": str(shared), **{k: str(own) for k in testscratch.ENV}}))
    said = [p.communicate(timeout=60)[0].strip() for p in procs]
    assert said == ["failed", "ok"], said
    assert not alive(int(marker.read_text())), "stopped"


@check
def files_side_by_side_never_pick_the_same_port():
    """scratch.free_port() inside a run: a port from the file's own block, below the range the system gives outgoing
    connections (on macOS and Linux), so one picked now is still free when its server binds it, whatever runs beside it."""
    picked = Path(tempfile.mkdtemp())
    body = ("import scratch, pathlib\n"
            f"pathlib.Path({str(picked)!r}, pathlib.Path(__file__).stem).write_text(' '.join(str(scratch.free_port()) for _ in range(20)))\n")
    d = folder({"test_a.py": body, "test_b.py": body, "test_c.py": body})
    for f in ("scratch.py", "testscratch.py", "project.py", "harness_settings.py"):  # (what `import scratch` needs)
        (d / f).symlink_to(runner.HERE / f)
    (d / "harness").symlink_to(runner.HERE / "harness")
    with room():
        results = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET, workers=3)
    assert set(states(results).values()) == {"ok"}, results
    ports = {f.name: [int(p) for p in f.read_text().split()] for f in picked.iterdir()}
    every = [p for each in ports.values() for p in each]
    assert len(ports) == 3 and len(every) == 60 and len(set(every)) == 60, ports  # never one twice
    assert all(p < 32768 for p in every), ports  # (below the ports outgoing connections get: macOS 49152 up, Linux 32768)


@check
def two_runs_of_the_project_never_hand_out_the_same_ports():
    """A pick of files run beside a full run (two runs, each with a folder of its own): their files' port blocks come
    from one counter for every run of the project, so no block is handed out twice."""
    blocks = []
    d = folder({"test_ports.py": "import os\nprint(os.environ['WAUDIO_TEST_PORTS'])\n"})
    for _ in range(2):
        own = Path(tempfile.mkdtemp())  # each run's own folder, as two separate runs have
        with pinned("TEST_SCRATCH_RUN", str(own)):
            (_, _, state, tail), = runner.run(runner.plan(d, slow={}, fast_limit=20), out=lambda line: None, busy=QUIET)
        assert state == "ok", tail
        blocks.append(tail.strip())
    assert len(blocks) == 2 and blocks[0] != blocks[1], blocks

if __name__ == "__main__":
    assert CHECKS
    for fn in CHECKS:
        fn()
    print(f"runner side-by-side checks: ok ({len(CHECKS)})")
