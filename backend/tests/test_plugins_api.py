#!/usr/bin/env python3
"""The settings page's calls for plugins (backend/waudio/server/api.py, plugins/*): with no plugin folder the page
hears "no plugins" (never an error); the list shows each plugin's state, actions and the devices; approving makes it
ready; an action the owner's settings gate comes back as a plain refusal the page can show (never a 500), and runs
with the owner's yes; the owner's decisions (approve with a declined use, settings, the mic grant, off and on) go through the page,
a wrong setting as a plain refusal; a yes is only true or 'true' ('false' never confirms); a sound action in quiet hours is a plain refusal, even with a yes; a job's progress can be asked for; a plugin's failure is an answer, not a crash.

  python3 backend/tests/test_plugins_api.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import time
from types import SimpleNamespace
from modelserver_kit import timed, wait_for
from plugin_kit import at, host, plugin, root, stop_all
from waudio.server.api import Api

PID = "tests.standin"


def api_with(h):
    return Api(SimpleNamespace(plugins=h))


def plugins_off_is_no_plugins_not_an_error():
    """No plugin host (its settings wrong): no plugins, and still the folders to fix it with (the default one first)."""
    code, out = api_with(None).call("GET", "plugins", {})
    folders = out.pop("folders")
    assert code == 200 and out == {"on": False, "plugins": [], "problems": [], "devices": {}}, out
    assert [f["default"] for f in folders] == [True] and folders[0]["path"].endswith("/plugins/installed"), folders


def the_list_shows_each_plugin_and_approving_makes_it_ready():
    r = root()
    plugin(r, devices=["mic"])
    api = api_with(host(r))
    code, out = api.call("GET", "plugins", {})
    assert code == 200 and [p["state"] for p in out["plugins"]] == ["needs approval"], out
    assert {a["id"] for a in out["plugins"][0]["actions"]} >= {"slow", "loud", "change"} and "mic" in out["devices"]
    code, out = api.call("POST", "plugins/approve", {"id": PID})
    assert code == 200 and out == {"state": "ready"}, out
    code, page = api.call("GET", "plugins/page", {"id": PID})
    assert code == 200 and page["title"] == "Stand-in", page


def a_gated_action_is_a_plain_refusal_until_the_owner_says_yes():
    r = root()
    plugin(r)
    h = host(r, quiet="23:30-08:00", local_time=at(12))
    h.approve(PID)
    api = api_with(h)
    code, out = api.call("POST", "plugins/run", {"id": PID, "action": "change"})
    assert code == 200 and out["ok"] is False and out["kind"] == "denied" and "yes" in out["message"], out
    code, out = api.call("POST", "plugins/run", {"id": PID, "action": "change", "confirmed": True})
    assert code == 200 and out.get("kind") != "denied", out  # past the gate: the stand-in's own answer


def the_owners_decisions_go_through_the_page():
    """One scenario, each step on the last: approve with a declined use, settings, the mic grant, off and on."""
    r = root()
    plugin(r, devices=["mic"], optional=["tts"], settings={"greeting": {"type": "string", "title": "Greeting",
                                                                         "default": "Hi"}})
    api = api_with(host(r))
    post = lambda call, body: api.call("POST", call, body)[1]
    assert post("plugins/approve", {"id": PID, "decline": ["tts"]}) == {"state": "ready"}
    assert api.call("GET", "plugins", {})[1]["plugins"][0]["granted"] == ["llm"], "tts declined"
    assert post("plugins/settings", {"id": PID, "values": {"greeting": "Morning"}}) == {"values": {"greeting": "Morning"}}
    assert post("plugins/settings", {"id": PID, "values": {"greeting": 5}})["kind"] == "user"
    assert post("plugins/grant", {"id": PID, "permission": "mic-exclusive", "answer": "once"}) == \
        {"grants": {"mic-exclusive": "once"}}
    assert post("plugins/off", {"id": PID}) == {"state": "off"}
    assert post("plugins/on", {"id": PID}) == {"state": "ready"}


def a_yes_is_only_a_yes():
    r = root()
    plugin(r)
    api = api_with(host(r))
    api.call("POST", "plugins/approve", {"id": PID})
    cases = [("false", False), (False, False), ("no", False), (1, False), (True, True), ("true", True)]
    assert cases
    for confirmed, runs in cases:
        code, out = api.call("POST", "plugins/run", {"id": PID, "action": "change", "confirmed": confirmed})
        refused = out.get("ok") is False and out.get("kind") == "denied"
        assert code == 200 and refused != runs, (confirmed, out)


def a_sound_action_in_quiet_hours_is_a_plain_refusal_even_with_a_yes():
    r = root()
    plugin(r)
    h = host(r, quiet="23:30-08:00", local_time=at(2))
    h.approve(PID)
    code, out = api_with(h).call("POST", "plugins/run", {"id": PID, "action": "loud", "confirmed": True})
    assert code == 200 and out["ok"] is False and out["kind"] == "denied" and "quiet hours" in out["message"], out


def a_jobs_progress_can_be_asked_for():
    r = root()
    plugin(r)
    h = host(r)
    h.approve(PID)
    api = api_with(h)
    code, out = api.call("POST", "plugins/run", {"id": PID, "action": "quiet"})
    assert code == 200 and "job" in out, out
    assert wait_for(lambda: api.call("GET", "plugins/job", {"id": out["job"]})[1]["done"], within=10)
    code, job = api.call("GET", "plugins/job", {"id": out["job"]})
    assert job["result"] == {"ok": True, "message": "done"} and job["progress"] == 1.0, job


def a_plugins_failure_is_an_answer_not_a_crash():
    r = root()
    plugin(r, flags=("--crash",))
    h = host(r)
    h.approve(PID)
    code, out = api_with(h).call("GET", "plugins/page", {"id": PID})
    assert code == 200 and out["ok"] is False and out["kind"] == "fatal", out


try:
    timed(plugins_off_is_no_plugins_not_an_error)
    timed(the_list_shows_each_plugin_and_approving_makes_it_ready)
    timed(a_gated_action_is_a_plain_refusal_until_the_owner_says_yes)
    timed(the_owners_decisions_go_through_the_page)
    timed(a_yes_is_only_a_yes)
    timed(a_sound_action_in_quiet_hours_is_a_plain_refusal_even_with_a_yes)
    timed(a_jobs_progress_can_be_asked_for)
    timed(a_plugins_failure_is_an_answer_not_a_crash)
finally:
    stop_all()
print("plugin API checks: ok")
