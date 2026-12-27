"""A plain-file test runner: a project's checks, each test file in its own process under a time limit.

A project's run.py configures this module once, then stands for it (imported) or runs main() (run):

    import sys
    from harness import plain_runner
    plain_runner.configure(__file__, project=..., app_name=..., waits=waits, settings=harness_settings, ...)
    if __name__ == "__main__":
        signal.signal(signal.SIGTERM, plain_runner._stopped)
        sys.exit(plain_runner.main())
    sys.modules[__name__] = plain_runner  # its checks' patches reach the real module

  run.py              the fast set: every change
  run.py --all        fast + slow: the full set
  run.py test_read    only these files (with --all, also their slow runs)
  run.py --changed    only the files this branch's change reaches (--base=REF, else integration, else main); the fast set when it
                      can't tell
  run.py --serial     one file at a time (debugging)

Files run side by side, one per CPU the machine reports (the owner's standard, 2026-12-13: no fixed count): another
starts only while the running files' memory is inside the memory dial's budget (the kit's memory_budget: RAM less what
everything else uses, a margin, compression and swap growth; one file always runs) and the machine isn't hot (serious:
none starts; critical: the run stops). A real-model run and a file marked `# alone: <why>` run with nothing beside them,
after the others. Files named on the command line, and --serial, run one at a time. Each file has a temp folder of its
own in the run's (<run>/f<n>), so what it leaves is charged to it alone.

The fast set is every test_*.py run plainly (but SLOW_ONLY); each must finish within FAST_LIMIT_S.
The slow set is the runs with real models (SLOW), each within its own limit. A file that fails or runs over its limit
fails the run; nothing is ever run twice to get it green (a flaky check is a bug). Exit 0 only if every file passed.
Where the engine can say so (testscratch.green_key), a run that already passed on exactly this state is not run again
(exit 75; TEST_AGAIN=1 runs it anyway); only a run with every file passed and nothing skipped is recorded.
Every file's temp files are the run's own (testscratch.py: /tmp/ts/<project>/<run>, TMPDIR and Chrome's
MAC_CHROMIUM_TMPDIR pointing there): nothing goes to the Trash; a run that leaves one of the project's own temp names
outside its folder fails (LEAK_PREFIXES); names other programs make too (REPORT_PREFIXES), and a change in the owner's
own app folders (OWN: its logs, Application Support), are said with the file they happened during, never a failure. A
full run (no files named) holds the machine's one test slot (testscratch.gate), and says the bytes the machine wrote
while each file ran, the most first. A process a file started that still runs when it ends (its parent gone or not, in a
session of its own or not) is stopped, and the file fails naming it: each file's processes carry its mark (LEAK_MARK) in
their environment, or (a plugin, whose environment the host makes anew) the run's folder as their TMPDIR.
Every process of a run shows <project>-tests in ps, top and Activity Monitor: the runner starts itself again, once, from
a copy of its Python by that name in the run's folder (testscratch.run_named), so every check it starts runs on it too.
A file that needs a tool says so in a line `# needs: node, chrome` (a command on PATH, "linux" / "macos": this system, or
"chrome": Chrome for Testing, at $CHROME or puppeteer's cache — never the owner's own Chrome); without the tool it is
skipped, said loudly, never failed — except with --strict or on CI ($CI set): there a skip fails the run, so a missing
tool can't pass unseen.
With the project's harness settings: the run starts only on the one interpreter they name (<PREFIX>_PYTHON_ANY=1 for a
deliberate other one), drops secret-looking variables (…KEY, …TOKEN…) from the environment every check inherits, and
lifts the network guard each check runs behind for the real-model runs only (<PREFIX>_ALLOW_NETWORK=1).
--changed asks the harness's picker which test files the change reaches, file by file: a change to
the runner or the harness picks everything; a changed file of the extension also runs every check that drives Chrome;
a changed file it places under no check makes it run the whole fast set, said with that file. A changed module also picks
every check whose helper modules (*_kit.py) import it. Its blind spots, a module reached only through another module
(it reads one level of imports) or through a name computed at run time, are what the full run before merging is for.
This file imports only the standard library, psutil (when there) and testscratch as it loads, so a copy of a project
without the kit can carry it alone.
"""
import contextlib, hashlib, importlib, os, re, secrets, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

try:  # (a run on a Python without it is refused by the interpreter check first, in plain words)
    import psutil
except ModuleNotFoundError:
    psutil = None

import testscratch  # the shared test scratch, gate and write counters (vendored: keep it as it is)

# The project's facts, filled by configure(). Without harness settings (a copy without the kit) the harness names stay
# None: no interpreter check, no scrub, no network guard escape, no --changed, and psutil's figures for the memory dial.
harness_settings = environment = interpreter_guard = kit = memory_budget = NETWORK_ESCAPE = None
waits = None  # the project's waits.py: its SLOW (how much slower this machine is), not this module's SLOW runs
PROJECT = NAME = HERE = PREFIX = CHROME = None
# the temp names the project's own code and checks make: one outside the run's folder fails the run
LEAK_PREFIXES = ()
# names other programs make too (Python's default tmp…): one that appears is said, with the file it appeared during,
# never a failure (a run's result never depends on what else the machine was doing)
REPORT_PREFIXES = ()
# what a full run's own test processes may write (each file's process and the programs it starts, never the whole
# machine's: the owner's own use of the Mac never fails a run), GB; over it the run fails (testscratch.over_budget).
# None: report-only (the owner's word, 2026-12-11: "Report-only (None)", replacing 7.5 GB). The count is not a
# base for a failing check: the same five files counted 0.16 GB, then 0.10 GB, a program that exits between two looks
# is missed, and Chrome's own writes read 0: a limit near the counted figure would flake, one far above it would
# never fire (the count is a floor, so it never over-counts). The
# run says each file's figure, its own total and the whole machine's; a budget comes back only with a stable count
WRITE_BUDGET_GB = None
SLOW = {}  # file and its arguments -> limit in seconds: the runs with real models
SLOW_ONLY = set()  # files with nothing to check without the real models: kept out of the fast set
OWN = {}  # label -> the owner's real app's folder: a change while a file runs is said with it
SOURCE = ""  # where the Python sources are in the repo ("" its root, or "src/"): a changed file's module name is below it
EXTENSION_ENV = None  # the variable naming each file's own assembled browser extension folder (a project that has one)
LEAK_MARK = None  # in each file's environment, so in every process it starts: whose it is
WORKERS_ENV = None  # pins how many files run side by side (the runner's own checks)
STRICT_ENV = None  # "1" in each file's environment when the run is strict (a test of timing may fail where it can't judge)
PORTS_ENV = None  # each file's own block of ports, "first-last" (the project's scratch.py picks from it)
BUDGET_ENV = THERMAL_ENV = CPU_ENV = None  # pin the dial's readings (the runner's own checks)
REFUSE_REPEAT = True  # no identical re-run of a run that passed (testscratch.green_before)
FAST_LIMIT_S = 30
YIELD_NICE = 10  # every run at this lower priority: a test run never slows the app you are using


