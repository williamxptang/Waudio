#!/usr/bin/env python3
"""The model server's release installer (packaging/linux/install-release.sh), run here on a scratch app folder with a
stand-in server and a stand-in Trash: a good release replaces the running one and keeps it as the previous; a release
that doesn't import, or whose settings are wrong, is refused and the running one is untouched; a running server that
won't stop means nothing is swapped; a server that doesn't start, or isn't ready, rolls back to the previous release by
itself (and with no previous release, says the server is stopped), but not while the failed server still runs (and a rollback that can't move it aside says the server is stopped); a Trash
step that fails stops the install before the server is stopped, so no release is ever unpacked over leftovers or moved
inside another; a move that fails after the stop puts the previous code back and starts it again; what is replaced,
and the release tar however the run ends, goes to the Trash, never deleted; an install whose output is gone (the ssh connection dropped) still finishes and logs
every step; a Trash that fails after the stop never leaves the server down; the packages go in
from the wheels only when they changed and only after the stop (a failure, or a rollback, puts the previous ones
back; with none recorded, the venv's own list from before; bad settings are refused before the stop all the same); a rollback puts back the settings
the previous release ran with when it refuses today's (its service and certificate: test_install_release_service.py).

  python3 backend/tests/test_install_release.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from waits import SLOW
import os, subprocess, sys
from install_kit import ROOT, SCRIPT, EXAMPLE, setup, release, run, server, version, trashed, unit_setup, pip_setup


def a_good_release_replaces_the_running_one_and_keeps_it():
    tmp = setup()
    for v in ("1.0.1", "1.0.2", "1.0.3"):
        r = run(tmp, release(tmp, v))
        assert r.returncode == 0, r.stdout + r.stderr
    assert version(tmp) == "1.0.3" and version(tmp, "code.prev") == "1.0.2"
    assert trashed(tmp) == ["code.prev", "r-1.0.1.tar", "r-1.0.2.tar", "r-1.0.3.tar"], trashed(tmp)  # the oldest code, each tar
    assert "installed 1.0.3" in (tmp / "app" / "deploy.log").read_text()


def a_broken_release_is_refused_and_the_running_one_untouched():
    parts = ["engine.py", "worker/__main__.py", "ocr/page.py"]  # the engine, and the model worker it starts and its page reader
    assert parts
    for part in parts:
        tmp = setup()
        assert run(tmp, release(tmp, "1.0.1")).returncode == 0
        r = run(tmp, release(tmp, "1.0.2", broken=part))
        assert r.returncode == 3 and "refused" in r.stdout, (part, r.stdout + r.stderr)
        assert version(tmp) == "1.0.1" and not (tmp / "app" / "code.new").exists(), part
        assert not list(tmp.glob("r-*.tar")), "a refused release's tar goes to the Trash too"


def a_failing_trash_stops_the_install_before_the_server_is_stopped():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    assert run(tmp, release(tmp, "1.0.2")).returncode == 0  # now code = 1.0.2, code.prev = 1.0.1
    (tmp / "trash-broken").write_text("")
    args, marks = server(tmp, ready_on="1.0.3")
    r = run(tmp, release(tmp, "1.0.3"), *args)
    assert r.returncode == 5 and "can't move" in r.stdout and "Trash" in r.stdout, r.stdout + r.stderr
    assert not marks.exists(), "the running server was never stopped"
    assert version(tmp) == "1.0.2" and version(tmp, "code.prev") == "1.0.1", "nothing moved"
    assert not (tmp / "app" / "code.prev" / "code").exists() and not (tmp / "app" / "code" / "code.new").exists()


def a_move_that_fails_after_the_stop_starts_the_previous_code_again():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    (tmp / "bin").mkdir()
    fake_mv = tmp / "bin" / "mv"  # refuses to move a new release into place; every other move is the real one
    fake_mv.write_text('#!/bin/bash\ncase "$1" in */code.new) echo "mv: refused" >&2; exit 1;; esac\nexec /bin/mv "$@"\n')
    fake_mv.chmod(0o755)
    args, marks = server(tmp, ready_on="1.0.1")
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 5 and "can't move" in r.stdout and "ready on 1.0.1" in r.stdout, r.stdout + r.stderr
    assert marks.read_text().split() == ["stop", "start", "1.0.1"], marks.read_text()
    assert version(tmp) == "1.0.1"


def a_server_that_wont_stop_means_nothing_is_swapped():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    args, marks = server(tmp, stop_ok=False)
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 6 and "won't stop" in r.stdout, r.stdout + r.stderr
    assert version(tmp) == "1.0.1" and not (tmp / "app" / "code.prev").exists() and not (tmp / "app" / "code.new").exists()
    assert "start" not in marks.read_text()


def a_release_that_isnt_ready_rolls_back_by_itself():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    args, marks = server(tmp, ready_on="1.0.1")
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 4 and "rolling back" in r.stdout and "rolled back to 1.0.1; ready" in r.stdout, r.stdout + r.stderr
    assert version(tmp) == "1.0.1" and version(tmp, "code.bad") == "1.0.2"
    assert marks.read_text().split("\n")[:4] == ["stop", "start 1.0.2", "stop", "start 1.0.1"], marks.read_text()
    r = run(tmp, release(tmp, "1.0.1"), *args)
    assert r.returncode == 0 and "ready on 1.0.1" in r.stdout, r.stdout + r.stderr


def a_failed_server_that_wont_stop_is_left_alone():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    args, marks = server(tmp, ready_on="1.0.1", wont_stop_on="1.0.2")
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 4 and "won't stop" in r.stdout and "needs a look" in r.stdout, r.stdout + r.stderr
    assert version(tmp) == "1.0.2" and not (tmp / "app" / "code.bad").exists(), "no code swapped under a running server"
    assert marks.read_text().split("\n")[:3] == ["stop", "start 1.0.2", "stop"], marks.read_text()


def an_install_whose_output_is_gone_still_finishes_and_logs_every_step():
    """The deploy's ssh connection drops: the installer's output goes nowhere (a closed pipe), yet it swaps, starts and
    waits as usual, and the log has every step."""
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    args, marks = server(tmp, ready_on="1.0.2")
    env = {**os.environ, "TRASH": f"{sys.executable} {tmp / 'fake_trash.py'}"}
    r, w = os.pipe()
    os.close(r)  # nobody reads: every write to the output fails
    p = subprocess.Popen(["bash", str(SCRIPT), "--tar", str(release(tmp, "1.0.2")), "--app", str(tmp / "app"), "--python",
                          sys.executable, "--config", str(tmp / "settings.toml"), *args], stdout=w, stderr=w, env=env)
    os.close(w)
    assert p.wait(60 * SLOW) == 0
    log = (tmp / "app" / "deploy.log").read_text()
    assert version(tmp) == "1.0.2" and "ready on 1.0.2" in log, log
    assert marks.read_text().split("\n")[:2] == ["stop", "start 1.0.2"], marks.read_text()


def a_rollback_that_cant_move_the_failed_release_says_the_server_is_stopped():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    (tmp / "bin").mkdir()
    fake_mv = tmp / "bin" / "mv"  # refuses to move the failed release aside; every other move is the real one
    fake_mv.write_text('#!/bin/bash\ncase "$2" in */code.bad) echo "mv: refused" >&2; exit 1;; esac\nexec /bin/mv "$@"\n')
    fake_mv.chmod(0o755)
    args, marks = server(tmp, ready_on="1.0.1")
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 5 and "server is stopped" in r.stdout, r.stdout + r.stderr


def a_trash_that_fails_after_the_stop_never_leaves_the_server_down():
    """The Trash breaks the moment the server is stopped (the stand-in stop breaks it): the install still goes on to
    a running server, and says what it left behind."""
    tmp = setup()
    units, calls, env_over = unit_setup(tmp)
    template = ROOT / "packaging" / "linux" / "waudio-server.service.in"
    marks = tmp / "marks"
    args = ["--start", f"echo start >> {marks}", "--stop", f"echo stop >> {marks}; touch {tmp / 'trash-broken'}",
            "--wait", "true"]
    r = run(tmp, release(tmp, "1.0.1"), *args, "--unit", str(template), env=env_over)
    assert r.returncode == 0 and "ready on 1.0.1" in r.stdout and "left" in r.stdout, r.stdout + r.stderr
    assert marks.read_text().split() == ["stop", "start"], marks.read_text()


def a_server_that_doesnt_start_rolls_back_too():
    tmp = setup()
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0
    args, marks = server(tmp, ready_on="1.0.2", start_ok=False)  # the start itself fails
    r = run(tmp, release(tmp, "1.0.2"), *args)
    assert r.returncode == 4 and "didn't start" in r.stdout, r.stdout + r.stderr
    assert version(tmp) == "1.0.1" and version(tmp, "code.bad") == "1.0.2"


def with_no_previous_release_a_failed_start_says_the_server_is_stopped():
    tmp = setup()
    args, marks = server(tmp, ready_on="9.9.9")
    r = run(tmp, release(tmp, "1.0.1"), *args)
    assert r.returncode == 4 and "no previous release" in r.stdout, r.stdout + r.stderr
    assert version(tmp, "code.bad") == "1.0.1" and not (tmp / "app" / "code").exists()


def packages_go_in_from_the_wheels_only_when_they_changed_and_only_after_the_stop():
    tmp = setup()
    env, wheels, calls = pip_setup(tmp)
    args, marks = server(tmp, ready_on="1.0.2")
    assert run(tmp, release(tmp, "1.0.1"), "--wheels", str(wheels), env=env).returncode == 0
    assert len(calls()) == 1 and f"--no-index --find-links {wheels} -r" in calls()[0], calls()
    (tmp / "marks").write_text("")
    r = run(tmp, release(tmp, "1.0.2"), "--wheels", str(wheels), *args, env=env)
    assert r.returncode == 0 and len(calls()) == 1, (r.stdout, calls())  # the same packages: nothing installed
    (tmp / "app" / "requirements.installed").write_text("numpy==1.0\n")  # the next release's packages differ
    (tmp / "marks").write_text("")
    args, marks = server(tmp, ready_on="1.0.3")
    r = run(tmp, release(tmp, "1.0.3"), "--wheels", str(wheels), *args, env=env)
    order = [l.split()[0] for l in marks.read_text().splitlines()]
    assert r.returncode == 0 and order[:3] == ["stop", "pip", "start"], (order, r.stdout + r.stderr)  # never under a running server
    assert (tmp / "app" / "requirements.installed").read_text() != "numpy==1.0\n", "written once it is ready"


def changed_packages_never_spare_bad_settings_a_refusal_before_the_stop():
    tmp = setup()
    env, wheels, calls = pip_setup(tmp)
    assert run(tmp, release(tmp, "1.0.1"), "--wheels", str(wheels), env=env).returncode == 0
    (tmp / "app" / "requirements.installed").write_text("numpy==1.0\n")  # the next release's packages differ
    no_front = tmp / "no-front.toml"  # and the settings lack the front door the deploy needs
    no_front.write_text("\n".join(l for l in EXAMPLE.read_text().splitlines() if not l.startswith("listen")))
    (tmp / "marks").write_text("")
    args, marks = server(tmp, ready_on="1.0.2")
    r = run(tmp, release(tmp, "1.0.2"), "--wheels", str(wheels), *args, "--need-front", env=env, config=no_front)
    assert r.returncode == 3 and "refused" in r.stdout, r.stdout + r.stderr
    assert marks.read_text() == "" and len(calls()) == 1, (marks.read_text(), calls())  # nothing stopped, no pip


def with_no_package_list_a_failure_puts_the_venvs_own_back():
    """A model server whose packages were never recorded (no requirements.installed): today's are written down (pip freeze)
    before the stop, and a failure puts those back."""
    tmp = setup()
    env, wheels, calls = pip_setup(tmp)
    assert run(tmp, release(tmp, "1.0.1")).returncode == 0  # installed without --wheels: no list recorded
    args, marks = server(tmp, ready_on="1.0.1")
    r = run(tmp, release(tmp, "1.0.2"), "--wheels", str(wheels), *args, env=env)
    assert r.returncode == 4 and "the previous packages are back" in r.stdout, r.stdout + r.stderr
    assert calls()[-1].endswith("requirements.before"), calls()
    assert not (tmp / "app" / "requirements.before").exists(), "needed during the run only"


def a_failure_puts_the_previous_packages_back():
    cases = [  # (what fails, words, exit)
        ("pip", "can't be installed", 5),  # the new packages can't go in: the previous code starts again on its own
        ("ready", "rolled back", 4),  # in, but the release isn't ready: the rollback puts them back first
    ]
    assert cases
    for fails, words, code in cases:
        tmp = setup()
        env, wheels, calls = pip_setup(tmp)
        assert run(tmp, release(tmp, "1.0.1"), "--wheels", str(wheels), env=env).returncode == 0
        (tmp / "app" / "requirements.installed").write_text("numpy==1.0\n")
        (tmp / "marks").write_text("")
        args, marks = server(tmp, ready_on="1.0.1")
        if fails == "pip":
            (tmp / "pip-broken").write_text("")  # the release's own packages fail ...
            orig = (tmp / "fake_pip.py").read_text()  # ... and the previous ones go in again
            (tmp / "fake_pip.py").write_text(orig.replace("(T / 'pip-broken').exists()",
                                                          "(T / 'pip-broken').exists() and 'requirements.installed' not in sys.argv[-1]"))
        r = run(tmp, release(tmp, "1.0.2"), "--wheels", str(wheels), *args, env=env)
        assert r.returncode == code and words in r.stdout, (fails, r.stdout + r.stderr)
        assert "the previous packages are back" in r.stdout and calls()[-1].endswith("requirements.installed"), (fails, calls())
        assert (tmp / "app" / "requirements.installed").read_text() == "numpy==1.0\n" and version(tmp) == "1.0.1", fails
        assert not (tmp / "app" / "requirements.new").exists(), "the pending list went to the Trash"


def the_server_packages_are_pinned_by_version_and_hash():
    """Every package the model server installs names its exact version and its wheel's sha256 (pip refuses any other
    file): a new version is the owner's action, never a silent one."""
    import re
    lines = [l for l in (ROOT / "packaging" / "linux" / "requirements-server.txt").read_text().splitlines()
             if l.strip() and not l.startswith("#")]
    assert lines
    loose = [l for l in lines if not re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][^ ]* --hash=sha256:[0-9a-f]{64}", l)]
    assert not loose, loose


