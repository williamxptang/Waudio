"""Shared by the release installer's checks (test_install_release.py: the release swap; test_install_release_service.py:
its service and certificate): a scratch app folder, a stand-in server and Trash, the installer run as the deploy runs it."""
import grp, io, os, subprocess, sys, tarfile, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "packaging" / "linux" / "install-release.sh"
EXAMPLE = ROOT / "packaging" / "linux" / "modelserver.example.toml"


def setup():
    tmp = Path(tempfile.mkdtemp(prefix="install-release-"))
    (tmp / "Trash").mkdir()
    (tmp / "fake_trash.py").write_text(  # moves into tmp/Trash, never deletes; fails while tmp/trash-broken exists
        "import shutil, sys, time\nfrom pathlib import Path\n"
        f"T = Path({str(tmp)!r})\n"
        "if (T / 'trash-broken').exists(): sys.exit('trash: broken')\n"
        "p = Path(sys.argv[1]); shutil.move(str(p), str(T / 'Trash' / f'{p.name}.{time.time_ns()}'))\n")
    return tmp


def release(tmp, version, broken=False, lenient=False, needs_packages=False):
    """A release tar like deploy-linux.sh makes (VERSION, backend/waudio, packaging/linux), from this checkout."""
    path = tmp / f"r-{version}.tar"
    with tarfile.open(path, "w") as t:
        data = f"{version}\n".encode()
        info = tarfile.TarInfo("VERSION"); info.size = len(data)
        t.addfile(info, io.BytesIO(data))
        t.add(ROOT / "backend" / "waudio", "backend/waudio", filter=lambda i: None if "__pycache__" in i.name else i)
        t.add(ROOT / "packaging" / "linux", "packaging/linux")
        if lenient:  # a release that knows a setting the others don't (here: any key passes)
            code = (ROOT / "backend" / "waudio" / "modelserver" / "config.py").read_text()
            assert code.count("    if unknown:\n") >= 1
            data = code.replace("    if unknown:\n", "    if False:\n").encode()
            info = tarfile.TarInfo("backend/waudio/modelserver/config.py"); info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        if needs_packages:  # it imports only once its own packages are in (here: one no venv has)
            code = (ROOT / "backend" / "waudio" / "modelserver" / "images.py").read_text()  # (the server's own copy)
            data = ("import a_package_this_release_brings  # noqa\n" + code).encode()
            info = tarfile.TarInfo("backend/waudio/modelserver/images.py"); info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        if broken:  # a part of the model server no longer imports (True: its engine; else that file of it)
            bad = b"raise ImportError('broken release')\n"
            info = tarfile.TarInfo(f"backend/waudio/modelserver/{'engine.py' if broken is True else broken}"); info.size = len(bad)
            t.addfile(info, io.BytesIO(bad))
    return path


def run(tmp, tar, *extra, env=None, app="app", config=None):
    if config is None:  # a copy of the example in tmp: the installer keeps a ready release's settings beside them
        config = tmp / "settings.toml"
        if not config.exists():
            config.write_text(EXAMPLE.read_text())
    env = {**os.environ, "TRASH": f"{sys.executable} {tmp / 'fake_trash.py'}", **(env or {})}
    if (tmp / "bin").exists():  # stand-in commands first
        env["PATH"] = f"{tmp / 'bin'}:{env['PATH']}"
    return subprocess.run(["bash", str(SCRIPT), "--tar", str(tar), "--app", str(tmp / app), "--python", sys.executable,
                           "--config", str(config), *extra], capture_output=True, text=True, env=env, timeout=60)


def server(tmp, ready_on="1.0.1", stop_ok=True, start_ok=True, wont_stop_on=None):
    """Stand-ins for the server's stop / start / wait: marks in tmp/marks; ready only when the code is ready_on; the
    stop fails always (stop_ok False) or only while the code is wont_stop_on."""
    marks = tmp / "marks"
    stop = "true" if stop_ok else "false"
    if wont_stop_on:
        stop = f"[ \"$(head -1 {tmp}/app/code/VERSION)\" != {wont_stop_on} ]"
    return ["--start", f"echo start $(head -1 {tmp}/app/code/VERSION) >> {marks}; {'true' if start_ok else 'false'}",
            "--stop", f"echo stop >> {marks}; {stop}",
            "--wait", f"[ \"$(head -1 {tmp}/app/code/VERSION)\" = {ready_on} ]"], marks


def version(tmp, name="code"):
    return (tmp / "app" / name / "VERSION").read_text().strip()


def trashed(tmp):
    return sorted(p.name.rsplit(".", 1)[0] for p in (tmp / "Trash").iterdir())


def unit_setup(tmp):
    """A stand-in systemd for the service steps: UNIT_DIR in tmp, systemctl writing down what it is asked."""
    units, bin_ = tmp / "units", tmp / "bin"
    units.mkdir()
    bin_.mkdir(exist_ok=True)
    calls = tmp / "systemctl-calls"
    fake = bin_ / "systemctl"  # is-enabled answers from what enable did
    fake.write_text(stand_in_systemctl(tmp, calls))
    fake.chmod(0o755)
    return units, calls, {"UNIT_DIR": str(units), "SUDO": ""}


def stand_in_systemctl(tmp, calls):
    """systemctl, stood in: writes down what it is asked; is-enabled NAME answers from what enable NAME did (each name its
    own mark, tmp/enabled.NAME)."""
    return (f'#!/bin/bash\nN="${{@: -1}}"; N=${{N%.service}}\ncase "$1" in is-enabled) [ -e {tmp}/enabled.$N ];; '
            f'*) echo "$*" >> {calls}; [ "$1" != enable ] || touch {tmp}/enabled.$N;; esac\n')


def pip_setup(tmp):
    """A stand-in pip: each call written down (and as a mark beside the server's stop / start); fails while
    tmp/pip-broken exists."""
    (tmp / "fake_pip.py").write_text(  # freeze: the venv's packages today (never counted as an install)
        "import sys\nfrom pathlib import Path\n"
        f"T = Path({str(tmp)!r})\n"
        "if sys.argv[1] == 'freeze': print('numpy==0.9'); sys.exit(0)\n"
        "with open(T / 'pip-calls', 'a') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "with open(T / 'marks', 'a') as f: f.write('pip ' + sys.argv[-1].rsplit('/', 1)[-1] + '\\n')\n"
        "sys.exit(1 if (T / 'pip-broken').exists() else 0)\n")
    wheels = tmp / "wheels"
    wheels.mkdir()
    calls = lambda: (tmp / "pip-calls").read_text().splitlines() if (tmp / "pip-calls").exists() else []
    return {"PIP": f"{sys.executable} {tmp / 'fake_pip.py'}"}, wheels, calls
