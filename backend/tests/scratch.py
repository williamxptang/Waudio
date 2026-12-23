"""Every check file's first import: a check run on its own (`python test_x.py`, no runner) keeps its temp files in a
test run's folder too (testscratch: /tmp/ts/waudio/<run>), never in the system temp folder; inside a run (run.py, or a
run that started this file) the run's folder is already set. A single file takes no test slot. And whatever the check
runs sends what it sends to the Trash to the run's own Trash folder (a stand-in `trash` first on PATH), never the
owner's.
Every check also runs behind the test kit's network guard (harness/network_guard.py, set up by harness_settings.py): a call
to another machine raises NetworkRefused (an OSError), this machine's own addresses stay open. A check that swallowed
such a call still fails, at its end (`swallowed_calls`). WAUDIO_ALLOW_NETWORK=1 lifts the guard for a deliberate
live run (run.py --all sets it for the real-model runs); a check that makes a refused call on purpose, to see it
refused, calls network_guard.clear_attempts() once it has."""
import atexit
import os
import sys

import testscratch
from project import PROJECT  # noqa: F401 (scratch.PROJECT, as checks use it)

try:  # the harness's facts first, before any of its modules is imported
    import harness_settings  # noqa: F401
    from harness import network_guard
except ModuleNotFoundError as missing:  # only the public copy leaves the harness out (publish/export.py); here
    if missing.name not in ("harness", "harness_settings"):  # (here test_testkit_pin.py fails on a harness file gone,
        raise  # and test_scratch_network.py when the guard is off)
    network_guard = None


def swallowed_calls():
    """At the check's end: calls to other machines it made and caught fail it. os._exit, since an exit code set from an
    atexit handler any other way is ignored; registered before the scratch run starts, so it runs after every other
    handler (atexit runs the last registered first)."""
    attempts = network_guard.attempts_made()
    if attempts:
        print(f"FAIL: this check reached past this machine ({', '.join(attempts)}) and carried on; stub the network "
              f"call, or set {network_guard.ESCAPE_VARIABLE}=1 for a deliberate live run", file=sys.stderr, flush=True)
        sys.stdout.flush()
        os._exit(1)


def _uncaught(kind, value, trace, _shown=sys.excepthook):
    """A check that ended on an uncaught error (a refused call among them) has already failed and said why."""
    network_guard.clear_attempts()
    _shown(kind, value, trace)


if network_guard is not None and network_guard.install():
    atexit.register(swallowed_calls)
    sys.excepthook = _uncaught

if not os.environ.get("TEST_SCRATCH_RUN"):
    testscratch.start_run(PROJECT)

EXTENSION_ENV = "WAUDIO_EXTENSION_DIR"  # (waudio.browsers.EXTENSION_DIR; test_browsers.py keeps them alike) where the
# app assembles its Chrome extension: a folder of this check's own (the processes it starts share it), never the owner's
# real one under Application Support, which a plugin host started by a check would rebuild. One the runner gave (run.py:
# the file's own folder) is kept; any other inherited one (a shell's, a parent run's) is replaced


def _own_extension():
    import tempfile
    from pathlib import Path
    given = os.environ.get(EXTENSION_ENV)
    run = os.environ.get("TEST_SCRATCH_RUN")
    if given and run and Path(os.path.realpath(given)).is_relative_to(os.path.realpath(run)):
        return given
    return os.path.join(tempfile.mkdtemp(prefix="extension-"), "extension")


os.environ[EXTENSION_ENV] = _own_extension()


PORTS_ENV = "WAUDIO_TEST_PORTS"  # the file's own block of ports in a run ("first-last"), given by run.py


