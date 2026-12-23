#!/usr/bin/env python3
"""The plugin host (backend/waudio/plugins/host.py, manifest.py; docs/plugins.md): with no plugin folder there are no
plugins; a manifest with a mistake is refused with a reason that names it before any of its code runs (and one for
another guideline version is skipped), and a folder that can't be read is listed, never a crash; its texts may come
from strings.json; a plugin runs only once the owner approved it as it is now; a change to its files needs a new
approval, even one made after the last scan; its hub caller gets the uses the owner granted (an optional one can be
declined); one process at a time, however many calls ask at once; an action that changes something needs the owner's
yes (unless the owner said "always"), and an audible one is refused in quiet hours; a wrong quiet_hours is refused,
never "never quiet"; a plugin that keeps crashing (exiting, or hanging) is turned off, goes on the owner's list, and
stays off across a restart until the owner turns it on; the owner's settings reach the plugin, checked against its
schema; a problem fixed leaves the owner's list.

  python3 backend/tests/test_plugins_host.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from waits import SLOW
import json, os, shutil, subprocess, tempfile, threading, time
from pathlib import Path
from modelserver_kit import alive, timed, wait_for
from plugin_kit import SCRATCH, at, core_with_parts, host, plugin, root, small_hub, stop_all
from waudio.plugins import host as host_module
from waudio.plugins import manifest as manifest_module
from waudio.plugins.manifest import ManifestError, load
from waudio.plugins.process import PluginError


def no_plugin_folder_means_no_plugins():
    h = host_module.PluginHost(host_module.Policy([]), root())
    assert h.scan() == [] and h.problems == []


def a_manifest_mistake_is_refused_with_a_reason_that_names_it():
    cases = [  # (a change to a good manifest (None: the key taken out), words the reason must hold)
        ({"timeout_s": 600}, ["timeout_s"]),  # a plugin-set time limit: not its to set
        ({"description": None}, ["missing", "description"]),
        ({"private": None}, ["missing", "private"]),
        ({"actions": [{"id": "x", "label": "X", "kind": "action", "audible": False, "changes_state": False,
                       "timeout": 5}]}, ["action"]),  # an unknown key in one
        ({"actions": [{"id": "x", "label": "X", "kind": ["action"], "audible": False, "changes_state": False}]},
         ["kind"]),  # a kind that isn't even text
        ({"actions": 5}, ["actions"]),
        ({"name": "@title"}, ["@title", "strings.json"]),  # a text from strings.json that isn't there
        ({"settings": {"k": {"type": "number", "default": True}}}, ["k"]),  # true is no number
        ({"settings": {"k": {"type": "string", "default": "c", "enum": ["a", "b"]}}}, ["k", "enum"]),
        ({"id": "Bad ID"}, ["id"]),
        ({"version": "1.0"}, ["version"]),
        ({"run": None}, ["missing", "run"]),
        ({"id": "a" * 42}, ["id", "41"]),  # its hub caller's name must fit
        ({"run": "python3 plugin.py"}, ["run"]),
        ({"devices": ["audio"]}, ["devices", "audio"]),  # never one coarse "audio" grant
        ({"uses": {"required": ["camera"]}}, ["uses"]),
        ({"actions": [{"id": "x", "label": "X", "kind": "action"}]}, ["x", "audible", "changes_state"]),
        ({"actions": [{"id": "x", "label": "X", "kind": "daemon", "audible": False, "changes_state": False}]},
         ["daemon"]),
        ({"settings": {"k": {"type": "colour"}}}, ["k"]),
        ({"settings": {"k": {"type": "number", "format": "hosts"}}}, ["k", "format"]),  # hosts are text
        ({"settings": {"k": {"type": "string", "format": "colours"}}}, ["k", "format"]),
        ({"settings": {"k": {"type": "string", "format": "hosts", "enum": ["a"]}}}, ["k", "format"]),
    ]
    assert cases
    for change, words in cases:
        r = root()
        folder = plugin(r)
        m = json.loads((folder / "waudio-plugin.json").read_text())
        m.update({k: v for k, v in change.items() if v is not None})
        for k in [k for k, v in change.items() if v is None]:
            m.pop(k, None)
        (folder / "waudio-plugin.json").write_text(json.dumps(m))
        try:
            load(folder)
            raise AssertionError(f"accepted: {change}")
        except ManifestError as e:
            assert all(w in str(e) for w in words), (change, str(e))
        h = host(r)
        assert h.list() == [] and len(h.problems) == 1, (change, h.problems)


def a_plugin_for_another_guideline_is_skipped():
    r = root()
    plugin(r, waudio_api=">=2")
    h = host(r)
    assert h.list() == [] and "guideline" in h.problems[0]["why"], h.problems


def a_folder_that_cant_be_read_is_listed_never_a_crash():
    r = root()
    locked = r / "locked"
    locked.mkdir()
    os.chmod(locked, 0)
    try:
        h = host(locked)
        assert h.list() == [] and "can't be read" in h.problems[0]["why"], h.problems
    finally:
        os.chmod(locked, 0o700)


def a_plugins_texts_may_come_from_its_strings_file():
    r = root()
    folder = plugin(r, name="@title")
    (folder / "strings.json").write_text(json.dumps({"title": "Stand-in from strings"}))
    h = host(r)
    assert h.list()[0]["name"] == "Stand-in from strings", h.problems


def a_plugin_runs_only_once_the_owner_approved_it():
    r = root()
    plugin(r)
    h = host(r)
    pid = "tests.standin"
    assert h.state(pid) == "needs approval"
    try:
        h.page(pid)
        raise AssertionError("ran before its approval")
    except PluginError as e:
        assert e.kind == "denied"
    h.approve(pid)
    assert h.page(pid)["rows"][0]["value"] == "fine"


def a_change_needs_a_new_approval():
    cases = [  # (scanned again after the change?)
        True,
        False,  # changed after the last scan: its start checks the files again
    ]
    assert cases
    for rescanned in cases:
        r = root()
        folder = plugin(r)
        h = host(r)
        pid = "tests.standin"
        h.approve(pid)
        (folder / "extra.txt").write_text("a new file")  # an update the owner hasn't seen
        if rescanned:
            h.scan()
        try:
            h.page(pid)
            raise AssertionError("ran after a change the owner didn't approve")
        except PluginError as e:
            assert e.kind == "denied" and "changed" in str(e), (rescanned, str(e))
        assert h.state(pid) == "changed"
        h.approve(pid)
        assert h.page(pid)["title"] == "Stand-in"


def its_hub_caller_gets_what_the_owner_granted():
    r = root()
    plugin(r, uses=["llm"], optional=["tts", "speak"])
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid, decline=["speak"])
    c = {x["name"]: x for x in hub.callers.list()}[f"plugin.{pid}"]
    assert c["kind"] == "plugin" and c["services"] == ["llm", "tts"], c  # never speak: declined
    assert c["daily_calls"] == host_module.DAILY_CALLS, c
    try:
        h.approve(pid, decline=["llm"])
        raise AssertionError("declined a required use")
    except PluginError as e:
        assert e.kind == "user"


def one_process_however_many_calls_ask_at_once():
    r = root()
    starts = SCRATCH / f"starts-{time.time_ns()}"
    plugin(r, flags=("--starts", str(starts)))
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    callers = [threading.Thread(target=h.page, args=(pid,)) for _ in range(4)]
    for t in callers:
        t.start()
    for t in callers:
        t.join(20)
    assert len(starts.read_text().split()) == 1, starts.read_text()


def the_owners_gates_decide():
    cases = [  # (action, the owner's yes, always allowed, time of day, quiet hours, refused?)
        ("change", False, False, at(12), "23:30-08:00", True),
        ("change", True, False, at(12), "23:30-08:00", False),
        ("change", False, True, at(12), "23:30-08:00", False),
        ("loud", False, False, at(23, 45), "23:30-08:00", True),
        ("loud", False, False, at(7, 59), "23:30-08:00", True),
        ("loud", False, False, at(8), "23:30-08:00", False),
        ("loud", False, False, at(3), "00:00-00:00", False),  # no quiet hours
    ]
    assert cases
    for action, yes, always, when, quiet, refused in cases:
        r = root()
        plugin(r)
        h = host(r, quiet=quiet, local_time=when, always=[f"tests.standin:{action}"] if always else [])
        h.approve("tests.standin")
        got = h.gate("tests.standin", action, yes)
        assert (got is not None) == refused, (action, yes, always, quiet, got)


def crash_until_off(h, pid):
    usual = host_module.RESTART_AFTER_S
    host_module.RESTART_AFTER_S = 0.0  # shortened for the check (read at each crash)
    crashes = host_module.CRASHES
    assert crashes > 1, crashes
    try:
        for n in range(1, crashes + 1):
            try:
                h.page(pid)
            except PluginError:
                pass
            # counted, not just ended: a next call before its exit is handled would start a new process, and the old
            # one's crash would then go uncounted (a loaded machine)
            assert wait_for(lambda: len(h.plugins[pid].crashes) >= n, within=10), (n, h.plugins[pid].crashes)
    finally:
        host_module.RESTART_AFTER_S = usual


def a_crash_whose_end_is_slow_to_handle_still_counts():
    """A crash takes its process group with it before the host hears of it (a child left behind: seconds). A call in
    that moment must not start a new process, or the old one's end comes late, its crash goes uncounted and a plugin
    that dies on every call never gets turned off."""
    from waudio.plugins import process as process_module
    r = root()
    plugin(r, flags=("--crash",))
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid)
    usual_kill, usual_after = process_module.PluginProcess._kill_group, host_module.RESTART_AFTER_S
    process_module.PluginProcess._kill_group = lambda self, proc: (time.sleep(1.0), usual_kill(self, proc))
    host_module.RESTART_AFTER_S = 0.0
    try:
        end = time.monotonic() + 60
        while h.state(pid) != "off" and time.monotonic() < end:  # calls one after another, never waiting for a count
            try:
                h.page(pid)
            except PluginError:
                pass
            time.sleep(0.05)
        assert h.state(pid) == "off", (h.state(pid), h.plugins[pid].crashes)
    finally:
        process_module.PluginProcess._kill_group = usual_kill
        host_module.RESTART_AFTER_S = usual_after


def a_plugin_that_keeps_crashing_waits_between_starts_is_turned_off_and_listed():
    r = root()
    plugin(r, flags=("--crash",))
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid)
    usual = host_module.RESTART_AFTER_S
    host_module.RESTART_AFTER_S = 1.5  # the wait after a crash: long enough to see, short enough to wait out
    try:
        try:
            h.page(pid)
        except PluginError:
            pass
        assert wait_for(lambda: h.plugins[pid].crashes, within=3)
        try:
            h.page(pid)
            raise AssertionError("started again at once")
        except PluginError as e:
            assert e.kind == "not_ready" and "starts again" in str(e), e
        time.sleep(1.6)
    finally:
        host_module.RESTART_AFTER_S = usual
    crash_until_off(h, pid)
    assert wait_for(lambda: h.state(pid) == "off", within=10), h.state(pid)  # (a crash is counted on its watcher thread)
    assert f"plugin-{pid}" in {i["key"] for i in hub.attention.list()}, "listed by the time it shows off"
    try:
        h.page(pid)
        raise AssertionError("ran while turned off")
    except PluginError as e:
        assert e.kind == "denied"


# own test: a different fixture: hosts one after another on one state folder (the app started again), where the checks it would join each use one host on a fresh folder
def off_stays_off_across_a_restart_until_the_owner_turns_it_on_and_a_damaged_record_is_kept():
    r = root()
    plugin(r)
    folder = Path(SCRATCH) / f"host-{time.time_ns()}"
    h = host(r, folder=folder)
    pid = "tests.standin"
    h.approve(pid)
    h.turn_off(pid)
    again = host(r, folder=folder)  # the app started again
    assert again.state(pid) == "off"
    again.turn_on(pid)
    assert again.state(pid) == "ready" and again.page(pid)["title"] == "Stand-in"
    again.turn_off("tests.standin")  # (the owner's record damaged between two hosts on one folder)
    (folder / "owner.json").write_text("{damaged")
    hub = small_hub()
    third = host(r, folder=folder, hub=hub)  # the app started again
    assert third.state("tests.standin") == "off", "an off never comes back on"
    assert "plugins-records" in {i["key"] for i in hub.attention.list()}
    try:
        third.turn_on("tests.standin")
    except PluginError:
        pass
    assert (folder / "owner.json").read_text() == "{damaged", "the owner's record kept as it was"


def a_call_that_hangs_counts_as_a_crash():
    r = root()
    plugin(r, flags=("--hang",))
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    usual = dict(manifest_module.KINDS)
    manifest_module.KINDS["action"] = 0.3  # shortened for the check (read at each call)
    try:
        try:
            h.run(pid, "slow")
            raise AssertionError("a hung call answered")
        except PluginError as e:
            assert e.kind == "timeout", e.kind
    finally:
        manifest_module.KINDS.update(usual)
    assert len(h.plugins[pid].crashes) == 1, h.plugins[pid].crashes


def a_wrong_plugins_setting_is_refused_by_name():
    cases = [  # ([plugins], the key its reason names)
        ({"quiet_hours": "25:00-08:00"}, "quiet_hours"),
        ({"quiet_hours": "always"}, "quiet_hours"),  # never "never quiet"
        ({"dirs": "~/plugins"}, "dirs"),  # one folder written as text: never each of its letters
        ({"idle_stop_s": -1}, "idle_stop_s"),
        ({"idle_stop_s": True}, "idle_stop_s"),
        ({"daily_calls": -5}, "daily_calls"),
    ]
    assert cases
    for table, key in cases:
        try:
            host_module.Policy.from_table({"dirs": ["x"], **table})
            raise AssertionError(f"took {table!r}")
        except ValueError as e:
            assert key in str(e), (table, str(e))


def the_owners_cancel_that_ends_a_plugin_cleans_up_without_a_crash():
    from waudio.plugins import process as process_module
    r = root()
    plugin(r, flags=("--lease", "speaker", "--silent-job"), devices=["speaker"])
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid)
    usual = process_module.GRACE_S["job"]
    process_module.GRACE_S["job"] = 0.3  # shortened for the check (read at each cancel)
    try:
        assert h.run(pid, "lease")["ok"] and h.devices.holder_of("speaker") == f"plugin.{pid}"
        token = h.plugins[pid].token
        jid = h.run(pid, "quiet")["job"]
        time.sleep(0.2)
        h.cancel(jid)  # it ignores its cancel: ended by the ladder
        assert wait_for(lambda: h.job(jid)["done"], within=10)
    finally:
        process_module.GRACE_S["job"] = usual
    assert wait_for(lambda: h.devices.holder_of("speaker") is None, within=3), "its lease ended with it"
    assert hub.callers.who(token) is None, "its token ended with it"
    assert h.plugins[pid].crashes == [], "the owner's cancel is no crash"


def a_crash_voids_its_token():
    r = root()
    hello = SCRATCH / f"hello-{time.time_ns()}"
    plugin(r, flags=("--crash", "--hello-to", str(hello)))
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid)
    try:
        h.page(pid)
    except PluginError:
        pass
    token = json.loads(hello.read_text())["token"]
    assert token and wait_for(lambda: hub.callers.who(token) is None, within=3), "a crashed run's token still works"


def a_crash_is_seen_at_once_though_a_child_holds_its_output():
    r = root()
    mark = SCRATCH / f"child-{time.time_ns()}"
    plugin(r, flags=("--crash", "--child", str(mark)))
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    h._process(pid)
    assert wait_for(lambda: mark.exists() and mark.read_text(), within=5)
    child = int(mark.read_text())
    t = time.monotonic()
    try:
        h.page(pid)
        raise AssertionError("a crashed plugin answered")
    except PluginError:
        pass
    assert time.monotonic() - t < 3, "waited on the child's open pipe"
    assert wait_for(lambda: h.plugins[pid].crashes, within=3), "the crash was counted"
    assert wait_for(lambda: not alive(child), within=5), "its leftover child ended with it"


def forgetting_a_plugin_forgets_what_the_owner_decided_for_it():
    r = root()
    plugin(r, devices=["mic"], settings={"greeting": {"type": "string", "title": "Greeting", "default": "Hi"}})
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    h.grant(pid, "mic-exclusive", "always")
    h.set_settings(pid, {"greeting": "Morning"})
    h.forget(pid)
    h.approve(pid)
    mine = h.list()[0]
    assert mine["grants"] == {} and mine["values"] == {"greeting": "Hi"}, mine


def a_pipe_in_a_plugins_folder_never_hangs_the_scan():
    r = root()
    folder = plugin(r)
    os.mkfifo(folder / "a-pipe")
    t = time.monotonic()
    h = host(r)
    assert time.monotonic() - t < 3 and [p["id"] for p in h.list()] == ["tests.standin"], h.problems


# own test: a different hub: its callers file is damaged before the host is made (the host takes its hub when it is built), so it can't share the host the approvals use
def a_damaged_callers_file_stops_an_approval_and_stays_as_it_was():
    from waudio.hub.callers import Callers
    r = root()
    plugin(r)
    hub = small_hub()
    hub.callers.path.parent.mkdir(parents=True, exist_ok=True)
    hub.callers.path.write_text("{not json")
    hub.callers = Callers(hub.callers.path)
    h = host(r, hub=hub)
    try:
        h.approve("tests.standin")
        raise AssertionError("approved over a damaged callers file")
    except PluginError as e:
        assert e.kind == "not_ready", e
    assert hub.callers.path.read_text() == "{not json", "the owner's file kept as it was"


def a_plugin_busy_with_a_call_is_never_stopped_as_idle():
    r = root()
    plugin(r, flags=("--polite",))
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    usual = dict(manifest_module.KINDS)
    manifest_module.KINDS["action"] = 1.5  # shortened for the check (read at each call)
    try:
        call = threading.Thread(target=lambda: h._process(pid) and _try(h.run, pid, "slow"), daemon=True)
        call.start()
        assert wait_for(lambda: h.plugins[pid].process and h.plugins[pid].process.pending, within=5)
        h.policy.idle_stop_s = 0.01
        time.sleep(0.05)
        h.stop_idle()
        assert h.plugins[pid].process.running, "stopped mid-call"
        call.join(10)
    finally:
        manifest_module.KINDS.update(usual)


def _try(f, *a):
    try:
        return f(*a)
    except PluginError:
        return None


def the_fingerprint_refuses_a_folder_changed_since_it_was_listed_and_ignores_what_finder_writes_but_counts_a_link():
    """A folder changed since the owner saw it is refused; Finder's files and Python's compiled file for the plugin's own
    source are no change; a folder the plugin links to isn't its own, so a compiled file there is part of the fingerprint."""
    import tempfile
    r = root()
    folder = plugin(r)
    shared = Path(tempfile.mkdtemp())  # outside the plugin's own folder, linked into it, with compiled files in it
    (shared / "util.py").write_text("print('shared')")
    (shared / "__pycache__").mkdir()
    (shared / "__pycache__" / "util.cpython-313.pyc").write_bytes(b"\x00one")
    (folder / "vendor").symlink_to(shared, target_is_directory=True)
    h = host(r)
    (folder / "new.py").write_text("print('changed after the owner looked')")
    try:
        h.approve("tests.standin")
        raise AssertionError("approved what the owner hadn't seen")
    except PluginError as e:
        assert e.kind == "user" and "listed" in str(e), e
    h.scan()
    assert h.approve("tests.standin") == "ready"
    (folder / ".DS_Store").write_bytes(b"\0Bud1")  # what Finder writes never changes a plugin
    (folder / "._waudio-plugin.json").write_bytes(b"\0\5\26\7")  # beside its file: Finder's
    h.scan()
    assert h.state("tests.standin") == "ready"
    (folder / "helper.py").write_text("print('its source')")  # a source of its own (approved again below)
    h.scan(); h.approve("tests.standin")
    (folder / "__pycache__").mkdir()  # its code run once by hand: Python's compiled file for that source
    (folder / "__pycache__" / "helper.cpython-313.pyc").write_bytes(b"\x00compiled")
    h.scan()
    assert h.state("tests.standin") == "ready", "never read by the host: not a change"
    (folder / "__pycache__" / "tool.sh").write_text("echo not compiled")  # anything else there: a change
    h.scan()
    assert h.state("tests.standin") == "changed"
    (folder / "__pycache__" / "tool.sh").rename(folder / "tool.sh.old")  # (out of the way again)
    h.scan(); h.approve("tests.standin")
    (folder / "._payload.py").write_text("print('a file of its own')")  # alone: the plugin's, and a change
    h.scan()
    assert h.state("tests.standin") == "changed"
    (folder / "._payload.py").unlink()  # (put back: the approved state again, then a compiled file through the link)
    h.scan(); assert h.approve("tests.standin") == "ready"
    (shared / "__pycache__" / "util.cpython-313.pyc").write_bytes(b"\x00planted")
    h.scan()
    assert h.state("tests.standin") == "changed"


