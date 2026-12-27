"""testscratch: where a test run keeps its temp files, and how much it writes. stdlib only; macOS and Linux, and
Windows with what needs Unix off (no lock, so no sweep and no slot; no restart under the run's name; the root is ts
under the system temp folder, and its length is not checked there).

    run = testscratch.start_run("waudio")      # /tmp/ts/waudio/<6 hex>/ (Windows: ts under the temp folder) ; TMPDIR & co. point at it; older dead runs removed when SWEEP is on
    with testscratch.gate("waudio"): ...       # one full suite at a time on this machine
    with testscratch.small_slot("waudio"): ... # at most small_runs() narrow runs beside it (start_run takes one for life)
    key = testscratch.green_key(args)          # this exact state: green_before(project, key), mark_green(project, key)
    testscratch.run_named("waudio", run)       # this program again, from a copy of its Python named "waudio-tests"
    testscratch.written_self()                 # bytes this process has written to disk so far
    testscratch.disk_written()                 # bytes the whole machine has written (macOS; None elsewhere)
    before = testscratch.snapshot(); ...; testscratch.leaks(before, ("wp-", "tmp."))

The root is short on purpose: a Unix socket path stops working at 104 bytes, and macOS's own temp folder is 49.
macOS removes what is left in /tmp after three days and at boot, so nothing here can pile up for long, SWEEP on or off.
Vendored copy: keep ROOT and GATE the same in every project (the gate only works when they share the file); on Windows
ROOT is the temp folder's ts, the same for every project of one user.
"""
import ast
import contextlib
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no locks, so no sweep, no slot and no run lock (see start_run, gate)
    fcntl = None

WINDOWS = sys.platform == "win32"
# on Windows the temp folder as it was before any run pointed TEMP at itself, so a process started inside a run has the same root
ROOT = Path(os.environ.get("TEST_SCRATCH_ORIG_TMPDIR") or tempfile.gettempdir()) / "ts" if WINDOWS else Path("/tmp/ts")
GATE = Path.home() / ".cache" / "test-gate" / "slot-1.lock"
ENV = ("TMPDIR", "TMP", "TEMP", "MAC_CHROMIUM_TMPDIR")  # Chrome on macOS reads only the last one
MAX_RUN_PATH = 40  # for Unix socket paths (104 bytes on macOS); not checked on Windows, whose own AF_UNIX limit (about 108) is not tested
NAME_ENV = "TEST_SCRATCH_NAME"  # the name every Python of a run shows in ps, top and Activity Monitor; "" turns naming off
TRIED_ENV = "TEST_SCRATCH_NAME_TRIED"  # interpreters the run started again from, or could not: no process of it tries again
LOCKS_ENV = "TEST_SCRATCH_LOCKS"  # the run lock's file numbers, for the one step of a restart
SWEEP = True  # on: finished runs are removed for good. Off: macOS clears /tmp after 3 days and at boot
_held = []  # lock fds kept open for the life of the process
_slots = []  # the slots this process holds now (gate): a restart would give them up
SMALL_RUNS = 6  # narrow runs at once on the largest machine (a full suite has the gate instead); small_runs says how many here
SMALL_ALWAYS = 2  # these places are open on every machine; the ones past them only while memory has room
CORES_A_RUN, GIB_A_RUN = 3, 8  # what a machine has for each place it offers
SMALL_MEMORY = 0.75  # the runs in the places past the first two may bring memory up to this share, each counted at GIB_A_RUN
_small = []  # the small slot's lock fd, when this process holds one
_host = []  # this machine's port for memory figures (macOS): asked for once, each asking keeps one
_first = None  # the environment, site-packages and other import places of green_key's first call
_WALK_CAP = 20_000  # files and folders looked at in the places outside the repository, before a run goes unkeyed
_heads = {}  # key -> the short HEAD it was made on
#: what differs between two runs of the same thing; everything else is in the key: a variable missed here only allows a
#: re-run, while one wrongly left out would hide one
_NOISE = re.compile(r"_|SHLVL|PWD|OLDPWD|TERM.*|COLUMNS|LINES|CLAUDE.*|CODEX.*|AI_AGENT|SECURITYSESSIONID|TERM_SESSION_ID|ITERM_SESSION_ID|SSH.*|XPC.*|__CF.*|"
                    r"TMPDIR|TMP|TEMP|MAC_CHROMIUM_TMPDIR|TEST_SCRATCH.*|TEST_GATE.*|TEST_SLOT.*|TEST_AGAIN|"
                    r"PYTEST_CURRENT_TEST|PYTEST_VERSION")


