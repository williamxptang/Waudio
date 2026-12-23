#!/usr/bin/env python3
"""The Chrome helper as a test Chrome gets it (browser/tools/native-host.mjs): the reader checks' Chrome runs with the
owner's real HOME, so the helper it starts is given a HOME inside the test's profile, and its crash log lands there,
never in the owner's ~/Library/Logs. Every registration of a helper in browser/tools goes through native-host.mjs.

  python3 backend/tests/test_chrome_test_helper.py
"""
# needs: node
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, re, struct, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "browser" / "tools"
sys.path.insert(0, str(ROOT / "clients" / "python"))
from waudio_client import APP  # noqa: E402


def frame(msg):
    body = json.dumps(msg).encode()
    return struct.pack("=I", len(body)) + body


def a_test_chromes_helper_keeps_its_log_in_the_tests_profile():
    """What a test Chrome is given (registered in its profile, as the reader checks do) runs the helper with a HOME in
    that profile: a failure's log lands there, with the real HOME in its environment as Chrome passes it on."""
    profile = Path(tempfile.mkdtemp())
    mod = (ROOT / "browser" / "tools" / "native-host.mjs").as_uri()
    out = subprocess.run(["node", "-e", f"const m = await import({json.dumps(mod)}); m.copyHelper({json.dumps(str(profile))}, "
                          f"{json.dumps(str(ROOT))}); console.log(m.registerHelper({json.dumps(str(profile))}, 'com.test.read', 'x'))",
                          "--input-type=module"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    path = json.loads(Path(out.stdout.strip()).read_text())["path"]
    real_home = Path(tempfile.mkdtemp())  # standing in for the owner's HOME, as the test Chrome passes it on
    unwritable = Path(tempfile.mkdtemp()) / "answer"
    unwritable.write_text("")
    env = {k: v for k, v in os.environ.items() if k != "WAUDIO_SOCKET"}
    with open(unwritable, "rb") as f:  # a failure that is kept in its log
        p = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=f, stderr=subprocess.DEVNULL, env={**env, "HOME": str(real_home)})
        p.stdin.write(frame({"cmd": "hello"}))
        p.stdin.close()
        assert p.wait(timeout=20) != 0
    kept = profile / "home" / "Library" / "Logs" / APP / "chrome-helper.log"
    assert kept.exists() and not (real_home / "Library").exists(), (kept.exists(), list(real_home.rglob("*")))


def every_test_chromes_helper_is_registered_through_native_host_mjs():
    """A tool that registers a helper for its Chrome (writes NativeMessagingHosts) does it through native-host.mjs,
    never on its own (an own registration would run the helper with the owner's real HOME again)."""
    tools = sorted(TOOLS.glob("*.mjs"))
    assert tools
    code = {f.name: re.sub(r"/\*.*?\*/|(?<![:'\"`])//[^\n]*", "", f.read_text(), flags=re.S) for f in tools}  # comments out
    own = [n for n, c in code.items() if n != "native-host.mjs" and "NativeMessagingHosts" in c]
    assert not own, f"registers a helper itself, not through native-host.mjs: {own}"
    assert "registerHelper(" in code["reader-test.mjs"] and "copyHelper(" in code["reader-test.mjs"], "the reader checks use it"


a_test_chromes_helper_keeps_its_log_in_the_tests_profile()
every_test_chromes_helper_is_registered_through_native_host_mjs()
print("test chrome helper checks: ok")
