"""Chromium browsers on macOS (the contract is in __init__.py). Standard library only."""
import os, subprocess
from pathlib import Path

BUNDLES = {
    "chrome": "Google Chrome.app", "edge": "Microsoft Edge.app", "brave": "Brave Browser.app",
    "opera": "Opera.app", "vivaldi": "Vivaldi.app", "arc": "Arc.app", "chromium": "Chromium.app",
}
FOLDERS = {
    "chrome": "Google/Chrome", "edge": "Microsoft Edge", "brave": "BraveSoftware/Brave-Browser",
    "opera": "com.operasoftware.Opera", "vivaldi": "Vivaldi", "arc": "Arc/User Data", "chromium": "Chromium",
}


def _home():
    return Path(os.environ.get("HOME") or Path.home())


def home():
    return _home()


def peer_pid(conn):
    """The process at the other end of a local (unix) socket, or None."""
    try:
        return conn.getsockopt(0, 2) or None  # SOL_LOCAL, LOCAL_PEERPID
    except OSError:
        return None


def browser_of(pid, run=subprocess.run):
    """The app that started process pid ("Google Chrome.app": a browser starts its native helper itself), or None."""
    try:
        ask = lambda what, p: run(["ps", "-o", f"{what}=", "-p", str(int(p))], capture_output=True, text=True,  # noqa: E731
                                  timeout=5).stdout.strip()
        exe = ask("comm", int(ask("ppid", pid)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return next((part for part in Path(exe).parts if part.endswith(".app")), None)


def app_dirs():
    return [Path("/Applications"), _home() / "Applications"]


def data_root():
    return _home() / "Library" / "Application Support"


def open_extensions(app, run):
    run(["open", "-a", str(app), "chrome://extensions"], check=False)


def reveal(path, run):
    run(["open", "-R", str(path)], check=False)


def copy_text(text, run):
    run(["pbcopy"], input=str(text).encode(), check=False)