def a_page_is_rebuilt_in_waudios_shape():
    cases = [  # (a plugin's answer, what the page gets, or None: refused)
        ({"title": "T", "rows": [{"label": "a", "value": 1, "tone": "ok", "html": "<b>x</b>"}], "script": "x"},
         {"title": "T", "rows": [{"label": "a", "value": "1", "tone": "ok"}], "groups": []}),
        ({"title": "T", "groups": [{"title": "g", "rows": [], "groups": [{"title": "inner"}]}]}, None),
        ({"title": "T", "rows": [{"label": "a", "value": "x" * 1000}]},
         {"title": "T", "rows": [{"label": "a", "value": "x" * host_module.MOST["value"], "tone": "info"}], "groups": []}),
        ({"title": "T", "rows": [{"label": "a"}] * (host_module.MOST["rows"] + 1)}, None),
        ({"title": 5}, None),
    ]
    assert cases
    for answer, page in cases:
        try:
            got = host_module.check_page(answer)
        except ValueError:
            got = None
        assert got == page, (answer, got)


def a_plugins_page_in_another_shape_is_refused_plainly():
    r = root()
    plugin(r, flags=("--bad-page",))
    h = host(r)
    h.approve("tests.standin")
    try:
        h.page("tests.standin")
        raise AssertionError("showed a page in another shape")
    except PluginError as e:
        assert e.kind == "fatal" and "shape" in str(e), e


