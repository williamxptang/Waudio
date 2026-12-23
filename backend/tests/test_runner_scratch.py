#!/usr/bin/env python3
# alone: it reads the whole machine's disk writes while each file runs
"""The check runner (run.py) and the owner's shared test scratch (testscratch.py, scratch.py), on made-up test files: a
file's temp files land in the run's own folder and nothing goes to the owner's Trash (a check's `trash` lands in the
run's); a run stopped by SIGTERM stops its file; a Waudio temp name left outside fails the run; a file run on its own
keeps its temp files in a run's folder (every check file's first import); a fake model file has its size without its
bytes written; each file's bytes written (its own processes', and the machine's while it ran) are said, a writer's and a quiet
file's apart. (Whole runs of the runner: test_runner_full.py.)

  python3 backend/tests/test_runner_scratch.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import contextlib, os, re, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner
from project import installed_python
#: what these checks start a run, or a file with a run folder of its own, from: the installed interpreter. A
#: run's named copy of it (testscratch.run_named) is that run's alone: a run with another folder judges it as
#: no copy of its own, the wrong Python (interpreter_guard.stands_for)
PYTHON = installed_python()
import testscratch
from runner_kit import QUIET, alive, folder, private_outside, states

CHECKS = []
OUTSIDE = testscratch.ROOT / f"{runner.PROJECT}-trash-refusal" / "outside"  # in neither test folder, nor a system temp
# folder: one fixed file in the scratch root beside the project's own (never swept), written over each run


def check(f):
    CHECKS.append(f)
    return f


@check
def a_files_temp_files_land_in_the_runs_own_folder_and_nothing_goes_to_the_trash():
    """Every file's temp files are the run's own (testscratch: a short folder under /tmp/ts/waudio, a folder of its own in it): what a passing file
    and a stopped one leave stays there for the next run's sweep (or macOS's), never sent to the Trash."""
    d = folder({"test_leaves.py": "import tempfile\nprint(tempfile.mkdtemp(prefix='left-'), flush=True)\n",
                "test_hangs.py": "import tempfile, time\nprint(tempfile.mkdtemp(prefix='left-'), flush=True)\ntime.sleep(60)\n"})
    said = []
    results = runner.run(runner.plan(d, slow={}, fast_limit=2), out=said.append, busy=QUIET)
    assert states(results) == {"test_hangs.py": "over the limit", "test_leaves.py": "ok"}, states(results)
    made = [Path(tail.splitlines()[0]) for _, _, _, tail in results]
    run_folder = Path(os.environ["TEST_SCRATCH_RUN"])
    base = Path(os.environ["TMPDIR"])  # (this run's own folder: the run's, or this file's in it when a runner started it)
    assert made and all(m.parent.parent == base and re.fullmatch(r"f\d+", m.parent.name) and m.is_dir() and
                        (base == run_folder or base.parent == run_folder) for m in made), (made, base, run_folder)
    assert str(run_folder).startswith(str(testscratch.ROOT / runner.PROJECT)), run_folder
    assert not any("Trash" in line for line in said), said


@check
def a_run_stopped_by_sigterm_stops_the_file_it_was_running():
    """timeout (or a shutdown) ends a run with SIGTERM mid-file: it ends as an exit, and the file it was running (and
    what that started) is stopped; what it made stays in the run's folder."""
    d = folder({"test_waits.py": "import os, pathlib, subprocess, sys, tempfile, time\n"
                                 "h = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True,\n"
                                 "    env={'PATH': os.environ['PATH'], 'TMPDIR': os.environ['TMPDIR']})  # a plugin's: no mark\n"
                                 "f = pathlib.Path(tempfile.mkdtemp(prefix='left-'))\n(f / 'helper').write_text(str(h.pid))\n"
                                 "(f / 'pid').write_text(str(os.getpid()))\ntime.sleep(15)\n"})
    shared = Path(tempfile.mkdtemp())  # the run's folder it is given (as a run inside another is)
    code = (f"import signal, sys; sys.path.insert(0, {str(Path(runner.__file__).parent)!r}); import run; from pathlib import Path; "
            f"signal.signal(signal.SIGTERM, run._stopped); run.run(run.plan(Path({str(d)!r}), slow={{}}, fast_limit=30), "
            f"busy=lambda: 1.0)")
    p = subprocess.Popen([PYTHON, "-c", code], stdout=subprocess.PIPE, text=True,  # as a run inside another
                         env={**os.environ, "TEST_SCRATCH_RUN": str(shared), **{k: str(shared) for k in testscratch.ENV}})
    left, end = [], time.monotonic() + 10
    while not left and time.monotonic() < end:
        left = list(shared.glob("*/left-*/pid"))  # (in the file's own folder in it)
        time.sleep(0.1)
    assert left, "the file made its folder in the run's own"
    pid, helper = int(left[0].read_text()), int((left[0].parent / "helper").read_text())
    p.terminate()
    p.communicate(timeout=10)
    assert p.returncode == 128 + 15 and left[0].exists(), (p.returncode, left)
    assert not alive(pid), "the file it was running is stopped too"
    assert not alive(helper), "and what it started with the run's temp folder, unmarked (a plugin's)"