class Busy(SystemExit):
    """A slot stayed taken for the whole wait: nothing ran. Ends the program with 75 (try again later), as the machine
    guard does, never with a test failure's 1."""

    def __init__(self, line):
        super().__init__(75)
        self.line = f"{line}. Nothing ran; run it again when that one is done"

    def __str__(self):
        return self.line


def _busy(line):
    # under pytest it is also pytest's own exit: raised in a conftest's pytest_configure, it ends the run with 75, no crash
    outcomes = sys.modules.get("_pytest.outcomes")
    busy = Busy(line) if outcomes is None else type("Busy", (Busy, outcomes.Exit), {"msg": line, "returncode": 75})(line)
    print(busy.line, file=sys.stderr, flush=True)
    raise busy


def _own_plain_dir(path):
    """A real folder of ours (not a link, not someone else's), made if missing."""
    path.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not os.path.isdir(path) or os.path.islink(path) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise SystemExit(f"testscratch: {path} is a link or not ours; refusing to use it")
    return st


def start_run(project, slot=True):
    """This run's scratch folder. A run started inside another (a worker, a test that runs the runner) shares its folder.
    With `slot`, the process that makes a run also holds a small-run slot for its life (the plug-in and run_named say no:
    the plug-in takes it after the project's own setup, and a restart would give it up)."""
    inherited = os.environ.get("TEST_SCRATCH_RUN")
    if inherited and os.path.isdir(inherited):
        tempfile.tempdir = None
        if _maker(inherited) == str(os.getpid()):  # started again: the run's lock came along, inheritable for that one step
            for fd in map(int, filter(None, os.environ.pop(LOCKS_ENV, "").split(","))):
                with contextlib.suppress(OSError):
                    os.set_inheritable(fd, False)  # a program left behind must not keep the finished run alive
                    _held.append(fd)
        if slot and _maker(inherited) == str(os.getpid()):  # restarted under its name: still its own run
            _take_small(project)
        return Path(inherited)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,11}", project):
        raise SystemExit(f"testscratch: project name {project!r} must be short lowercase letters, digits, dashes")
    _own_plain_dir(ROOT)
    root = ROOT / project
    _own_plain_dir(root)
    if fcntl is None:  # no lock tells a finished run from a live one, so nothing is swept; the folder is the only mark
        run = root / secrets.token_hex(3)
        run.mkdir(mode=0o700)
    else:
        births = os.open(root / ".births", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(births, fcntl.LOCK_EX)  # a folder is made and locked, or judged dead, only under this lock
        try:
            if SWEEP:
                sweep(root)
            run = root / secrets.token_hex(3)
            run.mkdir(mode=0o700)
            fd = os.open(run / ".lock", os.O_RDWR | os.O_CREAT, 0o600)  # held until this process ends: "this run is alive"
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _held.append(fd)
        finally:
            os.close(births)
    if not WINDOWS and len(str(run)) > MAX_RUN_PATH:
        raise SystemExit(f"testscratch: {run} is longer than {MAX_RUN_PATH} bytes; sockets under it would fail")
    os.environ.setdefault("TEST_SCRATCH_ORIG_TMPDIR", tempfile.gettempdir())
    for name in ENV:
        os.environ[name] = str(run)
    os.environ["TEST_SCRATCH_RUN"] = str(run)
    os.environ["TEST_SCRATCH_OWNER"] = f"{os.getpid()} {run}"  # only this process marks this run failed
    tempfile.tempdir = None  # Python cached the old answer
    if slot:
        _take_small(project)
    return run


def _maker(run):
    """The pid that made this run's folder; None when that is not known: a folder a parent gave its child by hand."""
    pid, _, made = os.environ.get("TEST_SCRATCH_OWNER", "").partition(" ")
    return pid if made == str(run) else None


def mark_failed(run):
    """Keep this run's files for a look: the newest failed run survives the next sweep. A run this process only
    inherited is its maker's to judge: a failing pytest inside a passing run marks nothing."""
    if _maker(run) not in (None, str(os.getpid())):
        return
    (Path(run) / "FAILED").write_text(time.strftime("%Y-%m-%d %H:%M:%S\n"))


_FACTS = r"""
import ctypes, json, os, sys
binary = None
if sys.platform == "darwin":
    lib, size = ctypes.CDLL(None), ctypes.c_uint32(0)
    lib._NSGetExecutablePath(None, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value)
    if lib._NSGetExecutablePath(buf, ctypes.byref(size)) == 0:
        binary = os.path.realpath(buf.value.decode())
elif os.path.exists("/proc/self/exe"):
    binary = os.path.realpath("/proc/self/exe")
modules = {}
for folder in [os.path.realpath(p) for p in sys.path if p and os.path.isdir(p)]:
    entries = sorted(os.listdir(folder))
    versions = {e[:-10].rpartition("-")[0].lower().replace("-", "_"): e[:-10].rpartition("-")[2] for e in entries if e.endswith(".dist-info")}
    for entry in entries:
        name = entry.split(".")[0]
        if entry.endswith((".py", ".so", ".pyd")) or (os.path.isdir(os.path.join(folder, entry)) and "." not in entry):
            modules.setdefault(name, [folder, versions.get(name.lower())])
venv = sys.prefix != sys.base_prefix
config = open(os.path.join(sys.prefix, "pyvenv.cfg"), encoding="utf-8").read() if venv else None
print(json.dumps({"binary": binary, "prefix": sys.prefix, "base_prefix": sys.base_prefix, "version": "%d.%d" % sys.version_info[:2],
                  "modules": modules, "pyvenv.cfg": config}))
"""


def _facts(python):
    """What an interpreter runs from (a framework Python's Python.app program, not the bin/ launcher that starts it),
    its prefixes, its version, a venv's pyvenv.cfg (read by the interpreter itself, so the caller never opens a file of
    another project), and for each top-level module it can import: the folder it comes from and, when that folder holds a
    distribution of the module's own name, its version."""
    done = subprocess.run([python, "-P", "-c", _FACTS], capture_output=True, text=True, timeout=30)
    return json.loads(done.stdout) if done.returncode == 0 else None


def named_python(run, name, python=None):
    """A Python whose program file is called `name`, made inside the run folder, that imports what `python` imports
    (this process's own interpreter when none is given). macOS and Linux name a process after the file it was started
    from (a link shows the file it points to, so the copy is a hard link, or a copy of a small program), so every process
    started from it shows `name`, and so does every Python it starts from its sys.executable (pytest-xdist's workers).
    The folder copies the interpreter's layout around that file: its lib/ (a uv Python loads libpython from there), and
    for a venv its pyvenv.cfg, its packages and its bin/ scripts. Returns the path, or None when the copy cannot be made
    or any module `python` imports would come from another folder, unless both folders hold that module's distribution at
    the same version: then the run goes on under the plain name. (Homebrew's Python hides the pip and wheel it ships only
    when started from its Cellar, so a copy finds those first: the same versions as the ones it would have used.)"""
    python = python or sys.executable
    try:
        plain = _facts(python)
        if not plain or not plain["binary"]:
            return None
        binary, venv = Path(plain["binary"]), plain["pyvenv.cfg"] is not None
        seen = json.dumps(plain["modules"], sort_keys=True)  # a copy is checked against one view of the modules
        key = hashlib.sha256(f"{binary}\0{plain['prefix']}\0{name}\0{seen}".encode()).hexdigest()[:6]
        home = Path(run) / ".python" / key
        if (home / "bin" / name).exists():
            return str(home / "bin" / name)  # made and checked earlier in this run
        home.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        building = Path(tempfile.mkdtemp(prefix=f"{key}.", dir=home.parent))  # moved into place only once checked; a
        target = building / "bin" / name                                       # refused one stays for the run's sweep
        (building / "bin").mkdir(mode=0o700)
        try:
            os.link(binary, target)  # same file, no bytes written
        except OSError:
            if binary.stat().st_size > 8 << 20:
                return None
            shutil.copy2(binary, target)
        own_lib = f"python{plain['version']}"
        (building / "lib").mkdir(mode=0o700)
        base_lib = binary.parent.parent / "lib"
        for entry in sorted(base_lib.iterdir()) if base_lib.is_dir() else ():
            if not (venv and entry.name == own_lib):
                (building / "lib" / entry.name).symlink_to(entry)
        if venv:
            prefix = Path(plain["prefix"])
            (building / "pyvenv.cfg").write_text(plain["pyvenv.cfg"], encoding="utf-8")
            (building / "lib" / own_lib).symlink_to(prefix / "lib" / own_lib)
            for entry in sorted((prefix / "bin").iterdir()):
                if not entry.name.startswith("python") and entry.name != name:
                    (building / "bin" / entry.name).symlink_to(entry)  # what a test finds beside sys.executable
        named = _facts(str(target))
        if not (named and all(named["modules"].get(module) == [folder, version]
                              or (version and named["modules"].get(module, [0, 0])[1] == version)
                              for module, (folder, version) in plain["modules"].items())):
            return None
        try:
            os.rename(building, home)
        except OSError:
            if not (home / "bin" / name).exists():  # another process of the run put its copy there first
                raise
        return str(home / "bin" / name)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def run_named(project, run=None):
    """Start this program again, once, from named_python(run, "<project>-tests"), with the same command line (the same
    process: its pid, its environment, its run folder and the run's lock stay). Every process of the run then shows
    where it is from. Call it before the program has done anything it should not do twice. Returns when there is
    nothing to do: already named (a run started inside a named one keeps that name), naming off (NAME_ENV empty), or
    no named copy (the run goes on under the plain name, and no process of it started from the same interpreter tries
    again; a child on another interpreter tries once for its own), this process holds the machine's slot (gate),
    which a restart would give up, or the machine is Windows, where os.execv starts a new process."""
    if WINDOWS:  # os.execv there starts a new process: the pid and the run's lock would not stay
        return
    name = os.environ.setdefault(NAME_ENV, f"{project}-tests")
    if not name or Path(sys.executable).name == name or _slots:
        return
    tried = os.environ.get(TRIED_ENV, "").split(os.pathsep)
    if sys.executable in tried:
        return
    os.environ[TRIED_ENV] = os.pathsep.join([*filter(None, tried), sys.executable])  # once: never a loop of restarts
    named = named_python(run or os.environ.get("TEST_SCRATCH_RUN") or start_run(project, slot=False), name)
    if named:
        sys.stdout.flush()
        sys.stderr.flush()
        for fd in _held:
            os.set_inheritable(fd, True)  # the run's lock stays held across the restart
        os.environ[LOCKS_ENV] = ",".join(map(str, _held))
        held = bool(_small)
        _drop_small()  # its lock would close at the restart and leave TEST_SLOT_HELD behind; start_run takes one again
        with contextlib.suppress(OSError):
            os.execv(named, [named, *sys.orig_argv[1:]])
        os.environ.pop(LOCKS_ENV, None)
        for fd in _held:
            os.set_inheritable(fd, False)  # no restart: a program the run starts must not keep its lock
        if held:
            _take_small(project)


def sweep(root):
    """Remove the finished runs in one project's folder, for good; the newest failed one stays. Caller holds .births.
    A run is finished when nobody holds its .lock. Never leaves `root`, never goes through a link. Without locks
    (Windows) no run can be judged finished, so nothing is removed."""
    if fcntl is None:
        return
    root = Path(root)
    if root.parent != ROOT or os.path.islink(root):
        raise SystemExit(f"testscratch: {root} is not a project folder under {ROOT}")
    device = os.lstat(root).st_dev
    dead = []
    for entry in sorted(root.iterdir()):
        if entry.name == ".births":
            continue
        st = os.lstat(entry)
        if os.path.islink(entry) or not os.path.isdir(entry) or st.st_dev != device or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            continue  # not a run folder we made: left alone
        if entry.name.startswith(".dead-"):
            dead.append((0.0, entry, False))
            continue
        try:
            fd = os.open(entry / ".lock", os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            dead.append((st.st_mtime, entry, False))  # no lock file: a run that died while being made
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            continue  # alive
        finally:
            os.close(fd)
        dead.append((st.st_mtime, entry, (entry / "FAILED").exists()))
    failed = [d for d in dead if d[2]]
    keep = max(failed)[1] if failed else None
    for _, entry, _ in dead:
        if entry == keep:
            continue
        gone = entry if entry.name.startswith(".dead-") else root / f".dead-{entry.name}"
        if gone != entry:
            os.rename(entry, gone)  # out of the way in one step, so a half-removed run is never taken for a live one
        shutil.rmtree(gone, ignore_errors=True)  # removes links themselves, never what they point at
        if os.path.lexists(gone):  # a test left a folder it may not write to: ours all the same
            _open_up(gone)
            shutil.rmtree(gone, ignore_errors=True)
            if os.path.lexists(gone):
                print(f"testscratch: cannot remove the finished run {gone}; look at what holds it", file=sys.stderr, flush=True)


def _open_up(folder):
    """Give the owner their rights back on every folder of a finished run, following no link."""
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    for place, names, _ in os.walk(folder):
        for name in names:
            path = os.path.join(place, name)
            if not os.path.islink(path):
                with contextlib.suppress(OSError):
                    os.chmod(path, 0o700)


def _say(line):
    print(line, flush=True)  # a wait is seen at once, through a pipe too


def _holder_is_above(folder):
    """A slot's holder, or the gate's, is an ancestor of this process: a run inside a run whose environment was
    scrubbed, which would wait for its own parent."""
    holders = set()
    slots = [(f"small-{n}.lock", f"small-{n}.info") for n in range(1, SMALL_RUNS + 1)] + [(GATE.name, GATE.with_suffix(".info").name)]
    for lock, info in slots:
        with contextlib.suppress(OSError), open(folder / lock, "rb") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)  # free: its .info is an old holder's; closed at once
            except BlockingIOError:
                holders.update(map(int, re.findall(r"\(pid (\d+),", (folder / info).read_text())))
    if not holders:
        return False
    try:
        table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
        parents = dict(tuple(map(int, line.split())) for line in table.splitlines() if line.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    pid, seen = os.getpid(), set()
    while (pid := parents.get(pid, 0)) > 1 and pid not in seen:
        if pid in holders:
            return True
        seen.add(pid)
    return False


def _who(info):
    try:
        return info.read_text().strip()
    except OSError:
        return "another run"


def small_runs():
    """How many narrow runs this machine takes at once: SMALL_ALWAYS to SMALL_RUNS, by its cores and its memory."""
    try:
        gib = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        return SMALL_ALWAYS
    return max(SMALL_ALWAYS, min(SMALL_RUNS, (os.cpu_count() or 1) // CORES_A_RUN, round(gib) // GIB_A_RUN))


def _memory():
    """(all of the machine's memory, what is in use and cannot simply be dropped, pages swapped out since boot), or None
    where it cannot be read."""
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        physical = page * os.sysconf("SC_PHYS_PAGES")
        if sys.platform == "darwin":
            libc = ctypes.CDLL(None)
            if not _host:
                libc.mach_host_self.restype = ctypes.c_uint32
                _host.append(libc.mach_host_self())
            shape = struct.Struct("=4I9Q2I4Q4IQ")  # vm_statistics64 of mach/vm_statistics.h
            raw, count = ctypes.create_string_buffer(shape.size), ctypes.c_uint32(shape.size // 4)
            if libc.host_statistics64(ctypes.c_uint32(_host[0]), 4, raw, ctypes.byref(count)):  # 4: HOST_VM_INFO64
                return None
            stats = shape.unpack(raw.raw)
            wired, purgeable, swapouts, compressor, internal = stats[3], stats[13], stats[18], stats[19], stats[22]
            return physical, (internal - purgeable + wired + compressor) * page, swapouts
        free = re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.MULTILINE)
        swapouts = re.search(r"^pswpout (\d+)", Path("/proc/vmstat").read_text(), re.MULTILINE)
        return physical, physical - int(free[1]) * 1024, int(swapouts[1])
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _room(before, now):
    """How many places past SMALL_ALWAYS memory has room for: none when it cannot be read or a page went out to swap
    between the two readings. Each counts for GIB_A_RUN, its own run's use included or not: runs that start together all
    read the memory before any of them has used some, and only the places they hold tell one of the others."""
    if not before or not now or now[2] != before[2]:
        return 0
    return max(0, int((now[0] * SMALL_MEMORY - now[1]) // (GIB_A_RUN * 2**30)))


def _take_small(project, wait=3600, out=_say):
    """Take one of the machine's small_runs() slots; True when this call took it. Takes none where there is no lock
    (Windows), this process has one, or the run is inside one that holds a slot. The places past SMALL_ALWAYS open only
    while memory has room for that many (_room), and are taken first, highest number first: an older copy of this file
    knows only the first two."""
    me = str(os.getpid())
    if fcntl is None or _small or os.environ.get("TEST_GATE_HELD") or os.environ.get("TEST_SLOT_HELD", me) != me:
        return False
    folder = Path(os.environ.get("TEST_SLOT_FOLDER") or GATE.parent)  # the variable is for tests only
    free = []
    try:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for n in range(small_runs(), 0, -1):  # not inherited by programs we start, as the gate's
                free.append((folder / f"small-{n}.info", os.open(folder / f"small-{n}.lock", os.O_RDWR | os.O_CREAT, 0o600)))
        except OSError as error:  # a sandbox, say: a run is not stopped by the lack of a slot
            out(f"test slots: cannot use {folder} ({error.strerror}); going on without one")
            return False
        started, told, before = time.monotonic(), False, None
        further = free[:-SMALL_ALWAYS]
        if further:
            before = _memory()
            time.sleep(0.25)  # two readings apart: whether pages go out to swap now
        while True:
            now = _memory() if further else None
            places = further[:_room(before, now)] + free[len(further):]
            before = now
            for info, fd in places:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                free.remove((info, fd))
                _small.append(fd)
                with contextlib.suppress(OSError):  # the slot is held; only the next run's message is poorer
                    info.write_text(f"{project} (pid {me}, since {time.strftime('%H:%M:%S')})\n")
                os.environ["TEST_SLOT_HELD"] = me
                if told:
                    out(f"test slots: got one after {time.monotonic() - started:.0f} s")
                return True
            if not told and _holder_is_above(folder):
                return False
            holders = "; ".join(_who(info) for info, _ in reversed(places))
            if time.monotonic() - started > wait:
                _busy(f"test slots: waited {wait}s for {holders}; not running")
            if not told:
                shut = f" ({len(free) - len(places)} more only while memory has room)" if len(places) < len(free) else ""
                out(f"test slots: all {len(places)} small-run slots are taken{shut}; waiting for {holders}")
                told = True
            time.sleep(0.5)
    finally:
        for _, fd in free:
            os.close(fd)


def _drop_small():
    if _small:
        os.close(_small.pop())
        os.environ.pop("TEST_SLOT_HELD", None)


@contextlib.contextmanager
def small_slot(project, wait=3600, out=_say):
    """Hold one of the machine's small-run slots, the twin of gate: waits up to `wait` seconds, saying who has them."""
    took = _take_small(project, wait, out)
    try:
        yield
    finally:
        if took:
            _drop_small()


def _nested():
    """This process runs inside another run (a test's child, a runner's, a worker)."""
    me = str(os.getpid())
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or (os.environ.get("TEST_GATE_HELD") and not _slots)
                or os.environ.get("TEST_SLOT_HELD", me) != me
                or (os.environ.get("TEST_SCRATCH_RUN") and _maker(os.environ["TEST_SCRATCH_RUN"]) != me))


def _git(folder, *args, ok=(0,)):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # a hook's GIT_DIR names another repo
    done = subprocess.run(["git", "--no-optional-locks", "-C", folder, *args], capture_output=True, timeout=20, env=env)
    if done.returncode not in ok:
        raise OSError(f"git {args[0]} failed")
    return done


def _within(path, root):
    return path == root or path.startswith(os.path.join(root, ""))


def _import_places(sites):
    """What sys.path and the editable installs' finders name besides the standard library and site-packages: code that
    may lie where git does not look."""
    stdlib = [os.path.realpath(sysconfig.get_path(name)) for name in ("stdlib", "platstdlib")]
    places = {os.path.realpath(entry or ".") for entry in sys.path}
    places = {path for path in places
              if not {"site-packages", "dist-packages"} & set(Path(path).parts) and not any(_within(path, s) for s in stdlib)}
    for site in sites:
        for finder in Path(site).glob("__editable__*finder.py"):
            mapping = re.search(r"^MAPPING\b[^=]*=\s*(\{.*\})\s*$", finder.read_text(), re.M)
            places.update(map(os.path.realpath, ast.literal_eval(mapping[1]).values()))
    return sorted(places)


def _raise(error):
    raise error


def _outside_code(places, top):
    """(path, size, time) of the code in each place outside the repository; OSError where that cannot be told: a place
    that holds the repository or the home folder (never walked), too many files, one that cannot be read."""
    home, run = os.path.realpath(Path.home()), os.path.realpath(os.environ.get("TEST_SCRATCH_RUN") or os.devnull)
    found, seen, looked = [], set(), 0
    for place in places:
        if _within(place, top) or _within(place, run) or not os.path.exists(place):
            continue
        if _within(top, place) or _within(home, place):
            raise OSError(f"{place} is too wide to compare")
        files = [place] if os.path.isfile(place) else []  # a zip on the path: compared as one file
        for folder, subfolders, names in () if files else os.walk(place, onerror=_raise, followlinks=True):
            if os.path.realpath(folder) in seen:  # a link back up
                subfolders.clear()
                continue
            seen.add(os.path.realpath(folder))
            subfolders[:] = sorted(s for s in subfolders if not s.startswith(".") and s != "__pycache__")
            looked += len(names) + 1
            if looked > _WALK_CAP:
                raise OSError("too many files outside the repository to compare")
            files += [os.path.join(folder, n) for n in names if n.endswith((".py", ".so", ".pyd")) and not n.startswith(".")]
        found += [(path, st.st_size, st.st_mtime_ns) for path, st in ((f, os.stat(f)) for f in sorted(files))]
    return found


def green_key(args):
    """One hash for exactly what a run of `args` would test: the code (HEAD, the diff, untracked files, and what sys.path
    and editable installs take from outside the repository), the folder, the arguments, the Python and its packages, the
    environment but for noise. None (nothing to refuse or record) on CI, inside another run, and wherever a change could
    go unseen: no git commit, git fails, an argument names a path outside the repository or one it ignores, a submodule
    is dirty, an untracked folder is a repository of its own, or the code outside cannot be compared."""
    global _first
    if os.environ.get("CI") or _nested():
        return None
    try:
        if _first is None:  # later calls see the same: a run sets variables and paths of its own as it goes
            run = os.environ.get("TEST_SCRATCH_RUN") or "\0"  # its folder's name is new every time
            sites = [os.path.realpath(p) for p in sys.path if os.path.basename(p) in ("site-packages", "dist-packages")]
            _first = (sorted((k, v.replace(run, "<run>")) for k, v in os.environ.items() if not _NOISE.fullmatch(k)),
                      sites, _import_places(sites))
        env, sites, places = _first
        top = os.fsdecode(_git(".", "rev-parse", "--show-toplevel").stdout.rstrip(b"\n"))
        head = _git(top, "rev-parse", "HEAD").stdout.decode().strip()
        for arg in map(str, args):
            named = arg.partition("=")[2] if arg.startswith("-") else arg.split("::")[0]
            if not named or named == os.devnull or not os.path.exists(named):
                continue
            path, root = os.path.realpath(named), os.path.realpath(top)
            if path != root and (not path.startswith(root + os.sep)
                                 or _git(top, "check-ignore", "-q", "--", path, ok=(0, 1)).returncode == 0):
                return None
        diff = _git(top, "diff", "HEAD", "--binary", "--no-ext-diff", "--no-textconv", "--submodule=short",
                    "--ignore-submodules=none").stdout
        if re.search(rb"^\+Subproject commit [0-9a-f]+-dirty$", diff, re.M):  # what changed inside it is not in the diff
            return None
        parts = [top, os.getcwd(), head, diff, _outside_code(places, os.path.realpath(top))]
        names = _git(top, "ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0")
        files = [(os.path.join(top, name), os.lstat(os.path.join(top, name))) for name in map(os.fsdecode, filter(None, names))]
        big = sum(st.st_size for _, st in files) > 50_000_000  # then by size and time, not content
        for path, st in files:
            if stat.S_ISLNK(st.st_mode):
                parts += [path, os.readlink(path)]
            elif stat.S_ISREG(st.st_mode):
                parts += [path, f"{st.st_size} {st.st_mtime_ns}" if big else Path(path).read_bytes()]
            else:
                return None
        python = (os.environ.get(TRIED_ENV) or "").split(os.pathsep)[0] or sys.executable  # not the run's named copy
        parts += [list(map(str, args)), python, sys.version, sys.flags.optimize, sys.warnoptions, env]
        parts += [(site, os.stat(site).st_mtime_ns if os.path.isdir(site) else 0) for site in sites]
    except (OSError, ValueError, TypeError, SyntaxError, subprocess.SubprocessError):
        return None
    digest = hashlib.sha256()
    for part in parts:
        data = part if isinstance(part, bytes) else repr(part).encode()
        digest.update(len(data).to_bytes(8, "big") + data)
    key = digest.hexdigest()
    _heads[key] = head[:8]
    return key


def mark_green(project, key, passed=True):
    """Record that the run of this key passed; passed=False takes an earlier pass back (the same state has now failed
    too: a flaky test must stay runnable). A lost record only allows a re-run."""
    line = f"{key}\t{time.strftime('%Y-%m-%d %H:%M:%S')}\t{_heads.get(key, '?')}\t{'passed' if passed else 'failed'}\n"
    with contextlib.suppress(OSError):
        fd = os.open(ROOT / project / ".green", os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, line.encode())  # one write: two runs' lines never mix
        finally:
            os.close(fd)


def green_before(project, key):
    """Why this run is not to be made (the sentence to print, with exit status 75): it passed on exactly this state.
    None: run it, always so with TEST_AGAIN set."""
    if os.environ.get("TEST_AGAIN"):
        return None
    try:
        fd = os.open(ROOT / project / ".green", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with open(fd, errors="replace") as record:
            lines = record.read().splitlines()[-500:]
    except OSError:
        return None
    for line in reversed(lines):
        fields = line.split("\t")
        if len(fields) == 4 and fields[0] == key:
            if fields[3] != "passed":
                return None
            return (f"not run: these tests already passed on exactly this state at {fields[1]} ({fields[2]}). Nothing "
                    "changed since: not the code git or sys.path shows, the arguments, the Python or the environment. Not "
                    "compared: files git ignores, installed packages edited in place, programs on PATH. Run them again "
                    "anyway: TEST_AGAIN=1")
    return None


@contextlib.contextmanager
def gate(project, wait=3600, path=None, out=print):
    """Hold the machine's one full-suite slot. Waits up to `wait` seconds, saying who has it; then gives up.
    A run started while this process holds the slot (TEST_GATE_HELD) goes straight in, and so does every run where
    there is no lock to hold (Windows)."""
    if os.environ.get("TEST_GATE_HELD") or fcntl is None:
        yield
        return
    _drop_small()  # a full run never waits holding a small slot
    path = Path(path or GATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    info = path.with_suffix(".info")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)  # not inherited by programs we start, so a leftover child can't keep the slot
    started, told = time.monotonic(), False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                holder = info.read_text().strip() if info.exists() else "another run"
                if time.monotonic() - started > wait:
                    _busy(f"test gate: waited {wait}s for {holder}; not running")
                if not told:
                    out(f"test gate: waiting for {holder}")
                    told = True
                time.sleep(2)
        info.write_text(f"{project} (pid {os.getpid()}, since {time.strftime('%H:%M:%S')})\n")
        os.environ["TEST_GATE_HELD"] = "1"
        before = os.environ.get("TEST_SLOT_HELD")
        os.environ["TEST_SLOT_HELD"] = str(os.getpid())  # for what it starts: no small slot inside a full run
        _slots.append(fd)
        try:
            yield
        finally:
            _slots.remove(fd)
            os.environ.pop("TEST_GATE_HELD", None)
            if before is None:
                os.environ.pop("TEST_SLOT_HELD", None)
            else:
                os.environ["TEST_SLOT_HELD"] = before
    finally:
        os.close(fd)  # frees the slot; it also frees by itself when this process dies


class _RusageV2(ctypes.Structure):  # <sys/resource.h> rusage_info_v2, padded so a newer kernel can't write past it
    _fields_ = ([("uuid", ctypes.c_uint8 * 16)] + [(f"f{i}", ctypes.c_uint64) for i in range(16)]
                + [("diskio_bytesread", ctypes.c_uint64), ("diskio_byteswritten", ctypes.c_uint64), ("pad", ctypes.c_uint8 * 512)])


def written_self(pid=None):
    """Bytes this process (or another of ours) has written to disk since it started; None where that can't be read.
    Counted when the system does the write, so call it after the work, not during."""
    pid = pid or os.getpid()
    if sys.platform == "darwin":
        info = _RusageV2()
        lib = ctypes.CDLL(ctypes.util.find_library("proc"))
        return info.diskio_byteswritten if lib.proc_pid_rusage(pid, 2, ctypes.byref(info)) == 0 else None
    try:
        for line in Path(f"/proc/{pid}/io").read_text().splitlines():
            if line.startswith("write_bytes:"):
                return int(line.split()[1])
    except OSError:
        pass
    return None


def over_budget(written, budget_gb):
    """Why a run whose own processes wrote `written` bytes breaks its budget of `budget_gb` GB; None when it is within
    it, has no budget, or the bytes could not be counted. For written_self() bytes only, never the whole machine's:
    other programs write too, and a budget must not fail on what the owner is doing."""
    if budget_gb is None or written is None or written <= budget_gb * 1e9:
        return None
    return (f"the run's own processes wrote {written / 1e9:.2f} GB, over the budget of {budget_gb:g} GB. "
            "Find what started writing more (see the most-written list); raise the budget only for a change that is meant to write more")


def disk_written():
    """Bytes every disk of this machine has been asked to write since boot (macOS); None elsewhere."""
    if sys.platform != "darwin":
        return None
    try:
        text = subprocess.run(["ioreg", "-c", "IOBlockStorageDriver", "-r", "-w0"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.findall(r'"Bytes \(Write\)"=(\d+)', text)
    return sum(map(int, found)) if found else None


def _system_temp():
    """The folders programs use when they ignore TMPDIR (macOS mktemp, Cocoa apps), and Chrome's clone folder."""
    places = [Path("/tmp")]
    orig = os.environ.get("TEST_SCRATCH_ORIG_TMPDIR")
    if orig:
        places.append(Path(orig))
    clones = None
    if sys.platform == "darwin":
        try:
            user_temp = Path(os.confstr(65537))  # _CS_DARWIN_USER_TEMP_DIR
            places.append(user_temp)
            clones = user_temp.parent / "X" / "com.google.Chrome.code_sign_clone"
        except (OSError, ValueError):
            pass
    return list(dict.fromkeys(p.resolve() for p in places)), clones


def snapshot():
    """What is in the system temp folders now: compare with leaks() after the run."""
    places, clones = _system_temp()
    names = {str(p / n) for p in places if p.is_dir() for n in os.listdir(p)}
    return names, (len(os.listdir(clones)) if clones and clones.is_dir() else 0)


def leaks(before, prefixes):
    """Entries that appeared in the system temp folders since `before` and start with one of `prefixes`, plus how
    many Chrome clone folders were added. Only our own prefixes: other programs use these folders too."""
    names, clones = snapshot()
    new = sorted(n for n in names - before[0] if os.path.basename(n).startswith(tuple(prefixes)) and not n.startswith(str(ROOT.resolve())))
    return new, max(0, clones - before[1])


if __name__ == "__main__":  # python testscratch.py <project> -- <command ...>: a full suite from a shell script or Makefile
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        raise SystemExit("usage: testscratch.py <project> -- <command> [args...]")
    with gate(sys.argv[1]):
        folder, disk = start_run(sys.argv[1]), disk_written()
        code = subprocess.run(sys.argv[3:]).returncode
        if code:
            mark_failed(folder)
        after = disk_written()
        if disk is not None and after is not None:
            print(f"disk written during run: {(after - disk) / 1e9:.1f} GB (whole machine)")
    sys.exit(code)