# own test: a different clock: a fake one moved by hand between crashes, to show the window that counts them (the real clock can't be made to)
def only_crashes_close_together_turn_a_plugin_off():
    r = root()
    plugin(r, flags=("--crash",))
    now = [1000.0]
    h = host(r, clock=lambda: now[0])
    pid = "tests.standin"
    h.approve(pid)
    crashes = host_module.CRASHES
    assert crashes > 1, crashes  # the first and last crash a window apart needs two at least
    for _ in range(crashes):
        now[0] += host_module.CRASH_WINDOW_S / (host_module.CRASHES - 1) + 1  # the first and last: over a window apart
        try:
            h.page(pid)
        except PluginError:
            pass
        assert wait_for(lambda: not h.plugins[pid].process.running, within=3)
    assert h.state(pid) == "ready", "crashes spread out never add up to the budget"


def the_owners_settings_reach_the_plugin_checked_and_a_hosts_setting_keeps_its_format():
    cases = (  # (the setting a plugin declares, a wrong value it must refuse (None: no such), the value set and what the plugin gets)
        ({"greeting": {"type": "string", "title": "Greeting", "default": "Hi"}}, {"greeting": 5}, {"greeting": "Good morning"}),
        ({"sites": {"type": "string", "title": "Sites", "default": "", "format": "hosts"}}, None, {"sites": "*, wikipedia.org"}),
    )
    assert cases
    for declared, wrong, value in cases:
        r = root()
        env = SCRATCH / f"env-{time.time_ns()}"
        plugin(r, flags=("--hello-to", str(env)), settings=declared)
        h = host(r)
        pid = "tests.standin"
        h.approve(pid)
        if wrong:
            try:
                h.set_settings(pid, wrong)
                raise AssertionError("took a number for text")
            except PluginError as e:
                assert e.kind == "user"
        else:  # a `hosts`-format setting: how it is listed
            listed = next(p for p in h.list() if p["id"] == pid)
            assert listed["settings"]["sites"]["format"] == "hosts", listed["settings"]
        h.set_settings(pid, value)
        h.page(pid)
        assert json.loads(env.read_text())["settings"] == value, env.read_text()