def a_rollback_puts_back_the_settings_the_previous_release_ran_with():
    """Today's settings have a key only the new release knows; it isn't ready: the previous release comes back with
    the settings it last ran with, and today's are kept beside them."""
    tmp = setup()
    settings = tmp / "modelserver.toml"
    settings.write_text(EXAMPLE.read_text())
    args, marks = server(tmp, ready_on="1.0.1")
    assert run(tmp, release(tmp, "1.0.1"), *args, config=settings).returncode == 0
    ok = settings.read_text()
    assert (tmp / "modelserver.toml.ok").read_text() == ok, "kept as it ran"
    settings.write_text("future_key = 1\n" + ok)
    r = run(tmp, release(tmp, "1.0.2", lenient=True), *args, config=settings)
    assert r.returncode == 4 and "the ones it ran with are back" in r.stdout and version(tmp) == "1.0.1", r.stdout + r.stderr
    assert settings.read_text() == ok and (tmp / "modelserver.toml.rejected.1").read_text().startswith("future_key")


def start_stop_and_wait_come_together_and_the_tar_still_goes():
    tmp = setup()
    tar = release(tmp, "1.0.1")
    r = run(tmp, tar, "--start", "true")
    assert r.returncode == 2 and "together" in r.stderr, r.stderr
    assert not (tmp / "app" / "code").exists()
    assert not tar.exists() and trashed(tmp) == ["r-1.0.1.tar"], trashed(tmp)


