#!/usr/bin/env python3
"""The model server deploy script (packaging/linux/deploy-linux.sh) end to end against a stand-in model server (deploy_kit.py): it sends
the commit's archive, its installer, its service template and its lock probe, checks the archive arrived whole, makes
the settings from the example the first time and installs the release, leaving nothing behind in incoming (a
connection lost during the install: the install finishes by itself there and its files still go); a damaged archive is
refused before anything is installed; --no-restart is refused while the server runs, and a check that breaks stops the
deploy; the lock probe says held, not held, or can't tell (never a guess); while a conflicting service still runs, a deploy with a restart is refused. (With a restart:
the restart checks and test_deploy_linux_probe.py.)
# needs: git

  python3 backend/tests/test_deploy_linux.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import re, subprocess, sys, time
from pathlib import Path
from deploy_kit import deploy, git, setup


def a_commit_is_sent_whole_and_installed_with_its_own_installer():
    tmp, bin_, app, env = setup()
    r = deploy(env, "--no-restart")
    assert r.returncode == 0, r.stdout + r.stderr
    head_version = git("show", "HEAD:VERSION").splitlines()[0]
    assert (app / "code" / "VERSION").read_text().splitlines()[0] == head_version
    assert (app / "modelserver.toml").read_text() == git("show", "HEAD:packaging/linux/modelserver.example.toml")
    assert not list((app / "incoming").iterdir()), "what the run sent went to the Trash"
    sent = sorted(p.name for p in (tmp / "Trash").iterdir())
    kinds = ("install-release-", "server-held-", ".service.in.", ".tar.", "requirements.before.")  # each file the run
    assert len(sent) == len(kinds) and all(any(k in n for n in sent) for k in kinds), sent  # sent or made (no list yet)
    code = app / "code" / "backend" / "waudio"
    assert not (code / "hub").exists() and not (code / "server").exists() and not (code / "app.py").exists()
    hits = [str(f) for f in code.rglob("*.py") if re.search(r"(?i)deepseek|anthropic|claude_binary|\bset_secret\b", f.read_text())]
    assert not hits, hits  # nothing of the Mac's hub, Claude, API providers or keys goes to the server
    walk = ("import importlib, pkgutil, waudio\nnames = [m.name for m in pkgutil.walk_packages(waudio.__path__, 'waudio.')]\n"
            "assert any(n.startswith('waudio.modelserver') for n in names)\n"
            "for n in names:\n"
            "    try:\n        importlib.import_module(n)\n"
            "    except ModuleNotFoundError as e:  # only Apple's MLX may be missing (an accelerator, Mac only)\n"
            "        if (e.name or '').split('.')[0] not in ('mlx', 'mlx_audio', 'mlx_lm', 'mlx_vlm'):\n            raise\n"
            "        print('needs MLX (Mac only):', n)")
    ok = subprocess.run([sys.executable, "-c", walk], cwd=code.parent, capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0, ok.stderr[-1500:]  # yet every module it ships imports (the lazy ones too)
    installer = [p for p in (tmp / "Trash").iterdir() if p.name.startswith("install-release-")][0]
    assert installer.read_text() == git("show", "HEAD:packaging/linux/install-release.sh"), "the commit's installer"
    r = deploy(env, "--no-restart")  # again: the first becomes the previous release
    assert r.returncode == 0 and (app / "code.prev" / "VERSION").exists(), r.stdout + r.stderr


def a_damaged_archive_is_refused_before_anything_is_installed():
    tmp, bin_, app, env = setup()
    (bin_ / "damage").write_text("")
    r = deploy(env, "--no-restart")
    assert r.returncode == 3 and "damaged" in r.stderr, r.stdout + r.stderr
    assert not (app / "code").exists()


def a_connection_lost_during_the_install_lets_it_finish_and_clean_up():
    tmp, bin_, app, env = setup()
    (bin_ / "drop").write_text("")
    r = deploy(env, "--no-restart")
    assert r.returncode == 255 and "lost the connection" in r.stderr, r.stdout + r.stderr
    log = app / "deploy.log"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not (log.exists() and "installed" in log.read_text()):
        time.sleep(0.2)
    assert log.exists() and "installed" in log.read_text(), "the install went on by itself"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and list((app / "incoming").iterdir()):
        time.sleep(0.2)
    assert not list((app / "incoming").iterdir()), "its tar, installer and service template went to the Trash"


def a_status_check_that_breaks_stops_the_deploy():
    """A broken status check (here: a Python that won't start) never passes for "no server": nothing is sent."""
    tmp, bin_, app, env = setup()
    assert deploy(env, "--no-restart").returncode == 0  # a release is there
    before = (app / "code" / "VERSION").read_text()
    broken = bin_ / "broken-python"
    broken.write_text("#!/bin/bash\nexit 1\n")
    broken.chmod(0o755)
    r = deploy({**env, "DEPLOY_PYTHON": str(broken)}, "--no-restart")
    assert r.returncode == 4 and "can't tell" in r.stderr, r.stdout + r.stderr
    assert (app / "code" / "VERSION").read_text() == before and not list((app / "incoming").iterdir())


def where_it_goes_comes_from_the_owners_file_and_never_from_the_code():
    """The host, folders and conflicting services are read from DEPLOY_ENV_FILE (the environment wins); with no host
    anywhere nothing is sent; a line that isn't KEY=value is refused, never run."""
    tmp, bin_, app, env = setup()
    host, conflicts = env.pop("DEPLOY_HOST"), env.pop("DEPLOY_CONFLICTS")
    r = deploy(env)
    assert r.returncode == 2 and "no DEPLOY_HOST" in r.stderr and not (app / "code").exists(), r.stdout + r.stderr
    envfile = Path(env["DEPLOY_ENV_FILE"])
    envfile.write_text(f'# the owner\'s own\nDEPLOY_HOST="{host}"\nDEPLOY_CONFLICTS={conflicts}\n')
    (bin_ / "oldllm").write_text("")  # read from the file: the conflicting service is checked
    r = deploy(env)
    assert r.returncode == 2 and "old-llm" in r.stderr, r.stdout + r.stderr
    (bin_ / "oldllm").rename(tmp / "Trash" / f"oldllm.{time.time_ns()}")
    r = deploy(env, "--no-restart")
    assert r.returncode == 0 and (app / "code" / "VERSION").is_file(), r.stdout + r.stderr  # the host from the file
    elsewhere = tmp / "the file's folder"
    envfile.write_text(f'DEPLOY_HOST="{host}"\nDEPLOY_APP="{elsewhere}"\n')  # the environment's DEPLOY_APP wins
    r = deploy(env, "--no-restart")
    assert r.returncode == 0 and (app / "code.prev").is_dir() and not elsewhere.exists(), r.stdout + r.stderr
    envfile.write_text("touch $HOME/ran\n")
    r = deploy(env)
    assert r.returncode == 2 and "can't read line" in r.stderr, r.stdout + r.stderr


def a_deploy_waits_for_a_conflicting_service_to_be_gone():
    """A service in DEPLOY_CONFLICTS (an older LLM unit holding the port and the GPU): while it runs, or would start at
    boot, a deploy with a restart changes nothing."""
    tmp, bin_, app, env = setup()
    cases = ["oldllm", "oldllm-enabled"]  # it runs now, or it would start at boot
    assert cases
    for flag in cases:
        (bin_ / flag).write_text("")
        r = deploy(env)
        assert r.returncode == 2 and "old-llm" in r.stderr, (flag, r.stdout + r.stderr)
        assert not (app / "code").exists() and not (tmp / "units" / "waudio-server.service").exists()
        trash_flag = bin_ / flag
        trash_flag.rename(tmp / "Trash" / f"{flag}.{time.time_ns()}")  # the flag set aside (the stand-in Trash)


def no_restart_is_refused_while_the_server_runs():
    tmp, bin_, app, env = setup()
    (bin_ / "running").write_text("")
    r = deploy(env, "--no-restart")
    assert r.returncode == 2 and "server is running" in r.stderr, r.stdout + r.stderr
    assert not (app / "code").exists()


def the_lock_probe_answers_held_not_held_or_cant_tell():
    import fcntl, subprocess, sys, tempfile
    probe = Path(__file__).resolve().parents[2] / "packaging" / "linux" / "server-held.py"
    tmp = Path(tempfile.mkdtemp(prefix="held-"))
    absolute = tmp / "abs.toml"
    absolute.write_text(f'[server]\nstatus_file = "{tmp / "status.json"}"\n')
    relative = tmp / "rel.toml"
    relative.write_text('[server]\nstatus_file = "status.json"\n')
    broken = tmp / "broken.toml"
    broken.write_text("[server\n")
    lock = tmp / "status.lock"
    asked = lambda settings: subprocess.run([sys.executable, str(probe), str(settings)], capture_output=True).returncode
    cases = [  # (settings, the lock held by a server, exit)
        (tmp / "none.toml", False, 3),  # no settings yet: no server can run
        (absolute, False, 3),  # no lock file yet
        (relative, False, 2),  # a path the server reads from its own folder: never guessed
        (broken, False, 2),  # settings that can't be read
        (absolute, True, 0),
    ]
    assert cases
    for settings, held, want in cases:
        with open(lock, "a+") as f:
            if held:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = asked(settings)
        assert got == want, (settings.name, held, got)


a_commit_is_sent_whole_and_installed_with_its_own_installer()
a_damaged_archive_is_refused_before_anything_is_installed()
no_restart_is_refused_while_the_server_runs()
where_it_goes_comes_from_the_owners_file_and_never_from_the_code()
a_deploy_waits_for_a_conflicting_service_to_be_gone()
a_connection_lost_during_the_install_lets_it_finish_and_clean_up()
a_status_check_that_breaks_stops_the_deploy()
the_lock_probe_answers_held_not_held_or_cant_tell()
print("deploy server checks: ok")