def a_problem_fixed_leaves_the_owners_list():
    r = root()
    folder = plugin(r, version="1.0")  # a mistake
    hub = small_hub()
    h = host(r, hub=hub)
    assert len(hub.attention.list()) == 1
    m = json.loads((folder / "waudio-plugin.json").read_text())
    m["version"] = "1.0.0"
    (folder / "waudio-plugin.json").write_text(json.dumps(m))
    h.scan()
    assert hub.attention.list() == [], hub.attention.list()


# --- plan 8: a plugin's part of Waudio for Chrome ---

CORE = Path(__file__).resolve().parents[2] / "browser"
GOOD_PART = {"tab": {"label": "Mine", "page": "tab.html"}, "background": "background.js"}
PART_FILES = {"tab.html": "<p>mine</p>", "background.js": "export function start(ctx) {}\n", "c.js": "1;\n",
              "r.json": "[]"}


def with_part(r, pid, part=None, files=None, run=True, **over):
    """A stand-in plugin with an extension part (its part.json and files in extension/)."""
    folder = plugin(r, pid, **over)
    ext = folder / "extension"
    ext.mkdir(exist_ok=True)
    for name, text in {**PART_FILES, **(files or {})}.items():
        (ext / name).write_text(text)
    (ext / "part.json").write_text(json.dumps(GOOD_PART if part is None else part))
    m = json.loads((folder / "waudio-plugin.json").read_text())
    m["extension"] = "extension/part.json"
    if not run:
        m.pop("run")
        m["actions"] = []
    (folder / "waudio-plugin.json").write_text(json.dumps(m))
    return folder