a_good_release_replaces_the_running_one_and_keeps_it()
a_broken_release_is_refused_and_the_running_one_untouched()
a_failing_trash_stops_the_install_before_the_server_is_stopped()
a_move_that_fails_after_the_stop_starts_the_previous_code_again()
a_failed_server_that_wont_stop_is_left_alone()
an_install_whose_output_is_gone_still_finishes_and_logs_every_step()
a_rollback_that_cant_move_the_failed_release_says_the_server_is_stopped()
a_trash_that_fails_after_the_stop_never_leaves_the_server_down()
a_server_that_wont_stop_means_nothing_is_swapped()
a_release_that_isnt_ready_rolls_back_by_itself()
a_server_that_doesnt_start_rolls_back_too()
with_no_previous_release_a_failed_start_says_the_server_is_stopped()
start_stop_and_wait_come_together_and_the_tar_still_goes()
packages_go_in_from_the_wheels_only_when_they_changed_and_only_after_the_stop()
a_failure_puts_the_previous_packages_back()
changed_packages_never_spare_bad_settings_a_refusal_before_the_stop()
with_no_package_list_a_failure_puts_the_venvs_own_back()
the_server_packages_are_pinned_by_version_and_hash()
a_rollback_puts_back_the_settings_the_previous_release_ran_with()
print("install release checks: ok")