def configure(script, *, project, app_name, waits, settings=None, env_prefix=None, slow=None, slow_only=(),
              write_budget_gb=None, leak_prefixes=(), report_prefixes=(), source="", extension_env=None,
              refuse_repeat=True):
    """The project's facts, once, from its run.py (`script`: its __file__; this module answers as it from then on).
    settings: its harness_settings module, already imported (None: a copy without the kit). env_prefix: PROJECT in
    capitals unless said. app_name names the owner's app folders, <PREFIX>_OWN_LOGS / _OWN_SUPPORT others (the runner's
    own checks)."""
    prefix = env_prefix or project.upper()
    facts = {"__file__": str(Path(script).resolve()), "HERE": Path(script).resolve().parent, "PROJECT": project,
             "NAME": app_name, "PREFIX": prefix, "waits": waits, "harness_settings": settings,
             "SLOW": dict(slow or {}), "SLOW_ONLY": set(slow_only), "WRITE_BUDGET_GB": write_budget_gb,
             "LEAK_PREFIXES": tuple(leak_prefixes), "REPORT_PREFIXES": tuple(report_prefixes), "SOURCE": source,
             "EXTENSION_ENV": extension_env, "REFUSE_REPEAT": refuse_repeat, "LEAK_MARK": f"{prefix}_TEST_FILE",
             "WORKERS_ENV": f"{prefix}_TEST_WORKERS", "STRICT_ENV": f"{prefix}_STRICT",
             "PORTS_ENV": f"{prefix}_TEST_PORTS", "CPU_ENV": f"{prefix}_TEST_CPU_PERCENT",
             "BUDGET_ENV": f"{prefix}_TEST_MEMORY_BUDGET", "THERMAL_ENV": f"{prefix}_TEST_THERMAL_STATE"}
    facts["OWN"] = {"logs": Path(os.environ.get(f"{prefix}_OWN_LOGS") or Path.home() / "Library" / "Logs" / app_name),
                    "Application Support": Path(os.environ.get(f"{prefix}_OWN_SUPPORT")
                                                or Path.home() / "Library" / "Application Support" / app_name)}
    facts.update(environment=None, interpreter_guard=None, kit=None, memory_budget=None, NETWORK_ESCAPE=None)
    if settings is not None:  # an optional test kit's harness, whose facts `settings` has stated (a module of it gone
        # fails here, loudly; only memory_budget may lack its pytest)
        facts["environment"], facts["interpreter_guard"], facts["kit"] = (
            importlib.import_module(f"harness.{name}") for name in ("environment", "interpreter_guard", "project"))
        stated = facts["kit"].current().env_prefix  # one prefix for all: else the guard's escape and the rest part ways
        if stated != prefix:
            raise SystemExit(f"plain_runner: the harness settings' env_prefix is {stated} and this runner's is {prefix}: "
                             "give configure() the same env_prefix")
        facts["NETWORK_ESCAPE"] = facts["kit"].current().env_name("ALLOW_NETWORK")  # the network guard's escape
        try:  # the kit's memory dial: what the files running side by side may hold, before macOS swaps
            dial = facts["memory_budget"] = importlib.import_module("harness.memory_budget")  # (it imports pytest)
            facts.update(BUDGET_ENV=dial.BUDGET_PIN_ENV, THERMAL_ENV=dial.THERMAL_PIN_ENV)
        except ModuleNotFoundError as missing_kit:
            if missing_kit.name != "pytest":
                raise
    facts["CHROME"] = os.environ.get("CHROME") or test_chrome()
    if facts["CHROME"] and _owners_chrome(facts["CHROME"]):
        raise SystemExit(f"$CHROME leads to the owner's own Chrome ({facts['CHROME']}): tests never use it. Unset CHROME "
                         "and get Chrome for Testing: npx @puppeteer/browsers install chrome@stable --path "
                         "~/.cache/puppeteer")
    if facts["CHROME"]:
        os.environ["CHROME"] = facts["CHROME"]  # every check's own Chrome: the same one (a check reads $CHROME first)
    globals().update(facts)


def _configured():
    if PROJECT is None:
        raise SystemExit("plain_runner: call configure(...) first, with the project's facts, from its run.py")


def _env(name):
    """This project's variable of that name (<PREFIX>_<name>)."""
    return os.environ.get(f"{PREFIX}_{name}")


def _owners_chrome(path):
    """Whether path (links followed; any letter case, as macOS finds it) is in an installed Google Chrome: the owner's."""
    real = os.path.realpath(path).casefold() + "/"
    return any(real.startswith(os.path.realpath(os.path.expanduser(f"{top}/Google Chrome.app")).casefold() + "/")
               for top in ("/Applications", "~/Applications"))


def test_chrome(home=None):
    """The tests' Chrome: Chrome for Testing (puppeteer's cache, or agent-browser's), the newest; never the owner's
    own Chrome. "" when there is none (the checks that need it are skipped, said loudly). As chrome.mjs's testChrome."""
    home, cft = Path(home or Path.home()), "Google Chrome for Testing"
    version = lambda p: tuple(int(x) for x in (re.search(r"(\d+(?:\.\d+)+)", p.name) or [0, "0"])[1].split("."))
    def under(folder, inside):
        try:
            return [d / inside(d.name) for d in sorted(folder.iterdir(), key=version, reverse=True)]
        except OSError:
            return []
    mac = lambda n: Path("chrome-mac-arm64" if n.startswith("mac_arm") else "chrome-mac-x64", f"{cft}.app", "Contents",
                         "MacOS", cft)
    found = [*under(home / ".cache" / "puppeteer" / "chrome",
                    lambda n: Path("chrome-linux64", "chrome") if n.startswith("linux") else mac(n)),
             *under(home / ".agent-browser" / "browsers", lambda n: Path(f"{cft}.app", "Contents", "MacOS", cft))]
    return next((str(p) for p in found if p.exists()), "")


NEEDS = re.compile(r"^# needs: (.+)$", re.M)


SYSTEMS = {"linux", "macos"}  # a `# needs:` that is a system: its files run there, never a missing tool here


def missing(f, have=None):
    """The tools file f says it needs (`# needs: ...`) that this machine lacks."""
    have = have or (lambda tool: bool(CHROME) and Path(CHROME).exists() if tool == "chrome" else  # CHROME: read now; "" = none
                    sys.platform.startswith("linux") if tool == "linux" else sys.platform == "darwin" if tool == "macos"
                    else shutil.which(tool))  # "linux" / "macos": the system
    m = NEEDS.search(Path(f).read_text(errors="replace"))
    return [t for t in (s.strip() for s in m.group(1).split(",")) if t and not have(t)] if m else []