def a_part_mistake_is_refused_with_a_reason_that_names_it():
    cases = [  # (a change to a good part.json (None: taken out), files to add, the plugin runs?, words the reason holds)
        ({"key": "MIIB"}, {}, True, ["key"]),  # the extension's identity is core's
        ({"action": {"default_popup": "x.html"}}, {}, True, ["action"]),  # a second popup
        ({"background": ["background.js", "c.js"]}, {}, True, ["background"]),  # a second background
        ({"background": "../escape.js"}, {}, True, ["background", "inside"]),
        ({"background": "gone.js"}, {}, True, ["gone.js"]),
        ({"background": "link.js"}, {"link.js": "->"}, True, ["link.js", "outside"]),  # a link out of the part
        ({"permissions": ["nativeMessaging"]}, {}, True, ["nativeMessaging", "native"]),
        ({"permissions": ["background"]}, {}, True, ["background"]),
        ({"tab": {"label": "x" * 30, "page": "tab.html"}}, {}, True, ["label"]),
        ({"rules": [{"id": "a", "path": "r.json", "enabled": True}, {"id": "a", "path": "r.json", "enabled": True}]},
         {}, True, ["rule set id", "'a'"]),
        ({"inbound": "none"}, {"background.js": "chrome.runtime.onMessage.addListener(() => {});"}, True,
         ["inbound", "runtime.onMessage"]),  # it said nothing reaches it: no listener of its own
        ({"background": None, "dynamic_rules": 10}, {}, True, ["background"]),
        ({"native": True}, {}, False, ["native", "run"]),  # its messages need a process to answer them
        ({"content_scripts": [{"matches": ["<all_urls>"], "js": ["c.js"], "world": "SHADOW"}]}, {}, True, ["world"]),
        ({"tab": None, "background": None}, {}, True, ["adds"]),  # a part that adds nothing
        ({"background": "tools/bg.js"}, {"tools/bg.js": "export function start() {}"}, True, ["tools/bg.js", "leaves out"]),
        ({"tab": {"label": "T", "page": "node_modules/t.html"}}, {"node_modules/t.html": "<p>"}, True, ["leaves out"]),
    ]
    assert cases
    for change, files, run, words in cases:
        r = root()
        part = {**GOOD_PART, **{k: v for k, v in change.items() if v is not None}}
        for k in [k for k, v in change.items() if v is None]:
            part.pop(k, None)
        folder = with_part(r, "tests.part", part, run=run)
        for name, text in files.items():
            (folder / "extension" / name).parent.mkdir(parents=True, exist_ok=True)
            if text == "->":
                (folder / "extension" / name).symlink_to(Path(tempfile.mkdtemp(dir=SCRATCH)) / "outside.js")
                (folder / "extension" / name).resolve().write_text("1;")
            else:
                (folder / "extension" / name).write_text(text)
        try:
            load(folder)
            raise AssertionError(f"accepted: {change}")
        except ManifestError as e:
            assert all(w in str(e) for w in words), (change, str(e))
        h = host(r)
        assert h.list() == [] and len(h.problems) == 1, (change, h.problems)
    for label in ("Allow once", "allow", " Deny "):  # a remember button that reads like the dialog's own
        r = root()
        folder = plugin(r, "tests.look")
        m = json.loads((folder / "waudio-plugin.json").read_text())
        m["actions"] = [dict(a, remember=label) if a.get("changes_state") else a for a in m["actions"]]
        assert any("remember" in a for a in m["actions"]), m["actions"]
        (folder / "waudio-plugin.json").write_text(json.dumps(m))
        try:
            load(folder)
            raise AssertionError(f"remember {label!r} accepted")
        except ManifestError as e:
            assert "reads like" in str(e), str(e)
    r = root()  # an extension-only plugin (no run) with actions: nothing would run them
    folder = with_part(r, "tests.noprocess", run=False)
    m = json.loads((folder / "waudio-plugin.json").read_text())
    m["actions"] = [{"id": "x", "label": "X", "kind": "action", "audible": False, "changes_state": False}]
    (folder / "waudio-plugin.json").write_text(json.dumps(m))
    try:
        load(folder)
        raise AssertionError("actions with no run accepted")
    except ManifestError as e:
        assert "actions" in str(e) and "run" in str(e), str(e)


def an_extension_only_plugin_has_no_process():
    r = root()
    with_part(r, "tests.tabonly", run=False)
    h = host(r)
    [p] = h.list()
    assert p["process"] is False and p["actions"] == [] and "a tab “Mine”" in p["extension"], p
    h.approve("tests.tabonly")
    assert h.state("tests.tabonly") == "ready" and [x[0] for x in h.parts()] == ["tests.tabonly"]
    try:
        h.page("tests.tabonly")
        raise AssertionError("a page from a plugin with no process")
    except PluginError as e:
        assert e.kind == "not_ready" and "no process" in str(e), str(e)


def waudio_for_chrome_holds_only_the_approved_parts_in_their_order():
    from waudio.plugins.assemble import assemble
    r = root()
    alpha = with_part(r, "tests.alpha", {**GOOD_PART, "rules": [{"id": "ads", "path": "r.json", "enabled": True}],
                                         "permissions": ["declarativeNetRequest", "alarms"],
                                         "host_permissions": ["<all_urls>"],
                                         "content_scripts": [{"matches": ["<all_urls>"], "js": ["c.js"]}],
                                         "dynamic_rules": 100, "session_rules": 2},
                      files={"r.json": json.dumps([{"id": 1, "action": {"type": "block"},
                                                    "condition": {"urlFilter": "ads.example"}}])})
    with_part(r, "tests.beta", {**GOOD_PART, "tab": {"label": "Beta", "page": "tab.html"}, "dynamic_rules": 50})
    with_part(r, "tests.gamma", {**GOOD_PART, "rules": [{"id": "big", "path": "big.json", "enabled": True}]},
              files={"big.json": json.dumps([{"id": i + 1, "action": {"type": "block"},
                                              "condition": {"urlFilter": f"x{i}.example"}} for i in range(30001)])})
    h = host(r)
    changed = []
    h.on_parts = lambda: changed.append(1)
    out = Path(tempfile.mkdtemp(dir=SCRATCH)) / "extension"
    assert h.parts() == []  # none approved: none assembled
    for pid in ("tests.beta", "tests.alpha", "tests.gamma"):  # the owner's order: as approved
        h.approve(pid)
    assert len(changed) == 3 and [x[0] for x in h.parts()] == ["tests.beta", "tests.alpha", "tests.gamma"]
    got = assemble(CORE, h.parts(), out)
    assert got["changed"] and got["parts"] == ["tests.beta", "tests.alpha"], got
    assert list(got["refused"]) == ["tests.gamma"] and "30000" in got["refused"]["tests.gamma"], got  # alone
    m = json.loads((out / "manifest.json").read_text())
    core = json.loads((CORE / "manifest.json").read_text())
    assert m["key"] == core["key"] and m["version"] == core["version"]  # the same extension: its id stays
    assert {"declarativeNetRequest", "alarms"} <= set(m["permissions"])
    assert {"id": "tests.alpha/ads", "enabled": True, "path": "plugins/tests.alpha/r.json"} in \
        m["declarative_net_request"]["rule_resources"]
    assert {"matches": ["<all_urls>"], "js": ["plugins/tests.alpha/c.js"]} in m["content_scripts"]
    assert [p["id"] for p in json.loads((out / "parts.json").read_text())] == ["tests.beta", "tests.alpha"]
    js = (out / "plugins.js").read_text()
    assert "./plugins/tests.beta/background.js" in js and "./plugins/tests.alpha/background.js" in js
    assert "tests.gamma" not in js and not (out / "plugins" / "tests.gamma").exists()
    assert '"dynamic": {"first": 1, "last": 50}' in js and '"dynamic": {"first": 51, "last": 150}' in js, js
    assert '"session": {"first": 1, "last": 2}' in js
    assert (out / "background.js").read_bytes() == (CORE / "background.js").read_bytes()
    assert not assemble(CORE, h.parts(), out)["changed"]  # nothing changed: nothing rebuilt (no reload)
    h.turn_off("tests.alpha")
    assert len(changed) == 4 and [x[0] for x in h.parts()] == ["tests.beta", "tests.gamma"]
    assemble(CORE, h.parts(), out)
    # beta's dynamic rules, with no permission of its own: the copy asks Chrome for rules all the same (core has none)
    assert "declarativeNetRequest" not in json.loads((CORE / "manifest.json").read_text())["permissions"]
    assert "declarativeNetRequest" in json.loads((out / "manifest.json").read_text())["permissions"]
    bare = Path(tempfile.mkdtemp(dir=SCRATCH)) / "extension"
    assemble(CORE, [], bare)  # no part: no rules, no permission for them
    assert "declarativeNetRequest" not in json.loads((bare / "manifest.json").read_text())["permissions"]
    assert not (out / "plugins" / "tests.alpha").exists() and "tests.alpha" not in (out / "plugins.js").read_text()
    h.turn_on("tests.alpha")
    (alpha / "extension" / "tab.html").write_text("<p>changed</p>")  # changed since approved: left out
    h.scan()
    assert h.state("tests.alpha") == "changed" and "tests.alpha" not in [x[0] for x in h.parts()]
    h.forget("tests.beta")
    assert [x[0] for x in h.parts()] == ["tests.gamma"]