@check
def a_run_that_leaves_one_of_waudios_temp_names_outside_its_folder_fails():
    """A name only Waudio makes (LEAK_PREFIXES) left in the system temp folder, outside the run's own, fails the run,
    naming it; a name other programs make too (Python's default tmp…) or someone else's doesn't; nothing left: passes."""
    testscratch.start_run(runner.PROJECT)
    system, outside = os.environ["TEST_SCRATCH_ORIG_TMPDIR"], private_outside()
    os.environ["TEST_SCRATCH_ORIG_TMPDIR"] = str(outside)
    cases = [("wp-", True), ("tmp", False), ("hub-", False), ("someone-else-", False), (None, False)]  # (a name left outside, fails?)
    assert cases
    try:
        for prefix, fails in cases:
            before = testscratch.snapshot()
            made = Path(tempfile.mkdtemp(prefix=prefix, dir=outside)) if prefix else None
            said = []
            assert runner.leak_check(before, out=said.append) == fails, (prefix, said)
            assert not fails or any(made.name in line for line in said), (prefix, said)  # named
    finally:
        os.environ["TEST_SCRATCH_ORIG_TMPDIR"] = system
        outside.rename(Path(os.environ["TEST_SCRATCH_RUN"]) / outside.name)  # into the run's folder: nothing deleted


@check
def a_change_in_the_owners_own_logs_is_said_with_the_file_it_happened_during():
    """The owner's real app folders (~/Library/Logs/<app>, Application Support; here a stand-in): a change
    while a file runs is said, naming the file and the log, and fails nothing (the owner's app and Chrome write there
    all the time); a file that changes nothing there gets no such line."""
    logs = Path(tempfile.mkdtemp())
    (logs / "chrome-helper.log").write_text("the owner's own line\n")
    d = folder({"test_writes_log.py": f"open({str(logs / 'chrome-helper.log')!r}, 'a').write('a line\\n')\n",
                "test_quiet.py": "print('nothing')\n"})
    old, runner.OWN = runner.OWN, {"logs": logs}
    said = []
    try:
        results = runner.run(runner.plan(d, slow={}), out=said.append, busy=QUIET)
    finally:
        runner.OWN = old
    assert states(results) == {"test_quiet.py": "ok", "test_writes_log.py": "ok"}, states(results)
    lines = [l for l in said if "the owner's own files changed" in l]
    assert len(lines) == 1 and "test_writes_log.py" in lines[0] and "chrome-helper.log" in lines[0], said