def plan(folder=None, every=False, names=(), slow=None, fast_limit=None, slow_only=None):
    """[(file, args, limit)]: the fast set (or only the named files), plus with every=True the slow
    runs (of the named files only, when named)."""
    _configured()
    folder = HERE if folder is None else folder
    slow, slow_only = SLOW if slow is None else slow, SLOW_ONLY if slow_only is None else slow_only
    fast_limit = FAST_LIMIT_S if fast_limit is None else fast_limit
    files = sorted(Path(folder).glob("test_*.py"))
    wanted = {n if n.endswith(".py") else n + ".py" for n in names}
    if wanted:
        missing = wanted - {f.name for f in files}
        if missing:
            raise SystemExit(f"no such test file: {', '.join(sorted(missing))}")
        files = [f for f in files if f.name in wanted]
    else:
        files = [f for f in files if f.name not in slow_only]
    runs = [(f, (), fast_limit) for f in files]
    if every:
        runs += [(Path(folder) / name, tuple(args), limit) for (name, *args), limit in slow.items()
                 if not wanted or name in wanted]
    return runs


def _kill(p, family):
    """The file, its process group and everything it started (even in a session of its own)."""
    for proc in family:
        try:
            proc.kill()
        except psutil.Error:
            pass
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:  # the group is gone already
        pass
    p.wait()
    psutil.wait_procs(family, timeout=5)  # gone before anything is cleared up after them (a dying helper can still write)


def left_running(token, since, folder=None):
    """The processes started since then that carry this file's mark and still run (zombies and others' left out). A
    token ending in "-": any file's of that run. folder: also those without a mark whose TMPDIR is the run's folder (a
    plugin: the host makes its environment anew, with the run's TMPDIR); each file has a folder of its own (run.py gives
    it one in the run's), so they are this file's, whatever runs beside it. Never this process or one it descends
    from: a run started inside another (the runner's own checks) must
    not stop the runner that started it, which carries no mark and, started again from its named copy, the run's
    TMPDIR."""
    out = []
    try:
        own = {os.getpid(), *(parent.pid for parent in psutil.Process().parents())}
    except (psutil.Error, OSError, SystemError):
        own = {os.getpid(), os.getppid()}
    for proc in psutil.process_iter(["create_time"]):
        try:
            if proc.pid in own or proc.info["create_time"] < since:
                continue
            env = proc.environ()
            mark = env.get(LEAK_MARK) or ""
            tmpdir = env.get("TMPDIR", "").rstrip("/")
            if mark == token or (token.endswith("-") and mark.startswith(token)) or \
                    (folder and not mark and (tmpdir + "/").startswith(str(folder).rstrip("/") + "/")):  # (or under it)
                out.append(proc)
        except (psutil.Error, OSError, SystemError):  # gone meanwhile, a zombie, or not ours to read (macOS: one
            continue                                    # ending while read can come back as a SystemError)
    return out


def stop(procs):
    """Each process: TERM, then KILL what is still there after 3 s; -> what they were, in a few words each."""
    said = []
    for p in procs:
        try:
            said.append(" ".join(p.cmdline())[:160] or p.name())
            p.terminate()
        except psutil.Error:
            continue
    _, alive = psutil.wait_procs(procs, timeout=3)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=3)
    return said


BUSY_FROM = 0.75  # load per core (the last minute's average) from which this machine counts as busy
BUSY_MOST = 4.0  # waits and limits stretched at most this much


def busy_factor(load=None, cores=None):
    """How much longer a file's waits and limit get when it starts now: 1 on a quiet machine; on a busy one (another
    program's heavy run on the same CPU) twice its load per core, in halves, at most BUSY_MOST. A wait for the thing
    then only fails later and nothing it checks is weaker; a check that measures real time can't be stretched, so on a
    busy machine it is skipped out loud (waits.realtime), never passed or failed on a clock that isn't kept. A run of
    files side by side judges it once, before its first file starts: after that the load is mostly its own."""
    load = os.getloadavg()[0] if load is None else load
    per_core = load / (cores or os.cpu_count() or 1)
    return 1.0 if per_core < BUSY_FROM else min(BUSY_MOST, max(1.5, round(per_core * 4) / 2))


def _yield():
    """In the run's own process, before the file starts: lower its priority (and so everything it starts). Already at the
    lowest, or close (macOS refuses at its limit, Linux clamps at 19): it is as low as it goes; any other refusal is an
    error."""
    try:
        os.nice(YIELD_NICE)
    except OSError:
        if os.getpriority(os.PRIO_PROCESS, 0) < 19:
            raise


PORTS_FIRST, PORTS_LAST, PORTS_EACH = 20000, 32767, 100  # below the ports the system gives outgoing connections (macOS:
# 49152 up, net.inet.ip.portrange.first; Linux: 32768 up, ip_local_port_range): one picked there is never taken meanwhile