def the_owner_moves_a_parts_tab_and_the_place_stays():
    """Settings moves a plugin's tab earlier or later; the place stays across a restart and a new approval (after a
    change), and a plugin approved later goes after the ones the owner placed."""
    r = root()
    folders = {pid: with_part(r, pid) for pid in ("tests.one", "tests.two", "tests.three")}
    folder = Path(SCRATCH) / f"host-{time.time_ns()}"
    h = host(r, folder=folder)
    for pid in ("tests.one", "tests.two"):
        h.approve(pid)
    assert [x[0] for x in h.parts()] == ["tests.one", "tests.two"]
    changed = []
    h.on_parts = lambda: changed.append(1)
    assert h.move_part("tests.two", earlier=True) == ["tests.two", "tests.one"] and changed == [1]  # Chrome's copy again
    assert [x[0] for x in h.parts()] == ["tests.two", "tests.one"]
    assert h.move_part("tests.two", earlier=True) == ["tests.two", "tests.one"] and changed == [1]  # first already
    places = {x["id"]: x["place"] for x in h.list()}
    assert places == {"tests.two": [0, 2], "tests.one": [1, 2], "tests.three": None}, places
    assert [x[0] for x in host(r, folder=folder).parts()] == ["tests.two", "tests.one"], "the move itself is kept"
    h.approve("tests.three")  # approved later: after the placed ones
    again = host(r, folder=folder)  # the app started again
    assert [x[0] for x in again.parts()] == ["tests.two", "tests.one", "tests.three"]
    (folders["tests.two"] / "extension" / "tab.html").write_text("<p>changed</p>")  # changed, approved again: same place
    again.scan()
    again.approve("tests.two")
    assert [x[0] for x in again.parts()] == ["tests.two", "tests.one", "tests.three"]
    try:
        again.move_part("tests.nothing", earlier=False)
        raise AssertionError("a plugin with no part in the copy can't be moved")
    except PluginError as e:
        assert e.kind == "not_ready"


def a_parts_messages_reach_its_process_and_back():
    import socket
    from waudio.plugins.link import Links
    r = root()
    seen = Path(tempfile.mkdtemp(dir=SCRATCH)) / "seen.jsonl"
    with_part(r, "tests.native", {**GOOD_PART, "native": True}, flags=("--seen", str(seen)))
    with_part(r, "tests.quiet")  # a part that takes no native messages
    heard = []
    links = Links(lambda env, link: heard.append(env))
    h = host(r)
    h.links = links
    h.approve("tests.quiet")
    assert h.part_message("tests.native", {"hi": 1}) is False  # not approved: its process never starts
    h.approve("tests.native")
    ours, theirs = socket.socketpair()
    threading.Thread(target=links.attach, args=(ours,), daemon=True).start()
    theirs.settimeout(10)
    f = theirs.makefile("rb")
    assert json.loads(f.readline()) == {"ok": True}
    theirs.sendall(b'{"ch": "core", "id": 1, "body": {"cmd": "hello", "assembly": "abc", "parts": ["tests.native"]}}\n')
    theirs.sendall(b'{"ch": "plugin:tests.native", "id": 2, "body": {"from": "the part"}}\n')
    assert wait_for(lambda: heard, 5) and heard[0]["ch"] == "plugin:tests.native", heard  # (the app routes it)
    assert links.status() == [{"assembly": "abc", "parts": ["tests.native"], "app": None}]
    assert h.part_message("tests.native", {"hi": 1}) is True
    assert json.loads(f.readline()) == {"ch": "plugin:tests.native", "id": "w1", "body": {"echo": {"hi": 1}}}
    assert h.part_message("tests.quiet", {"hi": 1}) is False  # its part.json: no native
    f.close()
    theirs.close()  # Waudio for Chrome gone: the plugin hears that nothing got it
    assert wait_for(lambda: links.status() == [], 5)
    h.part_message("tests.native", {"hi": 2})
    assert wait_for(lambda: "isn't connected" in seen.read_text(), 5), seen.read_text()
    h.turn_off("tests.native")
    assert h.part_message("tests.native", {"hi": 3}) is False
    # a plugin that doesn't take its messages holds up only its own channel; a helper that stops reading never holds up
    # the app (send() returns at once; its link goes once its queue is full)
    stuck, got = threading.Event(), []
    def on_env(env, link):
        if env["ch"] == "plugin:stuck":
            stuck.wait(10)
        got.append(env["ch"])
    slow = Links(on_env)
    ours, theirs = socket.socketpair()
    theirs.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    threading.Thread(target=slow.attach, args=(ours,), daemon=True).start()
    theirs.sendall(b'{"ch": "plugin:stuck", "id": 1, "body": {}}\n{"ch": "plugin:free", "id": 2, "body": {}}\n')
    assert wait_for(lambda: got == ["plugin:free"], 5), got
    stuck.set()
    assert wait_for(lambda: sorted(got) == ["plugin:free", "plugin:stuck"], 5), got
    took, sent = time.monotonic(), []
    while time.monotonic() - took < 10 and (not sent or sent[-1]):  # nothing read on the other end
        sent.append(slow.send("plugin:free", {"pad": "x" * 100_000}))
    assert time.monotonic() - took < 5 and sent[-1] == 0 and slow.status() == [], (len(sent), time.monotonic() - took)
    theirs.close()
    # a link that goes while a channel's queue is full: that channel's receiver still ends (no thread left waiting)
    from waudio.plugins import link as link_mod
    receivers = lambda: {th for th in threading.enumerate() if th.name == "link-in"}
    before, held, entered, most = receivers(), threading.Event(), threading.Event(), link_mod.MOST_WAITING
    link_mod.MOST_WAITING = 2
    try:
        full = Links(lambda env, link: (entered.set(), held.wait(10)))
        ours, theirs = socket.socketpair()
        threading.Thread(target=full.attach, args=(ours,), daemon=True).start()
        theirs.sendall(b'{"ch": "plugin:held", "id": 0, "body": {}}\n')
        assert entered.wait(5 * SLOW)  # the first in its handler: the queue's two places are free
        mine = receivers() - before
        theirs.sendall(b"".join(b'{"ch": "plugin:held", "id": %d, "body": {}}\n' % i for i in range(1, 6)))
        time.sleep(0.3)  # (read: two waiting, the queue full, the rest dropped)
        theirs.close()
        assert wait_for(lambda: full.status() == [], 5)
    finally:
        link_mod.MOST_WAITING = most
        held.set()
    assert wait_for(lambda: not any(th.is_alive() for th in mine), 5), mine  # it ended