@check
def loading_the_runner_starts_no_run():
    """Importing run.py starts no test run (a full run takes the machine's slot first, then makes its folder): no run
    folder named, the temp folder as it was."""
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_SCRATCH_RUN", "TEST_SCRATCH_ORIG_TMPDIR", *testscratch.ENV)}
    env["TMPDIR"] = own = tempfile.mkdtemp()
    code = (f"import os, sys; sys.path.insert(0, {str(Path(runner.__file__).parent)!r}); import run; "
            "print(os.environ.get('TEST_SCRATCH_RUN', ''), os.environ['TMPDIR'], sep='|')")
    out = subprocess.run([PYTHON, "-c", code], capture_output=True, text=True, env=env, timeout=30)
    assert out.returncode == 0 and out.stdout.strip() == f"|{own}", (out.stdout, out.stderr[-300:])


@check
def a_name_others_make_too_that_appears_while_a_file_runs_is_said_with_that_file():
    """A name other programs make too (here hub-…) that appears in the system temp folder while a file runs is said,
    naming the file, and fails nothing: it may be another program's."""
    outside = os.environ["TEST_SCRATCH_ORIG_TMPDIR"]
    d = folder({"test_hubby.py": f"import tempfile\nprint(tempfile.mkdtemp(prefix='hub-', dir={outside!r}))\n"})
    said = []
    (_, _, state, tail), = runner.run(runner.plan(d, slow={}), out=said.append, busy=QUIET)
    made = Path(tail.splitlines()[0])
    try:
        assert state == "ok" and any("while test_hubby.py ran" in l and made.name in l for l in said), (state, said)
    finally:
        made.rename(Path(os.environ["TEST_SCRATCH_RUN"]) / made.name)  # into the run's folder: nothing deleted


@check
def the_checks_own_default_named_temp_folders_never_escape():
    """About 200 checks make Python's default-named temp folders (tmp…) and rely on the run's folder holding them: one
    run on its own, and one under the runner, leave no new tmp… in the temp folder they started with. Measured with a
    temp folder of this check's own (empty), so nothing else on the machine can make it pass or fail."""
    here = Path(runner.__file__).parent
    d = folder({"test_tmps.py": f"import sys; sys.path.insert(0, {str(here)!r})\nimport scratch\nimport tempfile\n"
                                "print(tempfile.mkdtemp(), tempfile.mkstemp()[1])\n"})
    cases = [[PYTHON, str(d / "test_tmps.py")], [PYTHON, runner.__file__, "test_tmps"]]  # alone, run
    assert cases
    for cmd in cases:
        own = Path(tempfile.mkdtemp(prefix="own-temp-"))  # its own, empty
        env = {k: v for k, v in os.environ.items() if k not in ("TEST_SCRATCH_RUN", "TEST_SCRATCH_ORIG_TMPDIR", *testscratch.ENV)}
        env.update(TMPDIR=str(own), WAUDIO_TESTS_FOLDER=str(d), WAUDIO_OWN_LOGS=tempfile.mkdtemp(dir=own.parent),
                   WAUDIO_OWN_SUPPORT=tempfile.mkdtemp(dir=own.parent))
        out = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        assert out.returncode == 0, (cmd, out.stdout[-500:], out.stderr[-500:])
        assert not [n for n in os.listdir(own) if n.startswith("tmp")], (cmd, os.listdir(own))


@check
def a_files_bytes_are_said_less_the_machines_own_rate():
    """A file's bytes written are the machine's while it ran less the machine's own rate (measured before the run) for
    as long as it ran, never below zero: with no rate its own 30 MB are said; with a rate above anything, nothing."""
    d = folder({"test_writes.py": "import os, tempfile\nwith open(tempfile.mkstemp()[1], 'wb') as f:\n"
                                  "    f.write(os.urandom(30_000_000)); f.flush(); os.fsync(f.fileno())\n"})
    if testscratch.disk_written() is None:
        print("skipped (no write counter on this system): a file's bytes less the machine's own rate")
        return
    cases = [(0.0, lambda n: n >= 25_000_000), (1e15, lambda n: n == 0)]  # (the machine's own rate, what is said)
    assert cases
    for rate, said in cases:
        written = {}
        runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET, written=written, background=rate)
        assert said(written["test_writes.py"]), (rate, written)


