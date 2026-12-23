"""Shared by the model server deploy's checks (test_deploy_linux.py, the restart checks, test_deploy_linux_probe.py):
a stand-in model server (a fake `ssh` that runs the remote commands in a scratch folder here whose path has spaces, stand-in
sudo, systemctl, sha256sum, pip and Trash), deploy() and git(), and served(): settings with one stand-in engine and a
front door, so a deploy with a restart runs a real model server here."""
import json, os, signal, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "packaging" / "linux" / "deploy-linux.sh"


def setup():
    tmp = Path(tempfile.mkdtemp(prefix="deploy-server-"))
    bin_ = tmp / "bin"
    bin_.mkdir()
    (tmp / "Trash").mkdir()
    trash = tmp / "fake_trash.py"
    trash.write_text("import shutil, sys, time\nfrom pathlib import Path\n"
                     f"p = Path(sys.argv[1]); shutil.move(str(p), str(Path({str(tmp)!r}) / 'Trash' / f'{{p.name}}.{{time.time_ns()}}'))\n")
    # ssh [-o X]... HOST COMMAND...: the command runs here, as a remote shell would run it (its words joined)
    # (-n: no input; while bin/drop exists, the installer's call is "lost": the connection drops, exit 255, the
    # installer itself never knows)
    (bin_ / "ssh").write_text("#!/bin/bash\nwhile [ \"$1\" = -o ] || [ \"$1\" = -n ]; do [ \"$1\" = -n ] && shift || shift 2; done\nshift\n"
                              f"export TRASH={sys.executable!r}' '{str(trash)!r}\n"
                              f"export UNIT_DIR={str(tmp / 'units')!r}\n"
                              f"export PIP={sys.executable!r}' '{str(tmp / 'fake_pip.py')!r}\n"
                              # a dropped connection: the install goes on by itself there, its output gone
                              'case "$*" in *install-release-*--tar*) if [ -e "$(dirname "$0")/drop" ]; then'
                              ' ( bash -c "$*" </dev/null >/dev/null 2>&1 & ); exit 255; fi;; esac\n'
                              "exec bash -c \"$*\"\n")
    (bin_ / "sha256sum").write_text("#!/bin/bash\nif [ -e \"$(dirname \"$0\")/damage\" ]; then echo 0000 \"$1\"; exit 0; fi\n"
                                   "exec shasum -a 256 \"$@\"\n")
    # systemd, stood in: systemctl start NAME runs that installed service file's ExecStart (in its WorkingDirectory) in
    # the background (pid in bin/unit.pid; no such file: it fails); is-active / stop act on that pid (or, while
    # bin/running exists, say it is active); is-active old-llm says yes while bin/oldllm exists; enable / disable keep
    # each name's own mark (bin/enabled.NAME) and, with daemon-reload, are written down; disable fails, as systemd's
    # does, for a name with no service file, and for every name while bin/disable-fails exists
    (tmp / "units").mkdir()
    (bin_ / "sudo").write_text('#!/bin/bash\n[ "$1" = -n ] && shift\nexec "$@"\n')
    (bin_ / "systemctl").write_text(
        '#!/bin/bash\nB=$(dirname "$0")\nP=$(cat "$B/unit.pid" 2>/dev/null)\nN="${@: -1}"; N=${N%.service}\nU="$UNIT_DIR/$N.service"\n'
        'case "$1" in\n'
        '  is-active) if [ "${@: -1}" = old-llm ]; then [ -e "$B/oldllm" ];'
        ' else [ -e "$B/running" ] || { [ -n "$P" ] && kill -0 "$P" 2>/dev/null; }; fi;;\n'
        '  start) [ -f "$U" ] || exit 5; D=$(sed -n "s/^WorkingDirectory=//p" "$U"); X=$(sed -n "s/^ExecStart=//p" "$U");'
        ' ( exec 9>&-; cd "$D" && eval "exec $X" ) </dev/null >>"$B/unit.log" 2>&1 & echo $! > "$B/unit.pid";;\n'
        '  stop) [ -z "$P" ] || { kill -TERM "$P" 2>/dev/null; for i in $(seq 100); do kill -0 "$P" 2>/dev/null || break; sleep 0.1; done;'
        ' : > "$B/unit.pid"; };;\n'
        '  is-enabled) if [ "$N" = old-llm ]; then [ -e "$B/oldllm-enabled" ]; else [ -e "$B/enabled.$N" ]; fi;;\n'
        '  enable) echo "$*" >> "$B/systemctl-calls"; touch "$B/enabled.$N";;\n'
        '  disable) echo "$*" >> "$B/systemctl-calls"; { [ -f "$U" ] && [ ! -e "$B/disable-fails" ]; } || exit 1; : > "$B/enabled-gone.$N"; [ ! -e "$B/enabled.$N" ] || mv "$B/enabled.$N" "$B/enabled-gone.$N";;\n'
        '  daemon-reload) echo "$*" >> "$B/systemctl-calls";;\n'
        '  *) true;;\nesac\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    app = tmp / "model server" / "waudio app"  # spaces on purpose
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "DEPLOY_HOST": "stand-in", "DEPLOY_APP": str(app),
           "DEPLOY_PYTHON": sys.executable,
           "DEPLOY_ENV_FILE": str(tmp / "no-deploy.env"), "DEPLOY_CONFLICTS": "old-llm"}  # never the owner's own file
    (tmp / "fake_pip.py").write_text("import sys\n")  # the packages, stood in: never this Mac's own pip
    (tmp / "wheels").mkdir()
    env["DEPLOY_WHEELS"] = str(tmp / "wheels")
    return tmp, bin_, app, env


def deploy(env, *args):
    return subprocess.run(["bash", str(DEPLOY), *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


from scratch import free_port  # noqa: E402  (a port of this file's own block in a run: scratch.py)



def served(app):
    """Settings with one stand-in engine (role llm) and a front door: -> the front door's port."""
    app.mkdir(parents=True, exist_ok=True)
    port, door = free_port(), free_port()
    standin = ROOT / "backend" / "tests" / "standin_engine.py"
    (app / "modelserver.toml").write_text(  # one stand-in engine instead of the model server's models
        f'[server]\nstatus_file = {json.dumps(str(app / "status.json"))}\ncheck_every_s = 0.5\n'
        f'listen = "127.0.0.1:{door}"\n'
        f'[engines.a]\nkind = "http"\nrole = "llm"\ncmd = [{json.dumps(sys.executable)}, {json.dumps(str(standin))}, "--host", "127.0.0.1",'
        f' "--port", "{port}", "--start-s", "0.5"]\nport = {port}\ndevice = "cpu"\nram_mib = 10\nstart_timeout_s = 10\n'
        f'autostart = true\n')
    return door


def answers(door):
    """The front door's word for the engine (it answers in https, and the engine is ready): https only, as on the model
    server (the installer made its certificate beside its settings); a door in plain http fails here."""
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # its own certificate: here only whether it answers
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    with opener.open(f"https://127.0.0.1:{door}/status", timeout=5) as r:
        return json.loads(r.read())["engines"]["a"]["state"]