def port_block(folder):
    """The next file's own block of ports ("first-last"), one after another across every run of this project at the same
    time and every run inside one (a counter in the project's scratch folder, under a lock); after the last, from the
    first again: its file ended long before."""
    import fcntl
    with open(Path(folder) / ".ports", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        n = int(f.read().strip() or 0)
        f.seek(0)
        f.truncate()
        f.write(str(n + 1))
    first = PORTS_FIRST + n % ((PORTS_LAST + 1 - PORTS_FIRST) // PORTS_EACH) * PORTS_EACH  # (whole blocks, round again)
    return f"{first}-{first + PORTS_EACH - 1}"


ALONE = re.compile(r"^# alone: (.+)$", re.M)  # a file that runs with nothing beside it, and why


def a_checks_run():
    """Whether this run is one the runner's own checks started: they always point it at a folder of made-up check files
    (<PREFIX>_TESTS_FOLDER). Not TEST_SCRATCH_RUN: every run has it once it starts again from its named copy."""
    return bool(_env("TESTS_FOLDER"))


def workers(cpus=None, checks_run=True):
    """How many files run side by side: one per CPU the machine reports, no fixed count (the owner's standard of
    2026-12-13); at least one. <PREFIX>_TEST_WORKERS pins it, in a run a check starts only (checks_run): one left set in
    a shell never pins a real run."""
    pinned = os.environ.get(WORKERS_ENV) if checks_run else None
    if pinned:
        if not pinned.isdigit():
            raise SystemExit(f"{WORKERS_ENV}={pinned!r}: a number of files side by side, or unset (one per CPU)")
        return max(1, int(pinned))
    return max(1, cpus or os.cpu_count() or 1)


def alone(f, args=()):
    """Why this run has nothing beside it, or None: a real-model run (its arguments: the models' memory and GPU), or a
    file whose first lines say `# alone: <why>`."""
    if args:
        return "a real-model run"
    m = ALONE.search(Path(f).read_text(errors="replace")[:2000])
    return m.group(1).strip() if m else None


MARGIN = 0.10  # the dial's margin, where the kit is left out (its MARGIN_FRACTION)
CPU_ROOM = 85.0  # % of every CPU busy (all programs, the run's own files too) from which no other file starts beside them
THERMAL_SERIOUS, THERMAL_CRITICAL = 2, 3  # macOS's thermal states (the kit's)


class Dial:
    """Whether another file may start beside those running: the CPUs not near full (CPU_ROOM: a file that drives
    Chrome runs several processes, so a count of files alone would oversubscribe them and every file would crawl); the
    kit's memory dial (memory_budget.suite_budget: RAM less what everything else uses, less a margin, less what
    compression and swap growth say), read with the running files' footprints; and the machine's temperature (serious:
    no new file; critical: the run stops). Without the kit (the public copy): psutil's figures and the same margin."""

    def __init__(self):
        self.window = memory_budget.PressureWindow() if memory_budget else None
        self.thermal = memory_budget.ThermalReader() if memory_budget else None
        psutil.cpu_percent(interval=None)  # (its first reading counts from here)

    def cpu(self):
        """% of every CPU busy since the last look."""
        return float(os.environ[CPU_ENV]) if os.environ.get(CPU_ENV) else psutil.cpu_percent(interval=None)

    def footprint(self, pids):
        total = 0
        for pid in pids:
            n = memory_budget.process_footprint(pid) if memory_budget else None
            if n is None:
                try:
                    n = psutil.Process(pid).memory_info().rss
                except psutil.Error:
                    n = 0
            total += n
        return total

    def budget(self, suite_total):
        """Bytes the running files may hold together now; None when the machine can't be read."""
        if os.environ.get(BUDGET_ENV):  # (pinned: the runner's own checks)
            return int(os.environ[BUDGET_ENV])
        if memory_budget:
            memory = memory_budget.read_system_memory()
            if memory is None:
                return None
            return memory_budget.suite_budget(memory, suite_total, self.window.add(time.monotonic(), memory))
        vm = psutil.virtual_memory()
        others = max(0, vm.total - vm.available - suite_total)
        return max(0, vm.total - others - int(vm.total * MARGIN))

    def heat(self):
        """macOS's thermal state: 0 nominal … 3 critical (<PREFIX>_TEST_THERMAL_STATE pins it; 0 without the kit)."""
        if os.environ.get(THERMAL_ENV):
            return int(os.environ[THERMAL_ENV])
        return self.thermal.state() if self.thermal else 0


def run(runs, python=sys.executable, out=print, busy=None, written=None, background=0.0, own_written=None, workers=1):
    """Each run in its own process: [(name, seconds, "ok" | "failed" | "over the limit" | "skipped" | "other system" |
    "not run", output tail)]: "other system" for a file that needs linux / macos run elsewhere, "skipped" for a missing
    tool, "not run" when the machine got too hot to go on. Up to `workers` files run side by side, each starting only
    inside the memory dial's budget (one always runs); a real-model run and a file marked `# alone:` run with nothing
    beside them, after the others. busy(): its stretch on a busy machine (<PREFIX>_TEST_SLOW for its waits, its limit with
    them, and <PREFIX>_NO_REALTIME), said on its line; by default busy_factor, the machine's load per core: asked before
    each file of a run one at a time, once before the first file of a run side by side. written: {name: bytes the machine wrote while it ran, less `background` (its own rate, bytes a second,
    measured before the run)} (macOS; one file at a time only: side by side, the machine's writes are no one file's),
    filled in. own_written: {name: bytes its own processes wrote (OwnBytes)}, filled in."""
    _configured()
    results = []
    temp = testscratch.start_run(PROJECT)  # the run's folder (a run inside another shares it)
    # this call's own folder: the run's, or for a run inside another (a check's), the folder of the file that started it
    # (its TMPDIR, in the run's), so its files' folders and what they leave are never another file's
    tmp = Path(os.environ.get("TMPDIR") or temp)
    base = tmp if tmp == temp or temp in tmp.parents else temp
    run_id = secrets.token_hex(3)  # this call's own marks: a run inside another never takes the outer one's processes
    started = time.time() - 1
    try:
        _run_files(runs, python, out, busy, base, run_id, results, {} if written is None else written, background,
                   own_written, workers)
    finally:  # even a stopped run: the files it was running, and what any of them left, stopped
        left = left_running(f"{run_id}-", started, base)
        if left:
            out(f"stopped {len(left)} process{'es' if len(left) > 1 else ''} the run's files left running: "
                + "; ".join(stop(left)))
    return [r for _, r in sorted(results)]


class OwnBytes:
    """Bytes a file's own processes wrote (macOS, Linux): the file's process, read when it has exited and before it is
    reaped (after, the count is gone), and every process it started, read while they run (each at its highest: a
    program that exits between two looks loses its last moments' writes, so this is a floor)."""

    def __init__(self):
        self.seen = {}  # (pid, started) -> the most it was seen to have written

    def look(self, procs):
        for proc in procs:
            try:
                key, n = (proc.pid, proc.create_time()), testscratch.written_self(proc.pid)
            except psutil.Error:
                continue
            if n is not None:
                self.seen[key] = max(self.seen.get(key, 0), n)

    def family(self, pid):
        try:
            root = psutil.Process(pid)
            return [root, *root.children(recursive=True)]
        except psutil.Error:
            return []

    def total(self):
        return sum(self.seen.values()) if self.seen else None


def _exited(p, own):
    """Whether p has exited, looking at what p and its family wrote; p once more when it has, before it is reaped."""
    try:
        exited = os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
    except (AttributeError, ChildProcessError, OSError):  # (no waitid: no last count)
        return p.poll() is not None
    own.look(own.family(p.pid))  # (its last count, when it has exited: gone once it is reaped)
    if exited is None:
        return False
    p.wait()
    return True


class _Running:
    """One file running: its process, its output file, its limit and what is said about it when it ends."""

    def __init__(self, n, f, args, limit, name, stretch, token, folder, p, log, disk, around, logs, since):
        self.__dict__.update(locals())
        del self.__dict__["self"]
        self.t, self.own = time.monotonic(), OwnBytes()
        self.deadline = self.t + limit


def _start(n, f, args, limit, python, busy, temp, run_id):
    name = " ".join([f.name, *args])
    stretch = busy()
    token = f"{run_id}-{n}"
    folder = Path(temp) / f"f{n}"  # its own temp folder in this run's (short: a socket path has a limit): what it leaves is
    # its own, whatever runs beside it
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, LEAK_MARK: token, **{k: str(folder) for k in testscratch.ENV},  # (the run's own folder:
           PORTS_ENV: port_block(testscratch.ROOT / PROJECT)}  # TEST_SCRATCH_RUN, set by testscratch; the port counter:
    # every run of this project's, so a pick beside a full run never gets the same block)
    if EXTENSION_ENV:  # its own assembled extension folder (its replaced copies beside it, in the file's folder too):
        env[EXTENSION_ENV] = str(folder / "extension")  # never one the run inherited, never the owner's
    if NETWORK_ESCAPE:  # a real-model run (every SLOW run has its arguments, the fast set none) may reach the model
        # server or a provider: the guard is lifted for it alone, whatever the shell says, never for a fast check
        env.pop(NETWORK_ESCAPE, None)
        if args:
            env[NETWORK_ESCAPE] = "1"
    if stretch > 1:
        env.update({f"{PREFIX}_TEST_SLOW": f"{max(waits.SLOW, stretch):g}", f"{PREFIX}_NO_REALTIME": "1"})
        limit = limit * stretch
    since, disk = time.time() - 1, testscratch.disk_written()
    around, logs = testscratch.snapshot(), own_logs()  # what the system temp folders and the owner's logs hold before
    # output into a file, not a pipe: a process it started can't keep the run waiting by holding it open; unbuffered,
    # so what it printed before being stopped is kept
    log = tempfile.TemporaryFile("w+")
    p = subprocess.Popen([python, "-u", str(f), *args], cwd=f.parent, stdout=log, stderr=subprocess.STDOUT,
                         text=True, start_new_session=True, preexec_fn=_yield if hasattr(os, "nice") else None, env=env)
    return _Running(n, f, args, limit, name, stretch, token, folder, p, log, disk, around, logs, since)


def _finish(r, state, out, written, background, own_written, side_by_side):
    """What a file left, said and charged to it: its result."""
    with r.log as log:
        log.seek(0)
        output = log.read() + (f"\nstopped after {r.limit}s" if state == "over the limit" else "")
    after = testscratch.disk_written()
    if r.disk is not None and after is not None and not side_by_side:
        written[r.name] = max(0, after - r.disk - background * (time.monotonic() - r.t))
    now = own_logs()
    changed = sorted(f for f, v in now.items() if r.logs.get(f) != v)
    gone = sorted(set(r.logs) - set(now))  # (taken away: said with the extension's guard below)
    if changed:  # said with the file it changed during, never a failure: the owner's app and Chrome write there too
        out(f"{'':>15s}  the owner's own files changed while {r.name} ran{' (others beside it)' if side_by_side else ''}: "
            f"{', '.join(changed)}")
    appeared, _ = testscratch.leaks(r.around, REPORT_PREFIXES)
    if appeared:  # said with the file it appeared during, never a failure (another program may have made it)
        out(f"{'':>15s}  new in the system temp folders while {r.name} ran{' (others beside it)' if side_by_side else ''}: "
            f"{', '.join(appeared[:5])}"
            + (f" and {len(appeared) - 5} more" if len(appeared) > 5 else ""))
    left = left_running(r.token, r.since, r.folder)
    r.own.look(left)  # (what it left running counts too, read before it is stopped)
    if r.own.total() is not None:
        own_written[r.name] = r.own.total()
    if left:  # a leak is a bug: the file fails (unless it already did), and what it left is stopped
        n_left = len(left)
        said = stop(left)
        output += (f"\nleft {n_left} process{'es' if n_left > 1 else ''} running after it ended (stopped now): "
                   + "; ".join(said))
        state = "failed" if state == "ok" else state
    rebuilt = [f for f in sorted(set(changed) | set(gone)) if f.split("/", 2)[1:2] in (["extension"], [".old"])
               and f.startswith("Application Support/")] if EXTENSION_ENV else []  # written, made or taken away
    if rebuilt:  # the owner's own Chrome extension (or its replaced copies) written: a check's plugin host built it in
        # the owner's folder, not its scratch one (the check's scratch.py sets EXTENSION_ENV). Fails the file; the owner's app
        # writes there too, but only when a plugin is approved, switched or changed during the run
        output += (f"\nwrote the owner's own Chrome extension folder{' (or a file beside it did)' if side_by_side else ''}"
                   f" ({', '.join(rebuilt[:3])}{' …' if len(rebuilt) > 3 else ''}): a plugin host must assemble into the"
                   f" check's scratch folder (scratch.py), never {OWN['Application Support'] / 'extension'}")
        state = "failed" if state == "ok" else state
    tail = output[-2000:] + "".join("\n" + line for line in output[:-2000].splitlines() if line.startswith(waits.SKIPPED_REALTIME))
    took = time.monotonic() - r.t
    counts = ([f"{written[r.name] / 1e6:,.0f} MB written"] if r.name in written else []) \
        + ([f"{own_written[r.name] / 1e6:,.0f} MB by its own processes"] if r.name in own_written else [])
    out(f"{state:>15s}  {took:6.1f}s  {r.name}" + (f"  (busy machine: waits and limit x{r.stretch:g}, real-time checks skipped)"
                                                   if r.stretch > 1 else "")
        + (f"  [{', '.join(counts)}]" if counts else ""))
    if state != "ok":
        out("    " + tail.strip().replace("\n", "\n    "))
    return (r.name, took, state, tail)


def _run_files(runs, python, out, busy, temp, run_id, results, written, background, own_written=None, workers=1):
    own_written = {} if own_written is None else own_written
    side_by_side = workers > 1
    together, lonely = [], []
    for n, (f, args, limit) in enumerate(runs):
        lacking = missing(f)
        if lacking:
            name = " ".join([f.name, *args])
            state = "other system" if set(lacking) & SYSTEMS else "skipped"  # not this system: no tool can change that
            results.append((n, (name, 0.0, state, "needs " + ", ".join(lacking))))
            out(f"{state:>15s}  {0:6.1f}s  {name}  (needs {', '.join(lacking)})")
            continue
        (lonely if side_by_side and alone(f, args) else together).append((n, f, args, limit))
    dial = Dial() if side_by_side else None
    busy = busy or busy_factor
    if side_by_side:  # judged once, before any file of the run adds to the load (the load average lags a minute, and
        once = busy()  # later it is mostly the run's own, its alone files' turn included)
        busy = lambda: once
    running = {}
    try:
        for queue, width in ((together, workers), (lonely, 1)):
            while queue or running:
                for n, r in list(running.items()):
                    if _exited(r.p, r.own):
                        state = "ok" if r.p.returncode == 0 else "failed"
                    elif time.monotonic() > r.deadline:
                        try:
                            family = psutil.Process(r.p.pid).children(recursive=True)
                        except psutil.Error:
                            family = []
                        r.own.look(r.own.family(r.p.pid))
                        _kill(r.p, family)
                        state = "over the limit"
                    else:
                        continue
                    del running[n]
                    results.append((n, _finish(r, state, out, written, background, own_written, side_by_side)))
                if dial and queue and dial.heat() >= THERMAL_CRITICAL:  # too hot to go on: what is left isn't run
                    for n, f, args, _ in queue:
                        results.append((n, (" ".join([f.name, *args]), 0.0, "not run", "the machine is too hot (critical)")))
                    out(f"{'not run':>15s}  the machine is too hot (critical): {len(queue)} files not started, those "
                        "running finish")
                    queue.clear()
                if queue and (not running or (len(running) < width and _room(dial, running))):  # one start per look
                    n, f, args, limit = queue.pop(0)  # at the machine: what a file starting now takes shows before the next
                    running[n] = _start(n, f, args, limit, python, busy, temp, run_id)
                if running:
                    time.sleep(0.25)
    finally:  # stopped (a signal, an error): what still runs is stopped with everything it started
        for r in running.values():
            try:
                family = psutil.Process(r.p.pid).children(recursive=True)
            except psutil.Error:
                family = []
            _kill(r.p, family)
            r.log.close()


def _room(dial, running):
    """Whether one more file may start beside those running: the machine not too warm, its CPUs not near full, and the
    running files' memory inside the dial's budget."""
    if dial is None:
        return True
    if dial.heat() >= THERMAL_SERIOUS or dial.cpu() >= CPU_ROOM:
        return False
    pids = [proc.pid for r in running.values() for proc in r.own.family(r.p.pid)]
    total = dial.footprint(pids)
    budget = dial.budget(total)
    return budget is None or total < budget


def realtime_skips(results):
    """How many real-time checks the files skipped (waits.realtime): said in the summary, never a failure."""
    return sum(t.count(waits.SKIPPED_REALTIME) for _, _, _, t in results)


def is_strict(argv, environ=None):
    """A strict run: --strict, or CI set."""
    return "--strict" in argv or bool((os.environ if environ is None else environ).get("CI"))


def export_strict(strict):
    """Tell every file the run starts whether it is strict (STRICT_ENV): set for a strict run, never left over from another."""
    if strict:
        os.environ[STRICT_ENV] = "1"
    else:
        os.environ.pop(STRICT_ENV, None)


def fails(results, strict=False):
    """The run fails: a file failed or ran over, or (strict) one was skipped for a missing tool."""
    return any(r[2] not in ("ok", "skipped", "other system") or (strict and r[2] == "skipped") for r in results)


def fast_limit():
    """Each fast file's time limit: FAST_LIMIT_S, times <PREFIX>_TEST_SLOW on a slow machine."""
    return FAST_LIMIT_S * waits.SLOW


def _stopped(signum, frame):
    """SIGTERM (timeout, a shutdown): end the run as an exit, so the file it was running is still stopped."""
    sys.exit(128 + signum)


def own_logs():
    """{its folder's label/its path in it: (size, mtime)} for the files in the owner's real app folders (OWN)."""
    out = {}
    for label, folder in OWN.items():
        if folder.is_dir():
            for f in folder.rglob("*"):
                try:
                    if not f.is_file():  # (a folder's own time changes with what is in it: its files are said)
                        continue
                    st = f.stat()
                    out[f"{label}/{f.relative_to(folder)}"] = (st.st_size, st.st_mtime)
                except (OSError, ValueError):
                    pass
    return out


def leak_check(before, out=print):
    """What the run left outside its folder under the project's own temp names (fails it), and how many Chrome app copies a
    Chrome that didn't close left (said, nought too). -> whether anything leaked."""
    leaked, clones = testscratch.leaks(before, LEAK_PREFIXES)
    for n in leaked:
        out(f"LEAKED outside the run's folder: {n}")
    out(f"Chrome copies of itself this run left (code_sign_clone: a Chrome stopped by a signal, not closed): {clones}")
    return bool(leaked)


def scratch_size(root=None):
    """Bytes on disk in this project's scratch folder (every run in it, finished or not; a cloned Chrome profile
    counted in full, though it shares its blocks); None when it isn't there. root: another folder (a check's run)."""
    root = Path(root) if root else testscratch.ROOT / PROJECT
    if not root.is_dir():
        return None
    total = 0
    for folder, _, files in os.walk(root):
        for f in files:
            try:
                total += os.lstat(os.path.join(folder, f)).st_blocks * 512  # on disk (a sparse fake: a block)
            except OSError:
                pass
    return total


def ranking(written, most=20):
    """The files by bytes written, the most first, at most `most` of them: one line each."""
    return [f"  {n / 1e6:9,.0f} MB  {name}" for name, n in sorted(written.items(), key=lambda kv: -kv[1])[:most]]


BACKGROUND_S = 5  # how long a full run looks at the machine's own writes before it starts


def background_rate(seconds=None):
    """What the machine writes with no file of ours running, bytes a second (macOS), over a few seconds; None elsewhere."""
    seconds = seconds or BACKGROUND_S
    first = testscratch.disk_written()
    if first is None:
        return None
    time.sleep(seconds)
    after = testscratch.disk_written()
    return None if after is None else (after - first) / seconds


def module_of(path):
    """The dotted module a changed Python file is (SOURCE/pkg/sub/app.py -> "pkg.sub.app"), or None."""
    if not (path.startswith(SOURCE) and path.endswith(".py")):
        return None
    name = path[len(SOURCE):-len(".py")].replace("/", ".")
    return name[:-len(".__init__")] if name.endswith(".__init__") else name


def kit_users(graph, folder=None):
    """{module: the check files that reach it through a helper module (*_kit.py) they import, a helper's own helpers
    too}. The picker reads what a check imports itself; most checks reach the app through a helper."""
    import ast
    folder = HERE if folder is None else folder
    kits = {f.stem: f for f in Path(folder).glob("*_kit.py")}

    def kits_named(f):
        tree = ast.parse(f.read_text(errors="replace"))
        names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and not n.level}
        return names & set(kits)

    uses = {k: kits_named(f) for k, f in kits.items()}

    def closure(start):
        seen, todo = set(), list(start)
        while todo:
            k = todo.pop()
            if k not in seen:
                seen.add(k)
                todo += uses[k]
        return seen

    users = {}
    for f in Path(folder).glob("test_*.py"):
        for k in closure(kits_named(f)):
            for module in graph.get(f"tests.{k}", ()):
                users.setdefault(module, set()).add(f.name)
    return users