@check
def a_files_own_bytes_count_its_process_and_what_it_starts():
    """The bytes a file's own processes wrote (never the whole machine's): its own process's, read when it has ended,
    and those of a program it started, read while that runs; said on the file's line."""
    if testscratch.written_self() is None:
        print("skipped (no per-process write counter on this system): a file's own bytes")
        return
    cases = [  # (the file, at least this much counted)
        ("import os, subprocess, sys, tempfile\ndef blob(n):\n    with open(tempfile.mkstemp()[1], 'wb') as f:\n        f.write(os.urandom(n)); f.flush(); os.fsync(f.fileno())\nblob(3_000_000)\n", 2_500_000),  # its own process
        ("import os, subprocess, sys, tempfile\ndef blob(n):\n    with open(tempfile.mkstemp()[1], 'wb') as f:\n        f.write(os.urandom(n)); f.flush(); os.fsync(f.fileno())\nsubprocess.run([sys.executable, '-c', 'import os, tempfile, time\\n"
         "f = open(tempfile.mkstemp()[1], \"wb\"); f.write(os.urandom(3_000_000)); f.flush(); os.fsync(f.fileno()); time.sleep(1.5)'])\n",
         2_500_000),  # a program it started (that writes, then lives a moment longer)
    ]
    assert cases
    for code, least in cases:
        d = folder({"test_own.py": code})
        own, said = {}, []
        (_, _, state, tail), = runner.run(runner.plan(d, slow={}), out=said.append, busy=QUIET, own_written=own)
        assert state == "ok" and own.get("test_own.py", 0) >= least, (state, own, tail[-300:])
        assert any("MB by its own processes" in line for line in said), said


@check
def a_check_run_on_its_own_keeps_its_temp_files_in_a_runs_folder():
    """A check file run directly (`python test_x.py`, no runner), as sessions do many times a day: its first import
    (scratch.py) gives it a test run's folder, so nothing lands in the system temp folder."""
    here = Path(runner.__file__).parent
    d = folder({"test_alone.py": f"import sys; sys.path.insert(0, {str(here)!r})\nimport scratch\nimport tempfile\n"
                                 "print(tempfile.mkdtemp(), flush=True)\n"})
    outside = os.environ.get("TEST_SCRATCH_ORIG_TMPDIR") or tempfile.gettempdir()
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_SCRATCH_RUN", *testscratch.ENV)}
    env["TMPDIR"] = outside  # as a terminal has it
    out = subprocess.run([PYTHON, str(d / "test_alone.py")], capture_output=True, text=True, env=env, timeout=30)
    made = Path(out.stdout.strip())
    assert out.returncode == 0 and made.is_dir() and str(made).startswith(str(testscratch.ROOT / runner.PROJECT)), (out.stdout, out.stderr)
    assert not str(made).startswith(outside.rstrip("/") + "/"), made  # not in the system temp folder


@check
def every_check_files_first_import_is_the_scratch_guard():
    """So no check, run on its own or by the runner, makes a temp file before its run's folder is set."""
    import ast
    files = sorted(Path(runner.__file__).parent.glob("test_*.py"))
    assert files
    late = []
    for f in files:
        imports = [n for n in ast.parse(f.read_text()).body if isinstance(n, (ast.Import, ast.ImportFrom))]
        first = imports[0] if imports else None
        if not (isinstance(first, ast.Import) and [a.name for a in first.names] == ["scratch"]):
            late.append(f.name)
    assert not late, f"first import isn't `import scratch`: {late}"


@check
def a_fake_model_file_has_its_size_without_its_bytes_written():
    """scratch.sized: a fake model's weights are its size and its head to every reader, but the zeros after the head
    never reach the disk (a sparse file)."""
    import scratch
    f = Path(tempfile.mkdtemp()) / "model.safetensors"
    scratch.sized(f, b"head", 11_000_000)
    st = f.stat()
    assert st.st_size == 11_000_000 and f.read_bytes()[:6] == b"head\0\0", st.st_size
    assert st.st_blocks * 512 < 1_000_000, st.st_blocks * 512  # (on disk: a block or two, not 11 MB)


