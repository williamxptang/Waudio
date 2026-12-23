#!/usr/bin/env python3
"""The Chrome native messaging helper (packaging/chrome/waudio_native.py) ends quietly when Chrome closes its end while
an answer is on its way (a broken pipe: a normal end, not a crash): exit 0, no line in its log. Any other failure is
still kept in its log (~/Library/Logs/<app>/chrome-helper.log), so a real crash is never swallowed. HOME is a scratch
folder here: the owner's own log is never touched. (The helper a test Chrome gets:
test_chrome_test_helper.py.)

  python3 backend/tests/test_chrome_helper.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, struct, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "packaging" / "chrome" / "waudio_native.py"
sys.path.insert(0, str(ROOT / "clients" / "python"))
from waudio_client import APP  # noqa: E402


def frame(msg):
    body = json.dumps(msg).encode()
    return struct.pack("=I", len(body)) + body


def run_helper(stdout):
    """The helper, one request in, its answer to `stdout`: -> (exit code, its log's lines in a scratch HOME)."""
    home = Path(tempfile.mkdtemp())
    env = {k: v for k, v in os.environ.items() if k != "WAUDIO_SOCKET"}  # (never a real app's socket)
    p = subprocess.Popen([sys.executable, str(HELPER)], stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.DEVNULL,
                         env={**env, "HOME": str(home)})
    if stdout == subprocess.PIPE:
        p.stdout.close()  # Chrome closes its end before the answer comes
    p.stdin.write(frame({"cmd": "hello"}))
    p.stdin.close()
    code = p.wait(timeout=20)
    log = home / "Library" / "Logs" / APP / "chrome-helper.log"
    return code, (log.read_text().splitlines() if log.exists() else [])


def chrome_gone_mid_answer_is_a_quiet_end():
    code, lines = run_helper(subprocess.PIPE)  # Chrome closed its end of the pipe
    assert code == 0 and not lines, (code, lines)


def any_other_failure_is_kept_in_its_log():
    unwritable = Path(tempfile.mkdtemp()) / "answer"
    unwritable.write_text("")
    with open(unwritable, "rb") as f:  # somewhere it can't write at all (a file open for reading only)
        code, lines = run_helper(f)
    assert code != 0 and lines, (code, lines)


chrome_gone_mid_answer_is_a_quiet_end()
any_other_failure_is_kept_in_its_log()
print("chrome helper checks: ok")
