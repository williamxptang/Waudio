#!/usr/bin/env python3
"""A plugin's process (backend/waudio/plugins/process.py; docs/plugins.md), with the stand-in plugin: one that never
says hello is ended, told, and counted as a crash; a call past its limit is cancelled, and a plugin that answers its cancel is told
"cancelled" while one that ignores it is restarted; a job's progress arrives as it goes, and a job silent past its
limit is given up; a job the owner cancels keeps its own report of what it did; shutdown ends the plugin's whole
process group, even one that ignores its stdin and SIGTERM, and a child a polite plugin left behind; shutdown gives a
running job its longer grace; a plugin gets only the environment the guideline names (never the app's keys or
tokens), its compiled files in an empty folder of the host's that goes when the run ends; a start sets the plugin's
own __pycache__ aside (refused plainly when it can't); the ssh agent goes only to a plugin that declares a board.

  python3 backend/tests/test_plugins_process.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, time
from modelserver_kit import alive, timed, wait_for
from plugin_kit import SCRATCH, host, plugin, root, stop_all
from waudio.plugins import process as process_module
from waudio.plugins.process import PluginError

PID = "tests.standin"


def ready(*flags, **kw):
    r = root()
    plugin(r, flags=flags, **kw)
    h = host(r, hub_url="http://127.0.0.1:9")
    h.approve(PID)
    return h


def a_plugin_that_never_says_hello_is_ended_and_told():
    usual = process_module.HELLO_S
    process_module.HELLO_S = 1.0  # shortened for the check (read at each start)
    try:
        h = ready("--no-hello")
        t = time.monotonic()
        try:
            h.page(PID)
            raise AssertionError("answered without its hello")
        except PluginError as e:
            assert e.kind == "fatal" and "hello" in str(e), e
        assert time.monotonic() - t < 3 and not h.plugins[PID].process.running
        assert wait_for(lambda: len(h.plugins[PID].crashes) == 1, within=3), "a missing hello counts as a crash"
    finally:
        process_module.HELLO_S = usual


def a_call_past_its_limit_is_cancelled_by_the_ladder():
    cases = [  # (the plugin's flag, the kind told, restarted?)
        ("--polite", "timeout", False),  # it answered its cancel within the grace
        ("--hang", "timeout", True),  # it ignored its cancel: restarted
    ]
    assert cases
    for flag, kind, restarted in cases:
        h = ready(flag)
        proc = h._process(PID)
        pid = proc.proc.pid
        t = time.monotonic()
        try:
            proc.call("action:slow", {}, 0.5)
            raise AssertionError("a call past its limit answered")
        except PluginError as e:
            assert e.kind == kind, (flag, e.kind, str(e))
        took = time.monotonic() - t
        assert took < 0.5 + process_module.GRACE_S["quick"] + process_module.KILL_WAIT_S + 1, (flag, took)
        assert (not alive(pid)) == restarted, (flag, "restarted" if restarted else "kept")


def a_jobs_progress_arrives_as_it_goes():
    h = ready()
    seen = []
    out = h._process(PID).call("job:quiet", {}, 30, job=True, on_progress=seen.append)
    assert out == {"ok": True, "message": "done"} and [p["message"] for p in seen] == ["step 1", "step 2", "step 3"]


def a_silent_job_is_given_up():
    usual, grace = process_module.PROGRESS_EVERY_S, process_module.GRACE_S["job"]
    process_module.PROGRESS_EVERY_S = 0.5  # shortened for the check, with its cancel's grace
    process_module.GRACE_S["job"] = 0.5
    try:
        h = ready("--silent-job")
        try:
            h._process(PID).call("job:quiet", {}, 30, job=True)
            raise AssertionError("a silent job went on")
        except PluginError as e:
            assert e.kind == "timeout" and "said nothing" in str(e), e
    finally:
        process_module.PROGRESS_EVERY_S, process_module.GRACE_S["job"] = usual, grace


def a_job_the_owner_cancels_keeps_its_own_report():
    h = ready("--slow-job")
    jid = h.run(PID, "quiet")["job"]
    assert wait_for(lambda: h.job(jid)["progress"] and h.job(jid)["progress"] >= 0.2, within=5)
    h.cancel(jid)
    assert wait_for(lambda: h.job(jid)["done"], within=5)
    assert "stopped after step" in h.job(jid)["result"]["message"], h.job(jid)


def shutdown_ends_the_whole_process_group():
    cases = [  # (the plugin's flags besides its child)
        ("--ignore-stdin",),  # ignores its stdin and SIGTERM: SIGKILL
        (),  # exits politely, leaving its child behind: the child ends too
    ]
    assert cases
    for flags in cases:
        mark = SCRATCH / f"child-{time.time_ns()}"
        h = ready(*flags, "--child", str(mark))
        proc = h._process(PID)
        assert wait_for(lambda: mark.exists() and mark.read_text(), within=5)
        child, parent = int(mark.read_text()), proc.proc.pid
        t = time.monotonic()
        proc.stop()
        assert time.monotonic() - t < process_module.GRACE_S["quick"] + 2 * process_module.KILL_WAIT_S + 2
        assert wait_for(lambda: not alive(parent) and not alive(child), within=5), (flags, "the plugin and its child")


def shutdown_gives_a_running_job_its_longer_grace():
    usual = dict(process_module.GRACE_S)
    process_module.GRACE_S.update(quick=0.2, job=2.0)  # shortened for the check (read at each stop)
    try:
        cases = [  # (a job running?, exits on its own (its "bye") before the host ends it?)
            (True, True),
            (False, False),
        ]
        assert cases
        for job, polite in cases:
            bye = SCRATCH / f"bye-{time.time_ns()}"
            h = ready("--slow-job", "--linger", "0.8", "--bye", str(bye))
            proc = h._process(PID)
            if job:
                h.run(PID, "quiet")
                assert wait_for(lambda: proc.jobs_running, within=3)
            proc.stop()
            assert bye.exists() == polite, (job, bye.exists())
    finally:
        process_module.GRACE_S.update(usual)


def the_ssh_agent_goes_only_to_a_plugin_that_declares_a_board():
    cases = [  # (its devices, gets the agent?)
        (["board:example"], True),
        ([], False),
        (["mic"], False),
    ]
    assert cases
    usual = os.environ.get("SSH_AUTH_SOCK")
    os.environ["SSH_AUTH_SOCK"] = "/tmp/agent-check.sock"
    try:
        for devices, gets in cases:
            seen = SCRATCH / f"env-{time.time_ns()}.json"
            h = ready("--env", str(seen), devices=devices)
            h.page(PID)
            assert ("SSH_AUTH_SOCK" in json.loads(seen.read_text())) == gets, devices
    finally:
        if usual is None:
            os.environ.pop("SSH_AUTH_SOCK", None)
        else:
            os.environ["SSH_AUTH_SOCK"] = usual


def a_plugin_gets_only_the_guidelines_environment():
    seen = SCRATCH / f"env-{time.time_ns()}.json"
    os.environ["ANTHROPIC_API_KEY"] = "a-key-the-plugin-must-not-see"
    try:
        h = ready("--env", str(seen))
        h.page(PID)
    finally:
        del os.environ["ANTHROPIC_API_KEY"]
    env = json.loads(seen.read_text())
    assert set(env) <= {"PATH", "HOME", "LANG", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "WAUDIO_HUB_URL", "SSH_AUTH_SOCK",
                        "WAUDIO_PLUGIN_DIR", "WAUDIO_PLUGIN_DATA", "WAUDIO_APP", "PWD", "SHLVL", "_",
                        "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}, sorted(env)  # (the last five: added by the OS)
    assert not any("TOKEN" in k for k in env), "its token is never in its environment (others could read it there)"
    assert env["WAUDIO_PLUGIN_DATA"].startswith(str(SCRATCH)) and "ANTHROPIC_API_KEY" not in env
    prefix = env["PYTHONPYCACHEPREFIX"]  # the host's own, fresh for this run: nothing the plugin wrote is read from it
    assert not prefix.startswith(env["WAUDIO_PLUGIN_DATA"]) and not prefix.startswith(env["WAUDIO_PLUGIN_DIR"]), prefix
    h.close()
    assert wait_for(lambda: not os.path.exists(prefix), within=5), "its run's folder removed when it ended"


def a_plugin_that_never_runs_leaves_no_folder_behind():
    """Its run names a program that isn't there: the start fails plainly, and the empty compiled-file folder made for
    that run is gone too (no end will come for a process that never ran)."""
    import glob, tempfile
    r = root()
    plugin(r, run=["/nonexistent/program"])
    h = host(r, hub_url="http://127.0.0.1:9")
    h.approve(PID)
    pattern = os.path.join(tempfile.gettempdir(), "plugin-pyc-*")
    before = set(glob.glob(pattern))
    for _ in range(3):  # the owner tries again
        try:
            h.page(PID)
            raise AssertionError("started")
        except PluginError:
            pass
    assert set(glob.glob(pattern)) - before == set(), set(glob.glob(pattern)) - before


def a_plugins_compiled_files_are_set_aside_when_it_starts():
    """Whatever its own __pycache__ holds (a run by hand, or a file planted there after approval) never runs: a start
    sets it aside (here, with no Trash command: into its data folder); one that can't be set aside refuses the start
    plainly."""
    r = root()
    folder = plugin(r)
    (folder / "helper.py").write_text("print('approved')")
    h = host(r, hub_url="http://127.0.0.1:9")
    h.approve(PID)
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "helper.cpython-313.pyc").write_bytes(b"planted")
    h.page(PID)  # a start
    data = h.folder / "data" / PID
    assert not (folder / "__pycache__").exists() and list((data / ".old-pycache").rglob("*.pyc")), "set aside, kept"
    h.close()
    h2 = host(r, hub_url="http://127.0.0.1:9", folder=h.folder)  # the same host folder: approved, the same data
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "helper.cpython-313.pyc").write_bytes(b"planted again")
    (data / ".old-pycache").rename(data / "kept-aside")
    (data / ".old-pycache").write_text("in the way")  # nowhere to set it aside
    try:
        h2.page(PID)
        raise AssertionError("started with its __pycache__ in place")
    except PluginError as e:
        assert e.kind == "not_ready" and "couldn't be set aside" in str(e), e
    finally:
        h2.close()


try:
    timed(a_plugin_that_never_says_hello_is_ended_and_told)
    timed(a_call_past_its_limit_is_cancelled_by_the_ladder)
    timed(a_jobs_progress_arrives_as_it_goes)
    timed(a_silent_job_is_given_up)
    timed(a_job_the_owner_cancels_keeps_its_own_report)
    timed(shutdown_ends_the_whole_process_group)
    timed(shutdown_gives_a_running_job_its_longer_grace)
    timed(a_plugin_gets_only_the_guidelines_environment)
    timed(a_plugins_compiled_files_are_set_aside_when_it_starts)
    timed(a_plugin_that_never_runs_leaves_no_folder_behind)
    timed(the_ssh_agent_goes_only_to_a_plugin_that_declares_a_board)
finally:
    stop_all()
print("plugin process checks: ok")