@check
def what_a_check_sends_to_the_trash_lands_in_the_runs_own_never_the_owners():
    """Whatever a check runs that sends a file to the Trash (the app, its installers, chrome.mjs: the `trash` command)
    sends it to the run's own Trash folder (scratch.py's stand-in, first on PATH), never the owner's."""
    name = f"bin-me-{time.time_ns()}"
    d = folder({"test_bins.py": f"import sys; sys.path.insert(0, {str(Path(runner.__file__).parent)!r})\nimport scratch\n"
                                f"import pathlib, subprocess, tempfile\nf = pathlib.Path(tempfile.mkdtemp()) / {name!r}\n"
                                "f.write_text('x')\nsubprocess.run(['trash', str(f)], check=True)\n"})
    (_, _, state, tail), = runner.run(runner.plan(d, slow={}), out=lambda line: None, busy=QUIET)
    kept = list((Path(os.environ["TEST_SCRATCH_RUN"]) / "Trash").glob(name + "*"))
    assert state == "ok" and kept, (state, tail)
    assert not list((Path.home() / ".Trash").glob(name + "*")), "in the owner's Trash"


@check
def the_stand_in_trash_keeps_every_test_file_and_refuses_anything_else():
    """The stand-in `trash` (and `gio trash`, tried first on Linux) keeps every file it is given in the run's Trash, two
    of one name included; a file outside the test folders (an owner's, had a check pointed code at it) is refused and
    stays where it is."""
    kept = Path(os.environ["TEST_SCRATCH_RUN"]) / "Trash"
    tag = f"st-{time.time_ns()}"
    OUTSIDE.parent.mkdir(exist_ok=True)  # one fixed file, written over each run: nothing outside builds up
    twins = [Path(tempfile.mkdtemp()) / f"{tag}-twin" for _ in range(2)]
    cases = [  # (the command, files it gets, kept in the run's Trash?)
        (["trash"], [Path(tempfile.mkdtemp()) / f"{tag}-one"], True),
        (["gio", "trash"], [Path(tempfile.mkdtemp()) / f"{tag}-gio"], True),
        (["trash"], twins, True),
        (["trash"], [OUTSIDE], False),  # in neither test folder (Linux too): refused, left where it is
    ]
    assert cases
    for cmd, files, keeps in cases:
        for f in files:
            f.write_text("x")
        r = subprocess.run([*cmd, *map(str, files)], capture_output=True, text=True, timeout=10)
        try:
            assert (r.returncode == 0) == keeps, (cmd, r.returncode, r.stderr)
            assert all(f.exists() != keeps for f in files), (cmd, "kept" if keeps else "refused, so left where it was")
            assert not keeps or len(list(kept.glob(f"{files[0].name}*"))) == len(files), (cmd, list(kept.glob(f"{tag}*")))
        finally:
            for f in files:
                if f.exists() and f != OUTSIDE:
                    f.rename(kept.parent / f.name)  # into the run's folder: nothing deleted


@check
def the_writers_are_ranked_the_most_first_at_most_twenty():
    lines = runner.ranking({f"test_{i}.py": i * 1_000_000 for i in range(25)})
    assert len(lines) == 20 and "test_24.py" in lines[0] and "test_5.py" in lines[-1], lines


def counts_here():
    """(own, machine): whether this system counts a process's own disk writes in the temp folder (a temp folder held in
    memory writes nothing to disk), and whether it has the machine's counter; each probed with 4 MB written now."""
    before_own, before_machine = testscratch.written_self(), testscratch.disk_written()
    with open(os.path.join(tempfile.mkdtemp(), "probe"), "wb") as f:
        f.write(os.urandom(4_000_000)); f.flush(); os.fsync(f.fileno())
    after_own, after_machine = testscratch.written_self(), testscratch.disk_written()
    own = None not in (before_own, after_own) and after_own - before_own >= 3_000_000
    return own, None not in (before_machine, after_machine) and after_machine - before_machine >= 3_000_000