def a_copy_without_the_parts_runtime_assembles_no_parts():
    """The public copy has no browser/core: an approved part is never copied into a Waudio for Chrome that can't run it
    (its permissions and content scripts would come without it), and the owner is told why."""
    from types import SimpleNamespace
    from waudio import browsers
    from waudio.plugins import app as plugin_app
    r = root()
    with_part(r, "tests.alpha", {**GOOD_PART, "content_scripts": [{"matches": ["<all_urls>"], "js": ["c.js"]}]})
    h = host(r)
    h.approve("tests.alpha")
    core = Path(tempfile.mkdtemp(dir=SCRATCH)) / "browser"
    shutil.copytree(CORE, core, ignore=shutil.ignore_patterns("core", "tools", "plugins"))
    notes = {}
    hub = SimpleNamespace(attention=SimpleNamespace(set=lambda k, text, fix: notes.__setitem__(k, text),
                                                    clear=lambda k: notes.pop(k, None)))
    out = Path(tempfile.mkdtemp(dir=SCRATCH)) / "extension"
    real_out, real_core = browsers.assembled_dir, browsers.core_dir
    browsers.assembled_dir, browsers.core_dir = (lambda: out), (lambda: core)
    try:
        plugin_app.assemble_extension(SimpleNamespace(hub=hub, links=None, extension=None), h)
    finally:
        browsers.assembled_dir, browsers.core_dir = real_out, real_core
    assert not (out / "plugins" / "tests.alpha").exists(), sorted(p.name for p in out.glob("*")) if out.exists() else None
    assert "runs no plugin parts" in notes.get("plugin-part-tests.alpha", ""), notes