def changed_pick(changed, select, browser_checks=(), through_kits=None, always=()):
    """The test files a change reaches: (file names, why), or (None, why) when the whole fast set must run. `select` is
    the picker's, asked about one changed file at a time, so a file it can't place is named; every
    pick also runs `always` (the guards: harness_settings.ALWAYS). A
    Python module by the checks that import it or name it in a string (a package's __main__.py also by those that
    name the package: `-m <package>`), any other file by the
    checks that name it. The picker reads no JavaScript, so a changed file of the extension (browser/) or the pages
    (frontend/) also runs every check that drives them (`browser_checks`: the files that say `# needs: ... chrome`), and a changed module every check
    whose helper modules import it (`through_kits`, from kit_users)."""
    if not changed:
        return [], "nothing changed"
    picked = {}
    for path in changed:
        asked = [path]
        if path.endswith("/__main__.py"):  # what `-m <package>` runs: the checks that name the package run it
            asked.append(path[:-len("__main__.py")] + "__init__.py")
        reached = []
        for one in asked:
            selection = select([one])
            if selection.everything_because:
                return None, selection.everything_because
            reached += [Path(test).name for test in selection.test_files]
        if path.startswith(("browser/", "frontend/")) and not path.endswith(".md"):
            reached += list(browser_checks)
        reached += sorted((through_kits or {}).get(module_of(path), ()))
        if not reached:
            return None, f"{path} changed, and the picker places it under no test"
        for name in reached:
            picked.setdefault(name, path)
    for name in always if picked else ():  # the guards every pick runs (harness_settings.ALWAYS), however it was reached
        picked.setdefault(name, "always")
    return sorted(picked), f"{len(picked)} test files for {len(changed)} changed files"