@check
def what_each_file_writes_is_said_on_its_line():
    """The bytes each file's own processes wrote, and the bytes the machine wrote while it ran (macOS: the whole
    machine's counter), each said exactly as counted on that file's own result line, for a writer file and a quiet one
    run after it. Which file wrote what is judged by its own processes' counts: the writer's own 20 MB, the quiet file's
    under a quarter of that. The machine's counter takes every program's writes and never loses any, so while the
    writer file waits (it fails if the wait ends first), this check writes 30 MB of its own: the writer's machine figure
    is then at least 40 MB, its own under 40. No machine figure has an upper bound of its own (another program may
    write any amount meanwhile), but the files' machine figures together never exceed what the machine wrote over the
    whole run: a count carried from one file to the next goes over it, and fails, unless other programs wrote as much
    meanwhile. A system without one of the counters (or a temp folder held in memory) has
    that half skipped, said so."""
    own_counter, machine_counter = counts_here()
    signals = Path(tempfile.mkdtemp())
    d = folder({"test_writes.py": "import os, sys, tempfile, time\nfrom pathlib import Path\n"
                                  "with open(os.path.join(tempfile.mkdtemp(), 'blob'), 'wb') as f:\n"
                                  "    f.write(os.urandom(20_000_000)); f.flush(); os.fsync(f.fileno())\n"
                                  f"signals = Path({str(signals)!r})\n(signals / 'wrote').touch()\n"
                                  "end = time.monotonic() + 100\n"
                                  "while not (signals / 'outside').exists() and time.monotonic() < end:\n    time.sleep(0.05)\n"
                                  "sys.exit(0 if (signals / 'outside').exists() else 3)\n",
                "test_zquiet.py": "print('nothing written')\n"})  # after the writer (files run in name order)

    done = threading.Event()  # the run is over: no more waiting for the writer file

    def outside():  # 30 MB written by this process, not the file's, while the writer file waits
        end = time.monotonic() + 100
        while not (signals / "wrote").exists() and time.monotonic() < end and not done.is_set():
            time.sleep(0.05)
        if (signals / "wrote").exists():
            with open(signals / "noise", "wb") as f:
                f.write(os.urandom(30_000_000)); f.flush(); os.fsync(f.fileno())
            (signals / "outside").touch()
    t = threading.Thread(target=outside, daemon=True)
    t.start()
    said, written, own = [], {}, {}
    # its own time limit, well past the 50 MB a busy disk may take to write (the waits above stop inside it)
    whole_before = testscratch.disk_written()
    results = runner.run(runner.plan(d, slow={}, fast_limit=120), out=said.append, busy=QUIET, written=written,
                         own_written=own)
    whole_after = testscratch.disk_written()
    done.set()
    t.join(60)  # at most a 30 MB write already under way
    def line_of(name):  # a file's result line, not a note naming it: its figures in [...], or none at all
        return next((l for l in said if re.search(rf"^\s*\S+\s+[\d.]+s\s+{re.escape(name)}(\s+\[|\s*$)", l)), "")

    def figures_of(line):
        found = re.search(r"\[(.*)\]\s*$", line)
        return found.group(1).split(", ") if found else []
    result, quiet = line_of("test_writes.py"), line_of("test_zquiet.py")
    assert re.match(r"\s*ok\s", result) and re.match(r"\s*ok\s", quiet), (result, quiet, said)  # (the writer's ok:
    # the outside writes came while it waited)
    assert ("test_writes.py", "ok") in [(r[0], r[2]) for r in results], results
    figures, quiet_figures = figures_of(result), figures_of(quiet)
    if own_counter:
        assert "test_writes.py" in own and "test_zquiet.py" in own, own
        assert 15_000_000 <= own["test_writes.py"] < 40_000_000, own  # its 20 MB, never the 30 MB outside it
        assert own["test_zquiet.py"] < own["test_writes.py"] / 4, own
        for name, said_here in (("test_writes.py", figures), ("test_zquiet.py", quiet_figures)):
            assert f"{own[name] / 1e6:,.0f} MB by its own processes" in said_here, (name, own, said_here)
    else:
        print("skipped (no per-process write counter for this temp folder): a file's own bytes")
    if machine_counter:
        assert "test_writes.py" in written and "test_zquiet.py" in written, written
        assert written["test_writes.py"] >= 40_000_000, written  # its own 20 MB and most of the 30 outside it
        # (no upper bound on the quiet file's machine figure: another program may write any amount meanwhile). Each
        # file's window lies inside the whole run and none overlaps another, so together they never come to more than
        # the machine wrote over the whole run, whatever else writes (never a false failure). A count carried from one
        # file to the next goes over it unless other programs wrote at least as much meanwhile: caught on a quiet machine.
        assert None not in (whole_before, whole_after), (whole_before, whole_after)
        assert sum(written.values()) <= whole_after - whole_before, (written, whole_after - whole_before)
        for name, said_here in (("test_writes.py", figures), ("test_zquiet.py", quiet_figures)):
            assert f"{written[name] / 1e6:,.0f} MB written" in said_here, (name, written, said_here)
    else:
        print("skipped (no machine-wide write counter here): the machine's bytes")