def the_copy_holds_only_what_was_approved():
    """A part's files changed after approval (no scan since) are never copied; files the copy is made of are checked
    against what was checked; a part's links are followed as its fingerprint follows them; Python's own cache files
    don't count as a change; an odd file name can't break the service worker's imports; regex rules count over the
    whole extension (Chrome's 1,000)."""
    from waudio.plugins.assemble import Changed, assemble, stamp_of
    r = root()
    alpha = with_part(r, "tests.alpha")
    h = host(r)
    h.approve("tests.alpha")
    out = Path(tempfile.mkdtemp(dir=SCRATCH)) / "extension"
    assert [x[0] for x in h.parts()] == ["tests.alpha"]
    (alpha / "extension" / "background.js").write_text("export function start() { /* not approved */ }\n")
    m = json.loads((alpha / "waudio-plugin.json").read_text())
    (alpha / "waudio-plugin.json").write_text(json.dumps({**m, "name": "Alpha Two"}))
    assert h.parts() == [] and "changed" in h.part_problems["tests.alpha"]  # read anew: no scan needed to see it
    try:  # and the owner can't approve what Settings still shows from before (the listing is the old one)
        h.approve("tests.alpha")
        raise AssertionError("approved a plugin that changed since it was listed")
    except PluginError:
        pass
    h.scan()  # the next scan reads it whole: its new manifest, shown as changed
    assert h.state("tests.alpha") == "changed" and h.plugins["tests.alpha"].m.name == "Alpha Two"
    h.approve("tests.alpha")
    [(pid, name, part, files)] = h.parts()
    first = assemble(CORE, [(pid, name, part, files)], out)
    (alpha / "extension" / "background.js").write_text("export function start() { /* after the check */ }\n")
    try:
        assemble(CORE, [(pid, name, part, files)], out)
        raise AssertionError("a part changed after its check was copied")
    except Changed:
        pass
    assert json.loads((out / "assembly.json").read_text())["stamp"] == first["stamp"]  # the copy there stays
    assert "after the check" not in (out / "plugins" / "tests.alpha" / "background.js").read_text()
    outside = Path(tempfile.mkdtemp(dir=SCRATCH))  # a link out of the part: never copied (the owner can't see it)
    (outside / "secret.txt").write_text("not the part's\n")
    (alpha / "extension" / "out").symlink_to(outside)
    (alpha / "extension" / "out.txt").symlink_to(outside / "secret.txt")
    (alpha / "extension" / "sub").mkdir()  # a link to a folder inside the part: followed
    (alpha / "extension" / "sub" / "lib.js").write_text("export const x = 1;\n")
    (alpha / "extension" / "lib").symlink_to(alpha / "extension" / "sub")
    os.mkfifo(alpha / "extension" / "pipe")  # never read (it would hang the build)
    (alpha / "extension" / "__pycache__").mkdir()
    before = stamp_of(CORE, [(pid, name, part)])
    (alpha / "extension" / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\0")
    assert stamp_of(CORE, [(pid, name, part)]) == before  # Python's cache: no rebuild, no reload
    h.scan()
    h.approve("tests.alpha")
    assemble(CORE, h.parts(), out)
    assert (out / "plugins" / "tests.alpha" / "lib" / "lib.js").read_text() == "export const x = 1;\n"
    copied = {f.relative_to(out / "plugins" / "tests.alpha").as_posix() for f in (out / "plugins" / "tests.alpha").rglob("*")}
    assert not {"out", "out.txt", "pipe"} & copied and "secret" not in "".join(copied), copied
    assert not (out / "plugins" / "tests.alpha" / "__pycache__").exists()
    odd = with_part(r, "tests.odd", {**GOOD_PART, "background": "it's.js"}, files={"it's.js": "export function start() {}\n"})
    regex = [{"id": i + 1, "action": {"type": "block"}, "condition": {"regexFilter": f"^https://x{i}\\.example/"}}
             for i in range(600)]
    with_part(r, "tests.rx1", {**GOOD_PART, "rules": [{"id": "rx", "path": "rx.json", "enabled": True}]},
              files={"rx.json": json.dumps(regex)})
    with_part(r, "tests.rx2", {**GOOD_PART, "rules": [{"id": "rx", "path": "rx.json", "enabled": True}]},
              files={"rx.json": json.dumps(regex)})
    with_part(r, "tests.bad", {**GOOD_PART, "rules": [{"id": "b", "path": "b.json", "enabled": True}]},
              files={"b.json": json.dumps([{"id": 1, "action": {"type": "block"}, "condition": 5}])})
    h.scan()
    for pid in ("tests.bad", "tests.odd", "tests.rx1", "tests.rx2"):
        h.approve(pid)
    got = assemble(CORE, h.parts(), out)
    assert "tests.odd" in got["parts"] and "tests.rx1" in got["parts"], got
    assert sorted(got["refused"]) == ["tests.bad", "tests.rx2"] and "regex" in got["refused"]["tests.rx2"], got
    assert "isn't one" in got["refused"]["tests.bad"], got  # a broken rule: that part alone left out
    js = out / "plugins.js"
    c = subprocess.run(["node", "--input-type=module", "--check"], input=js.read_text(), capture_output=True, text=True)
    assert c.returncode == 0, c.stderr


def the_owners_copy_follows_the_approvals():
    """The app's own assembly: a build started later never loses to one with an older list of parts, and a refused
    part's notice goes once the part is switched off."""
    from types import SimpleNamespace
    from waudio import browsers
    from waudio.plugins import app as plugin_app
    r = root()
    with_part(r, "tests.alpha")
    with_part(r, "tests.first", {**GOOD_PART, "dynamic_rules": 20000})
    with_part(r, "tests.big", {**GOOD_PART, "dynamic_rules": 20000})  # with tests.first: over Chrome's 30,000
    h = host(r)
    notes = {}
    hub = SimpleNamespace(attention=SimpleNamespace(set=lambda k, text, fix: notes.__setitem__(k, text),
                                                    clear=lambda k: notes.pop(k, None)))
    the_app = SimpleNamespace(hub=hub, links=None, extension=None)
    out = Path(tempfile.mkdtemp(dir=SCRATCH)) / "extension"
    real, real_core = browsers.assembled_dir, browsers.core_dir
    browsers.assembled_dir = lambda: out
    with_runtime = core_with_parts()
    browsers.core_dir = lambda: with_runtime
    try:
        h.approve("tests.first")
        h.approve("tests.big")
        plugin_app.assemble_extension(the_app, h)
        assert list(notes) == ["plugin-part-tests.big"] and "30000" in notes["plugin-part-tests.big"], notes
        h.turn_off("tests.big")
        plugin_app.assemble_extension(the_app, h)
        assert notes == {}, notes  # off: its notice goes
        h.turn_off("tests.first")
        # a ready part whose files changed with no scan since: left out, said why, and read again (one scan, no loop)
        h.turn_on("tests.first")
        h.scan()
        h.approve("tests.first")
        first_folder = h.plugins["tests.first"].m.part.folder
        (first_folder / "tab.html").write_text("<p>changed</p>")
        scans, real_scan = [], h.scan
        h.scan = lambda: (scans.append(1), real_scan())[1]
        h.on_parts = lambda: plugin_app.assemble_extension(the_app, h)  # as the app wires it: a scan builds again
        plugin_app.assemble_extension(the_app, h)
        h.scan, h.on_parts = real_scan, None
        # (the scan's own build no longer lists it as ready: its notice still says why its tab went)
        assert "changed since it was approved" in notes.get("plugin-part-tests.first", ""), notes
        assert len(scans) == 1 and h.state("tests.first") == "changed", scans
        assert "tests.first" not in [p["id"] for p in json.loads((out / "parts.json").read_text())]
        h.turn_off("tests.first")
        gate, inside = threading.Event(), threading.Event()
        parts, calls = h.parts, []
        def slow_parts():  # the first build reads its list, then waits; a second build runs meanwhile
            got = parts()
            calls.append([x[0] for x in got])
            if len(calls) == 1:
                inside.set()
                gate.wait(10)
            return got
        h.parts = slow_parts
        first = threading.Thread(target=plugin_app.assemble_extension, args=(the_app, h))
        first.start()
        assert inside.wait(10 * SLOW)
        h.approve("tests.alpha")
        second = threading.Thread(target=plugin_app.assemble_extension, args=(the_app, h))
        second.start()
        time.sleep(0.3)
        gate.set()
        first.join(10); second.join(10)
        assert [p["id"] for p in json.loads((out / "parts.json").read_text())] == ["tests.alpha"], calls
    finally:
        browsers.assembled_dir, browsers.core_dir = real, real_core


try:
    timed(no_plugin_folder_means_no_plugins)
    timed(a_manifest_mistake_is_refused_with_a_reason_that_names_it)
    timed(a_plugin_for_another_guideline_is_skipped)
    timed(a_folder_that_cant_be_read_is_listed_never_a_crash)
    timed(a_plugins_texts_may_come_from_its_strings_file)
    timed(a_plugin_runs_only_once_the_owner_approved_it)
    timed(a_change_needs_a_new_approval)
    timed(its_hub_caller_gets_what_the_owner_granted)
    timed(one_process_however_many_calls_ask_at_once)
    timed(the_owners_gates_decide)
    timed(a_crash_whose_end_is_slow_to_handle_still_counts)
    timed(a_plugin_that_keeps_crashing_waits_between_starts_is_turned_off_and_listed)
    timed(off_stays_off_across_a_restart_until_the_owner_turns_it_on_and_a_damaged_record_is_kept)
    timed(a_call_that_hangs_counts_as_a_crash)
    timed(a_wrong_plugins_setting_is_refused_by_name)
    timed(the_owners_cancel_that_ends_a_plugin_cleans_up_without_a_crash)
    timed(a_crash_voids_its_token)
    timed(a_crash_is_seen_at_once_though_a_child_holds_its_output)
    timed(forgetting_a_plugin_forgets_what_the_owner_decided_for_it)
    timed(a_pipe_in_a_plugins_folder_never_hangs_the_scan)
    timed(a_damaged_callers_file_stops_an_approval_and_stays_as_it_was)
    timed(a_plugin_busy_with_a_call_is_never_stopped_as_idle)
    timed(the_fingerprint_refuses_a_folder_changed_since_it_was_listed_and_ignores_what_finder_writes_but_counts_a_link)
    timed(a_page_is_rebuilt_in_waudios_shape)
    timed(a_plugins_page_in_another_shape_is_refused_plainly)
    timed(only_crashes_close_together_turn_a_plugin_off)
    timed(the_owners_settings_reach_the_plugin_checked_and_a_hosts_setting_keeps_its_format)
    timed(a_problem_fixed_leaves_the_owners_list)
    timed(a_part_mistake_is_refused_with_a_reason_that_names_it)
    timed(an_extension_only_plugin_has_no_process)
    timed(waudio_for_chrome_holds_only_the_approved_parts_in_their_order)
    timed(the_owner_moves_a_parts_tab_and_the_place_stays)
    timed(a_parts_messages_reach_its_process_and_back)
    timed(the_copy_holds_only_what_was_approved)
    timed(a_copy_without_the_parts_runtime_assembles_no_parts)
    timed(the_owners_copy_follows_the_approvals)
finally:
    stop_all()
print("plugin host checks: ok")