def browser_checks(folder=None):
    """The check files that drive the extension in Chrome (`# needs: ... chrome`)."""
    return sorted(f.name for f in Path(HERE if folder is None else folder).glob("test_*.py")
                  if (m := NEEDS.search(f.read_text(errors="replace"))) and "chrome" in m.group(1).replace(" ", "").split(","))


def wrong_python(executable=None, prefix=None):
    """True when this run must be refused: not the one interpreter harness_settings names. The kit's check compares
    the interpreters' real files, and a venv's python is a link to its base Python, so any venv on the same base (or
    the base itself) would pass it: the venv (sys.prefix) must be the one interpreter's too. <PREFIX>_PYTHON_ANY=1 lets a
    deliberate other one go; with no such interpreter on this machine there is nothing to compare."""
    if interpreter_guard is None:
        return False
    canonical = interpreter_guard.canonical_python(HERE)
    if canonical is None or os.environ.get(interpreter_guard.ESCAPE_HATCH):
        return False
    executable, prefix = executable or sys.executable, prefix or sys.prefix
    source = interpreter_guard.stands_for(executable)
    if source != executable:  # the run's own copy (testscratch.run_named): judged as the interpreter it was started
        executable, prefix = source, Path(source).parent.parent  # from, its venv included
    return (interpreter_guard.wrong_interpreter(executable, canonical)
            or Path(prefix).resolve() != canonical.parent.parent.resolve())


