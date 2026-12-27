"""What the runner's check files share (test_runner.py, test_runner_scratch.py, test_runner_full.py,
test_runner_side_by_side.py, test_runner_dial.py): a throwaway
folder of made-up test files, the state each got, whether a process still runs, and a quiet machine. A helper module,
not a check file: the check files import it after scratch."""
import contextlib, os, subprocess, sys, tempfile, time, types
from pathlib import Path

QUIET = lambda: 1.0  # a quiet machine: each check's limits are its own, whatever else runs now


def private_outside():
    """A folder outside every run's to leave a planted leak in, looked at by the run it is named to (TEST_SCRATCH_ORIG_TMPDIR)
    and by no other: planted in the system temp folder itself, it failed a check of another file looking there just then."""
    return Path(tempfile.mkdtemp(prefix="private-", dir=os.environ["TEST_SCRATCH_ORIG_TMPDIR"]))


def folder(files):
    """A throwaway tests folder holding these test_*.py files (name -> source)."""
    d = Path(tempfile.mkdtemp())
    for name, source in files.items():
        (d / name).write_text(source)
    return d


def states(results):
    return {name: state for name, _, state, _ in results}


def alive(pid):
    time.sleep(0.2)
    state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True).stdout.strip()
    return state not in ("", "Z")


def _runner():
    """run.py, as the check file imported it (the runner's module: its env names and dials)."""
    return sys.modules["run"]


@contextlib.contextmanager
def pinned(name, value):
    """An environment variable set for the checks inside, as it was after."""
    before = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        os.environ.pop(name, None)
        if before is not None:
            os.environ[name] = before


@contextlib.contextmanager
def room():
    """A machine with room (its CPUs idle, memory to spare, cool), pinned: the checks that need files side by side
    never depend on how busy, full or warm the machine is now."""
    with pinned(_runner().CPU_ENV, "0"), pinned(_runner().BUDGET_ENV, str(1 << 50)), pinned(_runner().THERMAL_ENV, "0"):
        yield


def pair(marks, wait=15):
    """Two files that pass only side by side: each says it has started, then waits for the other, `wait` seconds at
    most: long, since a busy machine can take many seconds to start the second, and it ends as soon as they meet (where
    one at a time is what a check expects, a shorter wait: it is waited out in full)."""
    source = ("import pathlib, sys, time\n"
              f"marks = pathlib.Path({str(marks)!r})\n"
              "(marks / (pathlib.Path(__file__).stem + '.on')).write_text('')\n"
              f"end = time.monotonic() + {wait}\n"
              "while len(list(marks.glob('*.on'))) < 2:\n"
              "    if time.monotonic() > end:\n"
              "        sys.exit('ran alone')\n"
              "    time.sleep(0.05)\n")
    return {"test_one.py": source, "test_two.py": source}


@contextlib.contextmanager
def without_kit(kit=False):
    """The runner as the public copy runs it (kit=False): without the kit's memory dial, its budget from psutil's
    figures, here a machine whose memory is all in use (psutil.virtual_memory stood in for); as it is otherwise."""
    if kit:
        yield
        return
    full = lambda: types.SimpleNamespace(total=8 << 30, available=0)  # every byte in use by something
    dial, _runner().memory_budget = _runner().memory_budget, None
    reading, _runner().psutil.virtual_memory = _runner().psutil.virtual_memory, full
    try:
        yield
    finally:
        _runner().memory_budget, _runner().psutil.virtual_memory = dial, reading
