#!/usr/bin/env python3
"""Whether a model server holds its settings' lock on this machine, for the deploy: exit 0 held (a server runs), 3 not
held (none runs, or there are no settings yet), 2 can't tell (settings that can't be read, a lock that can't be
checked). Plain Python: it imports nothing of any release, so it answers the same whichever release is installed.

  python server-held.py SETTINGS.toml
"""
import fcntl, sys, tomllib
from pathlib import Path

try:
    settings = Path(sys.argv[1])
    if not settings.exists():
        sys.exit(3)  # no settings yet: no server can run on them
    status = Path(tomllib.loads(settings.read_text(encoding="utf-8"))["server"]["status_file"])
    if not status.is_absolute():  # the server reads it from its own working folder: this check can't know which
        raise ValueError(f"status_file {status} isn't an absolute path")
    lock = status.with_suffix(".lock")  # as the server's own lock_path (supervisor.py)
    if not lock.exists():
        sys.exit(3)
    with open(lock, "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared, as the server's own check: two askers never collide
        except BlockingIOError:
            sys.exit(0)
        fcntl.flock(f, fcntl.LOCK_UN)
    sys.exit(3)
except SystemExit:
    raise
except Exception as e:  # anything else: never read as "no server"
    print(f"can't tell whether a model server runs: {type(e).__name__}: {e}", file=sys.stderr)
    sys.exit(2)
