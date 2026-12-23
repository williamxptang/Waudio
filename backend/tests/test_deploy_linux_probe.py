#!/usr/bin/env python3
"""The model server deploy with a restart when its lock probe breaks (packaging/linux/deploy-linux.sh's STOP, with
server-held.py; stand-ins from deploy_kit.py): a probe that breaks before the stop stops the install with the server
untouched; one that breaks after the unit stopped starts the unit again, so the server is never left down; nothing is
swapped either way.
# needs: git

  python3 backend/tests/test_deploy_linux_probe.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, subprocess, sys, time
from deploy_kit import answers, deploy, served, setup


def up(door):
    try:
        return answers(door) == "ready"
    except OSError:
        return False


def setup_probe():
    """A deploy whose Python is a stand-in: its lock probe answers "broke" (2) as bin/probe-mode says (before: at once;
    after: from its second call, the one after the stop); everything else is the real Python."""
    tmp, bin_, app, env = setup()
    door = served(app)
    py = bin_ / "probe-python"
    py.write_text('#!/bin/bash\nB=$(dirname "$0")\ncase "$1" in *server-held-*.py)\n'
                  '  n=$(( $(cat "$B/probe-count" 2>/dev/null || echo 0) + 1 )); echo $n > "$B/probe-count"\n'
                  '  m=$(cat "$B/probe-mode" 2>/dev/null)\n'
                  '  if [ "$m" = before ] || { [ "$m" = after ] && [ $n -ge 2 ]; }; then exit 2; fi;;\nesac\n'
                  f'exec {sys.executable!r} "$@"\n')
    py.chmod(0o755)
    env = {**env, "DEPLOY_PYTHON": str(py)}
    assert deploy(env).returncode == 0 and answers(door) == "ready"  # a server runs
    return tmp, bin_, app, env, door


def a_probe_that_breaks_never_leaves_the_server_down():
    cases = [  # (when it breaks, the server's pid stays the same)
        ("before", True),  # nothing stopped at all
        ("after", False),  # stopped, then the unit started again
    ]
    assert cases
    for when, same in cases:
        tmp, bin_, app, env, door = setup_probe()
        pid, version = json.load(open(app / "status.json"))["server"]["pid"], (app / "code" / "VERSION").read_text()
        (bin_ / "probe-mode").write_text(when)
        (bin_ / "probe-count").write_text("0")
        r = deploy(env)
        assert r.returncode == 6 and "can't tell" in (app / "deploy.log").read_text(), (when, r.stdout + r.stderr)
        deadline = time.monotonic() + 15  # started again: it answers once it is up
        while time.monotonic() < deadline and not up(door):
            time.sleep(0.2)
        assert up(door), (when, "the server answers")
        assert (json.load(open(app / "status.json"))["server"]["pid"] == pid) == same, when
        assert (app / "code" / "VERSION").read_text() == version, (when, "nothing swapped")
        subprocess.run([str(bin_ / "systemctl"), "stop", "waudio-server"], timeout=20)


a_probe_that_breaks_never_leaves_the_server_down()
print("deploy server probe checks: ok")
