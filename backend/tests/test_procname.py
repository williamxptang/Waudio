#!/usr/bin/env python3
"""A process's name in ps and top on Linux (backend/waudio/procname.py), for real: a process that names itself shows
that name in /proc (cut to the 15 bytes the kernel keeps), and the model server's front door and a model worker name
themselves waudio-server and waudio-worker when they start. Linux only: elsewhere this file is skipped, out loud.
# needs: linux

  python3 backend/tests/test_procname.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, subprocess, sys, time
from pathlib import Path
from modelserver_kit import ROOT, SCRATCH, http_engine, wait_for
from waudio import NAME

BACKEND = ROOT / "backend"


def comm(pid):
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return None


def a_process_that_names_itself_shows_that_name():
    cases = [(module, name, shown) for module in ("waudio.procname", "waudio.modelserver.procname")  # the app's, the server's
             for name, shown in (("waudio-server", "waudio-server"), ("waudio-worker-with-a-long-name", "waudio-worker-w"))]
    assert cases  # (15 bytes kept)
    for module, name, shown in cases:
        out = subprocess.run([sys.executable, "-c", f"from {module} import name_process\n"
                              f"assert name_process({name!r})\nprint(open('/proc/self/comm').read().strip())"],
                             cwd=BACKEND, capture_output=True, text=True, timeout=30)
        assert out.returncode == 0 and out.stdout.strip() == shown, (module, name, out.stdout, out.stderr)


def the_front_door_and_a_model_worker_name_themselves():
    engine = http_engine(role="llm")
    settings = SCRATCH / f"procname-{time.time_ns()}.toml"
    cmd = ", ".join(json.dumps(c) for c in engine["cmd"])
    settings.write_text(f'[server]\nstatus_file = {json.dumps(str(SCRATCH / f"procname-{time.time_ns()}" / "status.json"))}\n'
                        f'[engines.a]\nkind = "http"\ncmd = [{cmd}]\nport = {engine["port"]}\ndevice = "cpu"\nram_mib = 10\n'
                        f'start_timeout_s = 5\nautostart = false\n')
    cases = [  # (the command, the name it must show)
        ([sys.executable, "-m", "waudio.modelserver", "--config", str(settings), "run"], f"{NAME.lower()}-server"),
        ([sys.executable, "-m", "waudio.worker"], f"{NAME.lower()}-worker"),
        ([sys.executable, "-m", "waudio.modelserver.worker"], f"{NAME.lower()}-worker"),  # the server's own
    ]
    assert cases
    for cmd, shown in cases:
        p = subprocess.Popen(cmd, cwd=BACKEND, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            assert wait_for(lambda: comm(p.pid) == shown, within=10), (cmd[2], comm(p.pid))
        finally:
            p.terminate()
            p.wait(20)


a_process_that_names_itself_shows_that_name()
the_front_door_and_a_model_worker_name_themselves()
print("process name checks: ok")