@check
def a_file_that_touches_the_owners_chrome_extension_fails():
    """The owner's assembled Chrome extension (Application Support/<name>/extension) and its replaced copies (.old):
    a file that writes, adds or takes away a file there fails, said with the folder; one that writes elsewhere in
    Application Support passes (said only); and a file gets its own extension folder (WAUDIO_EXTENSION_DIR), in its
    own temp folder. A stand-in owner's folder (runner.OWN), never the real one."""
    support = Path(tempfile.mkdtemp(prefix="own-support-"))
    ext = support / "extension"
    mine = "import os, pathlib, sys\nsys.path.insert(0, %r)\nimport scratch\n" % str(Path(runner.__file__).parent)
    cases = [  # (the file's source after its imports, its state)
        (f"pathlib.Path({str(ext / 'manifest.json')!r}).write_text('{{}}')", "failed"),  # rewritten
        (f"pathlib.Path({str(ext / 'new.js')!r}).write_text('x')", "failed"),  # added
        (f"pathlib.Path({str(ext / 'stale.js')!r}).unlink()", "failed"),  # taken away
        (f"pathlib.Path({str(support / '.old' / '.extension-old-1')!r}).mkdir(parents=True)\n"
         f"pathlib.Path({str(support / '.old' / '.extension-old-1' / 'a.js')!r}).write_text('x')", "failed"),
        (f"pathlib.Path({str(support / 'history.jsonl')!r}).write_text('x')", "ok"),  # elsewhere: said, not failed
        ("e = pathlib.Path(os.environ['WAUDIO_EXTENSION_DIR'])\n"  # its own folder, in its own temp folder
         "assert e.parent.resolve() == pathlib.Path(os.environ['TMPDIR']).resolve(), (e, os.environ['TMPDIR'])\n"
         "e.mkdir(parents=True); (e / 'manifest.json').write_text('{}')", "ok"),
    ]
    assert cases
    kept = dict(runner.OWN)
    runner.OWN["Application Support"] = support
    try:
        for code, want in cases:
            ext.mkdir(exist_ok=True)
            (ext / "manifest.json").write_text('{"v": 1}')
            (ext / "stale.js").write_text("old")
            d = folder({"test_ext.py": mine + code + "\n"})
            said = []
            results = runner.run(runner.plan(d, slow={}), out=said.append, busy=QUIET)
            got = states(results)["test_ext.py"]
            assert got == want, (code, got, "\n".join(map(str, said))[-1500:])
            if want == "failed":
                assert "wrote the owner's own Chrome extension folder" in "\n".join(map(str, said)), said
    finally:
        runner.OWN.clear()
        runner.OWN.update(kept)


assert CHECKS
for fn in CHECKS:
    fn()
print(f"runner scratch checks: ok ({len(CHECKS)})")