def free_port():
    """A port nothing listens on, for a server a check starts later. In a run: the next one of this file's own block
    (run.py gives each file one, below the ports the system gives outgoing connections), so a port picked now is still
    free when its server binds it, whatever runs beside it; the file's processes share the block's next port (a file in
    the run's folder, under a lock). Outside a run: any the system gives."""
    import fcntl, socket, tempfile
    block = os.environ.get(PORTS_ENV)
    if block:
        first, last = map(int, block.split("-"))
        run = os.environ.get("TEST_SCRATCH_RUN") or os.environ.get("TMPDIR") or tempfile.gettempdir()
        with open(os.path.join(run, f".ports-{first}"), "a+") as f:  # (the block's next port, in the run's folder)
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            start = int(f.read().strip() or first)
            size = last - first + 1
            for i in range(size):  # (the whole block once round, from where it was: a port in use is passed over)
                port = first + (start - first + i) % size
                with socket.socket() as s:
                    try:
                        s.bind(("127.0.0.1", port))
                    except OSError:
                        continue
                f.seek(0)
                f.truncate()
                f.write(str(port + 1 if port < last else first))
                return port
    with socket.socket() as s:  # (outside a run, or every port of the block in use)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sized(path, head, size):
    """A fake model file of `size` bytes: `head` (what a reader looks at: a header, a few bytes), then zeros the disk
    never writes (a sparse file: the same size to stat and the same zeros to read, without the megabytes written)."""
    with open(path, "wb") as f:
        f.write(head)
        f.truncate(size)


def stand_in_trash():
    """A `trash` that moves what it is given into this run's own folder (its Trash), first on PATH: code a check runs
    that sends something to the Trash never fills the owner's. -> the environment to run that code with."""
    from pathlib import Path
    run = Path(os.environ["TEST_SCRATCH_RUN"])
    bin_, kept = run / "stand-in-bin", run / "Trash"
    bin_.mkdir(exist_ok=True)
    kept.mkdir(exist_ok=True)
    trash, gio = bin_ / "trash", bin_ / "gio"
    sh = lambda s: '"' + "".join("\\" + c if c in '\\"$`' else c for c in s) + '"'  # a double-quoted shell word
    roots = " | ".join(sh(os.path.realpath(r).rstrip("/") + "/") + "*"  # (as `pwd -P` gives them: /private/tmp on macOS)
                       for r in sorted({str(testscratch.ROOT / PROJECT), os.environ.get("TEST_SCRATCH_ORIG_TMPDIR") or "/nonexistent"}))
    if not trash.exists():  # only a test's own files (in this project's scratch or the system temp folder): anything else
        # (an owner's file a check pointed product code at) is refused, so it stays where it is; mktemp: never two alike
        trash.write_text('#!/bin/sh\nfor f in "$@"; do\n  case "$(cd "$(dirname "$f")" 2>/dev/null && pwd -P)/" in\n'
                         f'    {roots}) ;;\n'
                         '    *) echo "stand-in trash: not a test\'s own file, left where it is: $f" >&2; exit 1 ;;\n  esac\n'
                         f'  to=$(mktemp -d "{kept}/$(basename "$f").XXXXXX") && mv "$f" "$to/" || exit 1\ndone\n')
        trash.chmod(0o755)
    if not gio.exists():  # `gio trash` (tried first on Linux, and where Homebrew's glib is): the same stand-in
        real = next((str(Path(d) / "gio") for d in os.environ.get("PATH", "").split(":")
                     if d and d != str(bin_) and (Path(d) / "gio").is_file()), "")
        gio.write_text(f'#!/bin/sh\nif [ "$1" = trash ]; then shift; exec "{trash}" "$@"; fi\n'
                       + (f'exec "{real}" "$@"\n' if real else 'echo "gio: not on this machine" >&2; exit 1\n'))
        gio.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


# everything a check runs that sends something to the Trash (the app, its installers, chrome.mjs, build scripts: all
# through the `trash` command) sends it to the run's own Trash folder instead, never the owner's
os.environ["PATH"] = stand_in_trash()["PATH"] if "stand-in-bin" not in os.environ.get("PATH", "") else os.environ["PATH"]