def needs_gate(names):
    """A full run (no files named) holds the machine's one test slot; a pick of files doesn't."""
    return not names


def main(argv=None):
    _configured()
    argv = sys.argv[1:] if argv is None else argv
    unknown = [a for a in argv if a.startswith("-") and a not in ("--all", "--strict", "--changed", "--serial")
               and not a.startswith("--base=")]
    if unknown:
        raise SystemExit(f"unknown option: {' '.join(unknown)} "
                         "(run.py [--all] [--strict] [--serial] [--changed [--base=REF]] [test files])")
    if wrong_python():
        canonical = interpreter_guard.canonical_python(HERE)
        print(interpreter_guard.refusal_message(sys.executable, canonical), file=sys.stderr)
        return 2
    if psutil is None:
        raise SystemExit("run.py needs psutil (pip install psutil)")
    # this run again, once, from a copy of its Python named <project>-tests (the same process: it returns when this one is
    # that copy already, or no copy can be made): after the interpreter check (the copy is the one interpreter's),
    # before the slot is taken (a restart would give it up) and before anything said or done that mustn't happen twice
    testscratch.run_named(PROJECT)
    dropped = environment.scrub() if environment else []  # before any check starts: each inherits the cleaned one
    if dropped:
        print(f"left out of the checks' environment (secret-looking): {', '.join(dropped)}")
    if NETWORK_ESCAPE and os.environ.get(NETWORK_ESCAPE) == "1" and SLOW:  # (the guard's own test: exactly 1)
        print(f"{NETWORK_ESCAPE} is set: only the real-model runs (--all) reach past this machine; "
              "every other check stays behind the network guard")
    if any(a.startswith("--base=") for a in argv) and "--changed" not in argv:
        raise SystemExit("--base= goes with --changed (run.py --changed --base=REF)")
    every = "--all" in argv
    strict = is_strict(argv)
    export_strict(strict)  # (its files read it: they are started with this process's environment)
    names = [a for a in argv if not a.startswith("-")]
    # side by side, one file per CPU (the owner's standard, 2026-12-13); one at a time with --serial, or for files
    # named (a narrow run: debugging)
    width = 1 if "--serial" in argv or names else workers(checks_run=a_checks_run())
    # (for the runner's own checks: another folder of check files, another slot file)
    folder = Path(_env("TESTS_FOLDER") or HERE)
    if "--changed" in argv:
        if names:
            raise SystemExit("--changed picks the files itself: name none with it (a base is --base=REF, one word)")
        if interpreter_guard is None:
            raise SystemExit("--changed needs an optional test kit's harness (harness/ beside run.py), "
                             "which this copy leaves out")
        from harness import impact  # (its import reads every source module: only when asked)
        if impact.missing_always():
            raise SystemExit(f"--changed: an always-run check is gone: {', '.join(impact.missing_always())} "
                             "(harness_settings.ALWAYS)")
        base = next((a.split("=", 1)[1] for a in argv if a.startswith("--base=")), None) or impact.default_base()
        modules = impact._source_files()
        graph = impact.import_graph(modules)  # read once: each changed file is asked about on its own
        try:
            changed = impact.changed_files(base)
        except subprocess.CalledProcessError as e:
            said = (e.stderr or "").strip().splitlines()  # git's own last word: an unknown ref, not a repository...
            raise SystemExit(f"--changed: git couldn't compare with {base!r} (--base=REF: a branch, tag or commit)"
                             + (f": {said[-1]}" if said else ""))
        except FileNotFoundError:
            raise SystemExit("--changed needs git on PATH")
        except ValueError:  # (the kit reads one merge base: git gave several, a criss-cross history)
            raise SystemExit(f"--changed: git found more than one merge base with {base!r}; name a commit with --base=")
        picked, why = changed_pick(changed, lambda c: impact.select(c, modules, graph), browser_checks(folder),
                                   kit_users(graph, folder), [Path(f).name for f in harness_settings.ALWAYS])
        print(f"--changed since {base}: {why}" + ("; the whole fast set runs" if picked is None else ""))
        names = [n for n in picked or [] if every or n not in SLOW_ONLY]
        dropped = [n for n in picked or [] if n not in names]
        if dropped:  # files with nothing to check without the real models
            print(f"left out of this pick, real-model files only: {', '.join(dropped)} (--changed --all runs them)")
        if picked is not None and not names:
            return 0
    # what this run tests: the arguments, the files' folder (one outside the repo gives no key: a change there would go
    picked = names if "--changed" in argv else []  # unseen), --changed's pick, and the settings the real-model runs read

    def tested():
        configs = _settings_read(plan(folder, every=every, names=names))
        return None if configs is None else [*argv, str(folder), *picked, *configs]
    key = _green_key(tested())
    seen = key and testscratch.green_before(PROJECT, key)  # the sentence to say, or None (with TEST_AGAIN=1 always)
    if seen:  # it passed on exactly this state: said before any slot is taken or a file started
        print(seen, file=sys.stderr)
        return 75  # never 0: a loop looking for a flaky test must not read "not run" as "passed"
    nested = a_checks_run()  # (its own slot file and scratch folder only: one left set in a shell never moves a real run's)
    slot = _env("TEST_GATE") if nested else None
    walk = _env("SCRATCH_WALK") if nested else None
    budget = float(_env("WRITE_BUDGET_GB")) if nested and _env("WRITE_BUDGET_GB") else WRITE_BUDGET_GB
    if nested and _env("BACKGROUND_S"):  # (a check's run: a shorter look at the machine's own rate)
        global BACKGROUND_S
        BACKGROUND_S = float(_env("BACKGROUND_S"))
    with testscratch.gate(PROJECT, path=slot) if needs_gate(names) else contextlib.nullcontext():
        code, passed, broke = _main(every, strict, names, folder, walk, budget, width)
    if key and broke:  # a file has now failed on this exact state too (a flaky one): an earlier pass is taken back
        testscratch.mark_green(PROJECT, key, passed=False)
    # recorded only when all of it passed, and nothing changed while it ran
    elif key and passed and _green_key(tested()) == key:
        testscratch.mark_green(PROJECT, key)
    return code


