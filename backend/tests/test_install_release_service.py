#!/usr/bin/env python3
"""The model server's release installer (packaging/linux/install-release.sh), its service and certificate, on a scratch
app folder with a stand-in server, systemd and Trash (install_kit.py): the service template is filled in for this
machine and installed (reloaded, enabled) only when it changed; a failed start puts the previous service file back,
and a service that can't be installed leaves the previous code running; a path systemd would misread, settings
without a front door and a sudo that wants a password are refused before anything stops; an unchanged but disabled
service is enabled again; a first service that fails is taken out again; the server's own certificate is made once
beside its settings (the key this user's only) and kept, its fingerprint said each time; the certificate the settings
name is the one loaded and said, before anything stops; half of one is refused before anything stops; the service's
name before 0.6.70 is taken out once the new one is ready, and put back as it was (enabled only if it was) on a
rollback or when it can't be moved out.

  python3 backend/tests/test_install_release_service.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import grp, os, subprocess, sys, time
from install_kit import ROOT, SCRIPT, EXAMPLE, setup, release, run, server, version, trashed, unit_setup, stand_in_systemctl, pip_setup


def the_services_conflicts_are_the_owners_own_list():
    """The service's Conflicts= line holds exactly the services the owner listed (deploy's DEPLOY_CONFLICTS), none in
    the code: none listed, no line; several, one line; a name that isn't a service's is refused before anything changes."""
    cases = [("", None, 0), ("old-llm", "Conflicts=old-llm.service", 0),
             ("a b.service", "Conflicts=a.service b.service", 0), ("a;reboot", None, 3)]
    assert cases
    for listed, line, code in cases:
        tmp = setup()
        units, bin_ = tmp / "units", tmp / "bin"
        units.mkdir()
        bin_.mkdir()
        fake = bin_ / "systemctl"
        fake.write_text("#!/bin/bash\n[ \"$1\" != is-enabled ] || exit 1\n")
        fake.chmod(0o755)
        template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
        r = run(tmp, release(tmp, "1.0.1"), "--start", "true", "--stop", "true", "--wait", "true", "--unit", str(template),
                "--conflicts", listed, env={"UNIT_DIR": str(units), "SUDO": ""})
        assert r.returncode == code, (listed, r.stdout + r.stderr)
        made = units / "waudio-server.service"
        if code:
            assert not made.exists() and "isn't a service name" in r.stdout, (listed, r.stdout)
            continue
        found = [l for l in made.read_text().splitlines() if l.startswith(("Conflicts", "@"))]
        old_name = "Conflicts=waudio-modelserver.service"  # its own name before 0.6.70: always, never the owner's list
        assert found == [old_name] + ([line] if line else []), (listed, found)


def the_service_is_filled_in_and_installed_only_when_it_changed():
    tmp = setup()
    units, bin_ = tmp / "units", tmp / "bin"
    units.mkdir()
    bin_.mkdir()
    calls = tmp / "systemctl-calls"
    fake = bin_ / "systemctl"  # records what it is asked; is-enabled answers from what enable did
    fake.write_text(stand_in_systemctl(tmp, calls))
    fake.chmod(0o755)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    args = ["--start", "true", "--stop", "true", "--wait", "true"]  # a server that always starts
    env_over = {"UNIT_DIR": str(units), "SUDO": ""}
    for v in ("1.0.1", "1.0.2"):
        r = run(tmp, release(tmp, v), *args, "--unit", str(template), "--conflicts", "old-llm", env=env_over)
        assert r.returncode == 0, r.stdout + r.stderr
    unit = (units / "waudio-server.service").read_text()
    assert "@" not in unit.replace("[Install]", ""), "every placeholder filled in"
    assert f'WorkingDirectory={tmp / "app"}/code/backend' in unit and f'ExecStart="{sys.executable}"' in unit, unit
    settings = unit.splitlines()  # the setting lines themselves, not the comments that explain them
    for want in (f"User={os.environ.get('USER') or os.getlogin()}", f"Group={grp.getgrgid(os.getgid()).gr_name}",
                 "MemoryMax=28G", "MemorySwapMax=0", "KillMode=mixed",
                 "Restart=on-failure", "WantedBy=multi-user.target", "Conflicts=old-llm.service",
                 "StartLimitBurst=10"):
        assert want in settings, (want, unit)
    said = calls.read_text().splitlines()
    assert said == ["daemon-reload", "enable -q waudio-server.service"], said  # once: the second was unchanged
    assert "the service is unchanged" in (tmp / "app" / "deploy.log").read_text()
    assert not list((tmp / "app").glob(".unit.*")), "the filled-in copy went to the Trash"
    (tmp / "enabled.waudio-server").rename(tmp / "Trash" / f"enabled.{time.time_ns()}")  # someone disabled it by hand
    r = run(tmp, release(tmp, "1.0.3"), *args, "--unit", str(template), env=env_over)
    enables = [c for c in calls.read_text().splitlines() if c.startswith("enable")]
    assert r.returncode == 0 and len(enables) == 2, calls.read_text()  # an unchanged but disabled service: enabled again


def a_failed_start_puts_the_previous_service_file_back():
    """A release whose start fails under a changed service file: the rollback runs the previous code under the
    previous service file, not the new one."""
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    changed = tmp / "changed.service.in"
    changed.write_text(template.read_text() + "# a change in the next release\n")
    args, marks = server(tmp, ready_on="1.0.1")
    assert run(tmp, release(tmp, "1.0.1"), *args, "--unit", str(template), env=env_over).returncode == 0
    before = (units / "waudio-server.service").read_text()
    r = run(tmp, release(tmp, "1.0.2"), *args, "--unit", str(changed), env=env_over)
    assert r.returncode == 4 and "previous service file is back" in r.stdout, r.stdout + r.stderr
    assert (units / "waudio-server.service").read_text() == before
    assert version(tmp) == "1.0.1"


def a_service_that_cant_be_installed_leaves_the_previous_code_running():
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    args, marks = server(tmp, ready_on="1.0.1")
    assert run(tmp, release(tmp, "1.0.1"), *args).returncode == 0  # running, from before services
    units.chmod(0o555)  # the service can't be written there
    try:
        r = run(tmp, release(tmp, "1.0.2"), *args, "--unit", str(template), env=env_over)
    finally:
        units.chmod(0o755)
    assert r.returncode == 5 and "can't install the service" in r.stdout, r.stdout + r.stderr
    assert version(tmp) == "1.0.1" and "ready on 1.0.1" in r.stdout, "the previous code runs again"
    assert not (tmp / "app" / "code.new").exists(), "the release that never went in is cleared away"


def a_path_systemd_would_misread_is_refused_before_anything_stops():
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    args, marks = server(tmp, ready_on="1.0.1")
    r = run(tmp, release(tmp, "1.0.1"), *args, "--unit", str(template), env=env_over, app="app$HOME")
    assert r.returncode == 3 and "can't go in a service file" in r.stdout, r.stdout + r.stderr
    assert not marks.exists(), "nothing was stopped"
    assert not (units / "waudio-server.service").exists()


def a_release_without_a_front_door_or_sudo_is_refused_before_anything_stops():
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    no_front = tmp / "no-front.toml"  # settings from before the front door: no listen
    no_front.write_text("\n".join(l for l in EXAMPLE.read_text().splitlines() if not l.startswith("listen")))
    copy = tmp / "settings.toml"  # never the example itself: the installer writes beside its settings
    copy.write_text(EXAMPLE.read_text())
    args, marks = server(tmp, ready_on="1.0.1")
    cases = [  # (settings, more options, environment, words in the answer)
        (no_front, ["--need-front"], env_over, "refused"),
        (copy, ["--need-front"], {**env_over, "SUDO": "false"}, "sudo"),
    ]
    assert cases
    for settings, more, env, words in cases:
        r = subprocess.run(["bash", str(SCRIPT), "--tar", str(release(tmp, "1.0.1")), "--app", str(tmp / "app"),
                            "--python", sys.executable, "--config", str(settings), *args, "--unit", str(template), *more],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "TRASH": f"{sys.executable} {tmp / 'fake_trash.py'}", **env})
        assert r.returncode == 3 and words in r.stdout, (words, r.stdout + r.stderr)
        assert not marks.exists(), "nothing was stopped"
    assert "front door" in (tmp / "app" / "deploy.log").read_text()


def a_first_service_that_fails_is_taken_out_again():
    """No service before this run, and the release fails: the new service is disabled and moved out of systemd's
    folder (kept beside the releases), not left behind disabled."""
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    args, marks = server(tmp, ready_on="9.9.9")
    r = run(tmp, release(tmp, "1.0.1"), *args, "--unit", str(template), env=env_over)
    assert r.returncode == 4 and "removed again" in r.stdout, r.stdout + r.stderr
    assert not (units / "waudio-server.service").exists()
    assert (tmp / "app" / "waudio-server.service.failed.1").exists()
    r = run(tmp, release(tmp, "1.0.2"), *args, "--unit", str(template), env=env_over)  # again: the first one is kept
    assert r.returncode == 4 and (tmp / "app" / "waudio-server.service.failed.2").exists(), r.stdout + r.stderr
    assert (tmp / "app" / "waudio-server.service.failed.1").exists()


def the_servers_certificate_is_made_once_and_kept():
    import hashlib, ssl
    tmp = setup()
    made, said = [], []
    for v in ("1.0.1", "1.0.2"):
        r = run(tmp, release(tmp, v))
        assert r.returncode == 0, r.stdout + r.stderr
        crt = (tmp / "tls" / "server.crt").read_text()  # beside the settings (tmp/settings.toml)
        made.append(crt)
        sha = hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt)).hexdigest()
        said.append(":".join(sha[i:i + 2] for i in range(0, 64, 2)).upper() in r.stdout)
    assert made[0] == made[1], "kept across releases: the hub's trust in it holds"
    assert said == [True, True], "its fingerprint is said on every install"
    assert (tmp / "tls" / "server.key").stat().st_mode & 0o777 == 0o600, "its key: this user's only"


def the_certificate_the_settings_name_is_the_one_checked_and_said():
    """The installer checks the certificate the server's settings name (tls_cert, tls_key) as the front door will load
    it, before anything stops: its fingerprint is the one said; a key that isn't its certificate's is refused."""
    import hashlib, ssl
    from modelserver_kit import certificate
    crt, key, sha = certificate()  # another certificate, elsewhere
    cases = [(crt, key, 0), (crt, "tls/server.key", 3)]  # (tls_cert, tls_key the settings name; the install's exit)
    assert cases
    for tls_cert, tls_key, code in cases:
        tmp = setup()
        args, marks = server(tmp, ready_on="1.0.1")
        assert run(tmp, release(tmp, "1.0.1"), *args).returncode == 0  # its own certificate made, in tmp/tls
        settings = tmp / "settings.toml"
        settings.write_text(settings.read_text().replace("[server]\n", f'[server]\ntls_cert = "{tls_cert}"\n'
                                                                       f'tls_key = "{tls_key}"\n', 1))
        marks.write_text("")
        args, marks = server(tmp, ready_on="1.0.2")
        r = run(tmp, release(tmp, "1.0.2"), *args)
        assert r.returncode == code, (tls_key, r.stdout + r.stderr)
        if code == 0:
            said = ":".join(sha[i:i + 2] for i in range(0, 64, 2)).upper()
            own = hashlib.sha256(ssl.PEM_cert_to_DER_cert((tmp / "tls" / "server.crt").read_text())).hexdigest()
            assert said in r.stdout and own.upper()[:16] not in r.stdout.replace(":", ""), r.stdout  # the one it uses
        else:
            assert "stop" not in marks.read_text() and version(tmp) == "1.0.1", "refused before anything stopped"


def a_release_that_imports_only_with_its_own_packages_gets_past_the_certificate_step():
    """The certificate is checked with the standard library only (modelserver/tls.py): a release that imports only once
    its own packages are in (they go in after the stop) is not refused at the certificate step, before the stop."""
    tmp = setup()
    env, wheels, _ = pip_setup(tmp)
    args, marks = server(tmp, ready_on="1.0.1")
    assert run(tmp, release(tmp, "1.0.1"), *args, "--wheels", str(wheels), env=env).returncode == 0
    (tmp / "app" / "requirements.installed").write_text("numpy==1.0\n")  # the next release's packages differ
    marks.write_text("")
    args, marks = server(tmp, ready_on="1.0.2")
    r = run(tmp, release(tmp, "1.0.2", needs_packages=True), *args, "--wheels", str(wheels), env=env)
    assert "stop" in marks.read_text() and "the server's certificate" in r.stdout, r.stdout + r.stderr  # past it, to the stop
    assert r.returncode != 3, r.stdout + r.stderr


def half_a_certificate_is_refused_before_anything_stops():
    tmp = setup()
    args, marks = server(tmp, ready_on="1.0.1")
    assert run(tmp, release(tmp, "1.0.1"), *args).returncode == 0
    (tmp / "tls" / "server.key").rename(tmp / "Trash" / "server.key.gone")
    marks.write_text("")
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 3, r.stdout + r.stderr  # refused
    assert "stop" not in marks.read_text() and version(tmp) == "1.0.1", "nothing stopped, nothing swapped"


def the_old_service_name_goes_once_the_new_one_is_ready_and_comes_back_on_a_rollback():
    """The old name's service goes once the new one is ready; on a rollback, or when it can't be moved out, it is back as
    it was: its file, and enabled only if it was."""
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    cases = [  # (the version that is ready, the old one enabled before?, its move fails?, the install's exit)
        ("1.0.2", True, False, 0),  # ready
        ("1.0.1", True, False, 4),  # rolled back
        ("1.0.1", False, False, 4),  # rolled back: still not enabled
        ("1.0.2", True, True, 5),  # can't be moved out: stopped there, the previous code back
    ]
    assert cases
    for ready_on, was_enabled, move_fails, code in cases:
        tmp = setup()
        units, calls, env_over = unit_setup(tmp)
        args, marks = server(tmp, ready_on="1.0.1")
        assert run(tmp, release(tmp, "1.0.1"), *args).returncode == 0  # running under its old name, from before
        (units / "waudio-modelserver.service").write_text("[Service]\nExecStart=old\n")
        if was_enabled:
            (tmp / "enabled.waudio-modelserver").touch()
        if move_fails:  # mv, stood in: refuses to move the old service file, moves everything else
            (tmp / "bin" / "mv").write_text('#!/bin/bash\ncase "$1" in *units/waudio-modelserver.service) exit 1;; esac\n'
                                            'exec /bin/mv "$@"\n')
            (tmp / "bin" / "mv").chmod(0o755)
        args, marks = server(tmp, ready_on=ready_on)
        r = run(tmp, release(tmp, "1.0.2"), *args, "--unit", str(template), env=env_over)
        said = calls.read_text().splitlines()
        row = (ready_on, was_enabled, move_fails)
        assert r.returncode == code and "disable -q waudio-modelserver.service" in said, (row, r.stdout + r.stderr)
        if code == 0:
            assert not (units / "waudio-modelserver.service").exists() and (units / "waudio-server.service").exists()
            assert "waudio-modelserver.service.retired" in trashed(tmp), trashed(tmp)  # to the Trash once ready
            continue
        assert (units / "waudio-modelserver.service").read_text() == "[Service]\nExecStart=old\n", (row, "back as it was")
        gone = said.index("disable -q waudio-modelserver.service")
        assert ("enable -q waudio-modelserver.service" in said[gone:]) == was_enabled, (row, said)
        assert not (units / "waudio-server.service").exists(), (row, "the new name taken out again: never both")
        assert version(tmp) == "1.0.1", (row, version(tmp))


the_service_is_filled_in_and_installed_only_when_it_changed()
the_services_conflicts_are_the_owners_own_list()
a_failed_start_puts_the_previous_service_file_back()
a_service_that_cant_be_installed_leaves_the_previous_code_running()
a_path_systemd_would_misread_is_refused_before_anything_stops()
a_release_without_a_front_door_or_sudo_is_refused_before_anything_stops()
a_first_service_that_fails_is_taken_out_again()
the_servers_certificate_is_made_once_and_kept()
the_certificate_the_settings_name_is_the_one_checked_and_said()
a_release_that_imports_only_with_its_own_packages_gets_past_the_certificate_step()
half_a_certificate_is_refused_before_anything_stops()
the_old_service_name_goes_once_the_new_one_is_ready_and_comes_back_on_a_rollback()
print("install release service checks: ok")