def _settings_read(runs):
    """For runs with a real model among them: a hash of each settings file SLOW names (--config FILE: outside what git
    sees, read by those runs). None when SLOW names none: the runner cannot know what they read, so such a run is neither
    refused nor recorded."""
    if not any(args for _, args, _ in runs):
        return []
    files = set()
    for _, *args in SLOW:
        files.update(value for option, value in zip(args, args[1:]) if option == "--config")
    hashes = []
    for name in sorted(files):
        try:
            digest = hashlib.sha256((HERE / name).read_bytes()).hexdigest()
        except OSError:
            digest = "missing"
        hashes.append(f"settings-sha256={digest}")
    return hashes or None


def _green_key(args):
    """The engine's key for this run's exact state; None (nothing refused, nothing recorded) where the setting is off,
    the engine has no such record, or it can't key this run."""
    if args is None or not REFUSE_REPEAT or not all(hasattr(testscratch, n) for n in ("green_key", "green_before", "mark_green")):
        return None
    return testscratch.green_key(args)


def _main(every, strict, names, tests, walk, budget, width):
    """-> (exit status, whether all of it passed with nothing skipped, whether a file failed)."""
    folder = testscratch.start_run(PROJECT)
    full = needs_gate(names)
    background = background_rate() if full else None  # (5 s: a full run's cost only; a pick's files are said whole)
    before, disk, written, own = testscratch.snapshot(), testscratch.disk_written(), {}, {}
    if width > 1:
        print(f"up to {width} files side by side (one per CPU), each started inside the memory dial's budget; "
              "--serial: one at a time")
    t = time.monotonic()
    results = run(plan(tests, every=every, names=names, fast_limit=fast_limit()), written=written,
                  background=background or 0.0, own_written=own, workers=width)
    wall = time.monotonic() - t
    bad = [r for r in results if r[2] not in ("ok", "skipped", "other system")]
    skipped = [r for r in results if r[2] == "skipped"]
    elsewhere = [r for r in results if r[2] == "other system"]
    print(f"{len(results) - len(bad) - len(skipped) - len(elsewhere)} of {len(results) - len(elsewhere)} passed in "
          f"{wall:.0f}s" + (f" ({sum(r[1] for r in results):.0f}s of its files' own time, side by side)" if width > 1 else "")
          + (f", {len(skipped)} SKIPPED for a missing tool" if skipped else "")
          + (f", {len(elsewhere)} for another system" if elsewhere else "")
          + (f", {n} real-time checks skipped ({PREFIX}_NO_REALTIME)" if (n := realtime_skips(results)) else "")
          + ("" if every or not SLOW else " (fast set; --all adds the real-model runs)"))
    leaked = leak_check(before)
    after = testscratch.disk_written()
    if disk is not None and after is not None:
        if written:
            print(f"disk written during run: {(after - disk) / 1e9:.1f} GB (whole machine); each file's"
                  + (f", less the machine's own {background / 1e6:.1f} MB/s measured before:" if background is not None
                     else " (the machine's own writes included):"))
            for line in ranking(written):
                print(line)
        else:  # side by side: the machine's writes are no one file's; each file's own processes' are
            print(f"disk written during run: {(after - disk) / 1e9:.1f} GB (whole machine); each file's own processes:")
            for line in ranking(own):
                print(line)
    copies = (folder / "chrome-copies").read_text().splitlines() if (folder / "chrome-copies").exists() else []
    print(f"Chrome profiles copied in full or not cloned (the check's own Chrome helper counts them): {len(copies)}"
          + (" (at most: side by side, other files' writes can make a clone look like a copy)" if width > 1 and copies else ""))
    for line in copies[:5]:
        print(f"  {line}")
    kept = scratch_size(walk) if full else None  # (a walk of every unswept run: a full run's cost only)
    if kept is not None:
        then = ("the next run's start removes the finished ones" if testscratch.SWEEP
                else "the sweep is off: finished runs stay until macOS clears /tmp")
        print(f"{walk or testscratch.ROOT / PROJECT} holds {kept / 1e9:.2f} GB, Chrome's clones counted in full ({then})")
    total = sum(own.values()) if own else None
    if total is not None:
        print(f"the run's own processes wrote {total / 1e9:.2f} GB (each file's process and the programs it started; "
              f"its write budget: {f'{budget:g} GB' if budget is not None and full else 'none' if full else 'full runs only'})")
    over = testscratch.over_budget(total, budget) if full else None  # (measured on a full run: a pick has none)
    if over:
        print(f"OVER BUDGET: {over}")
    if not results:  # an empty or wrong folder of tests: nothing was checked, so nothing passed
        print(f"no test file ran: none in {tests}")
    failed = fails(results, strict) or leaked or bool(over) or not results
    if failed:
        testscratch.mark_failed(folder)  # kept for a look
    clean = all(r[2] in ("ok", "other system") for r in results) and any(r[2] == "ok" for r in results) \
        and not realtime_skips(results)  # (another system's file can't run here: not a skip a re-run would mend)
    broke = any(r[2] in ("failed", "over the limit") for r in results)  # (not "not run", a leak or the budget alone)
    return (1 if failed else 0), clean and not failed, broke
