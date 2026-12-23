#!/usr/bin/env python3
"""The app's side of Wbridge's control door as of its final shapes (backend/waudio/wbridge.py; server/hub_api.py: wbridge/models,
wbridge/callers, wbridge/backend/…), against a stand-in Wbridge (wbridge_kit.py; backends "alpha" with controls ["models"], "beta"
["mode"]; caller "app1"): models and callers are read with the state and saved through the allow-listed paths (the old
/admin/profiles is never asked); the new backend paths go through, each with its token, its Host and no Origin, and the page never
sees the token; a backend's own 403 (with its words) is shown as they are, a 401 or a bare 403 is the token; a list is read in a short
time, a load that runs long says it is still going; a path part that is not one plain part (a slash, "..", a bad character, too long, an unknown mode shape) is refused
here and never reaches Wbridge, an id with a space or a plus is URL-encoded; Wbridge's 400 and 409 come back as its own words, its
404 and 502 as plain errors that say what they are (not "no control door"); a save that would break a caller's choice is refused
with Wbridge's message and writes nothing.

  python3 backend/tests/test_wbridge_controls.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import json, threading, time
from types import SimpleNamespace
from modelserver_kit import timed
from hub_kit import stop_all
from wbridge_kit import TOKEN, Standin
from waudio.server.api import Api
from waudio.wbridge import Wbridge


def made(w):
    return Api(SimpleNamespace(wbridge=Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05), hub=None))


def admin(w):
    return [(x[0], x[1], json.loads(x[3] or b"{}")) for x in w.seen if x[1].startswith("/admin/backends/")]


def the_state_reads_models_and_callers_and_never_the_old_profiles():
    w = Standin()
    w.start()
    st = made(w).call("GET", "wbridge", {})[1]
    assert st["state"] == "running" and "profiles" not in st, list(st)
    assert st["models"]["models"]["default"]["source"] == "built-in" and st["models"]["models"]["fast"]["source"] == "route.json", st["models"]
    assert st["models"]["aliases"] == {"quick": "local"} and set(st["callers"]["callers"]) == {"generic", "app1"}, st
    assert "choices" not in st["callers"]["callers"]["generic"] and "main" in st["callers"]["callers"]["app1"]["choices"], st["callers"]
    assert [b["controls"] for b in st["backends"]["backends"] if b["name"] in ("alpha", "beta", "claude")] == [[], ["models"], ["mode"]], st["backends"]
    assert not [x for x in w.seen if "profiles" in x[1]], "the old /admin/profiles was asked"
    assert TOKEN not in json.dumps(st)


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def the_new_backend_paths_go_through_with_the_token_and_the_door_rules():
    w = Standin()
    w.start()
    a = made(w)
    out = a.call("POST", "wbridge/backend/models", {"backend": "alpha"})[1]
    assert out["ok"] and [m["id"] for m in out["models"]] == ["m-small", "m-big", "m-evil"], out
    assert a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "load"})[1] == {"ok": True, "id": "m-big", "loaded": True}
    assert a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "unload"})[1] == {"ok": True, "id": "m-big", "loaded": False}
    modes = a.call("POST", "wbridge/backend/modes", {"backend": "beta"})[1]
    assert modes["ok"] and modes["current"] == "FAST" and [m["name"] for m in modes["modes"]] == ["FAST", "Deep"], modes
    assert a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Deep"})[1]["mode"] == "Deep"  # upper case is a mode name
    assert [(m, p) for m, p, _ in admin(w)] == [
        ("GET", "/admin/backends/alpha/models"), ("POST", "/admin/backends/alpha/models/m-big/load"), ("POST", "/admin/backends/alpha/models/m-big/unload"),
        ("GET", "/admin/backends/beta/modes"), ("POST", "/admin/backends/beta/mode")], admin(w)
    assert admin(w)[-1][2] == {"mode": "Deep"}, admin(w)
    assert not w.refused and all(x[2].get("Authorization") == f"Bearer {TOKEN}" and "Origin" not in x[2] and x[2]["Host"] == f"127.0.0.1:{w.port}"
                                 for x in w.seen if x[1].startswith("/admin/backends/")), w.refused
    a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m small+x", "action": "load"})  # (not a model there: a 404, but encoded)
    assert w.seen[-1][1] == "/admin/backends/alpha/models/m%20small%2Bx/load", w.seen[-1][1]


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def a_path_part_that_is_not_one_plain_part_never_reaches_wbridge():
    w = Standin()
    w.start()
    a = made(w)
    before = len(w.seen)
    for name, body in (("backend/models", {"backend": "alpha/../beta"}), ("backend/models", {"backend": ".."}), ("backend/models", {"backend": "Alpha"}),
                       ("backend/models", {"backend": ""}), ("backend/models", {"backend": 7}), ("backend/models", {"backend": "a" * 101}),
                       *[("backend/model", {"backend": "alpha", "id": i, "action": "load"}) for i in
                         ("a/b", "..", "a..b", "a\\b", "a?b", "a#b", "a%2Fb", "", "x" * 201, "a\nb", "a\x7fb", 5, None)],
                       ("backend/model", {"backend": "alpha", "id": "m-big", "action": "reboot"}),
                       *[("backend/mode", {"backend": "beta", "mode": m}) for m in ("../x", "a b", "-x", "", "x" * 41, 3, None, "a/b")]):
        status, out = a.call("POST", "wbridge/" + name, body)
        assert status == 400 and out.get("error"), (name, body, status, out)
    assert len(w.seen) == before, [x[1] for x in w.seen[before:]]  # nothing of them was sent
    a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m" * 200, "action": "load"})
    assert len(w.seen) == before + 1 and w.seen[-1][1].endswith("/" + "m" * 200 + "/load"), "200 characters is the longest id, and it is sent"


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def wbridges_refusals_conflicts_and_failures_are_shown_in_its_own_words():
    w = Standin()
    w.start()
    a = made(w)
    w.busy["m-small"] = "unload"
    out = a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-small", "action": "unload"})[1]
    assert out == {"ok": False, "message": "that model is already loading or unloading"}, out  # a 409
    w.action_fail = "the model server isn't answering"
    status, out = a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "load"})
    assert status == 400 and out["error"] == "the model server isn't answering", (status, out)  # a 502: its reason, as an error
    out = a.call("POST", "wbridge/backend/modes", {"backend": "alpha"})[1]
    assert out == {"ok": False, "message": "this backend has no mode control"}, out  # a 404 that is not "no control door"
    assert a.call("POST", "wbridge/backend/models", {"backend": "gpubox"})[1]["message"] == "this backend has no models control"
    assert a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-nope", "action": "load"})[1] == {"ok": False, "message": "no such model"}
    w.mode_status = 409
    assert a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Deep"})[1] == {"ok": False, "message": "the engine is busy: not now"}
    w.mode_status = 0
    assert a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Nope"})[1] == {"ok": False, "message": "no mode Nope"}  # a 400
    assert a.call("GET", "wbridge", {})[1]["state"] == "running"  # none of it made Wbridge "have no door"


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def a_backends_own_403_is_shown_in_its_words_and_only_a_401_or_a_bare_403_is_the_token():
    w = Standin()
    w.start()
    a = made(w)
    w.mode_status, w.mode_words = 403, "the backend says: not allowed to switch now"
    assert a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Deep"})[1] == {"ok": False, "message": "the backend says: not allowed to switch now"}
    w.mode_words = ""  # a 403 with no error body at all
    status, out = a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Deep"})
    assert status == 400 and out["error"] == "Wbridge didn't take its control token", (status, out)
    w.mode_status, w.mode_words = 401, "the key was refused"
    status, out = a.call("POST", "wbridge/backend/mode", {"backend": "beta", "mode": "Deep"})
    assert status == 400 and out["error"] == "Wbridge didn't take its control token", (status, out)  # a 401 is always the token
    assert a.call("GET", "wbridge", {})[1]["state"] == "running"  # a backend's refusal is not "no door"
    assert a.call("POST", "wbridge/backend/model-settings", {"backend": "alpha", "id": "m-small"})[0] == 404  # (the page never used it: no such route)


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def a_list_is_read_in_a_short_time_and_a_load_that_runs_long_says_it_is_still_going():
    w = Standin()
    w.start()
    a = Api(SimpleNamespace(wbridge=Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05, list_timeout_s=0.3, action_timeout_s=0.5), hub=None))
    w.list_delay = 1.0
    a.app.wbridge.action_timeout_s = 5.0  # (the list's own limit, not this one, must end it)
    t0 = time.monotonic()
    status, out = a.call("POST", "wbridge/backend/models", {"backend": "alpha"})
    assert status == 400 and out["error"] == "Wbridge is slow to answer" and time.monotonic() - t0 < 0.9, (status, out, time.monotonic() - t0)  # the list's own short limit
    a.app.wbridge.action_timeout_s = 0.5
    w.list_delay, w.action_delay = 0.0, 1.5
    status, out = a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "load"})
    assert status == 400 and "still working" in out["error"] and "list shows" in out["error"] and "slow to answer" not in out["error"], (status, out)
    time.sleep(1.4)  # the load ends at Wbridge; the list shows it
    assert [m["loaded"] for m in a.call("POST", "wbridge/backend/models", {"backend": "alpha"})[1]["models"] if m["id"] == "m-big"] == [True]


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def a_second_action_on_a_model_while_one_runs_is_a_409_and_the_first_still_ends():
    w = Standin()
    w.start()
    w.action_delay = 1.0
    a = made(w)
    first = []
    t = threading.Thread(target=lambda: first.append(a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "load"})))
    t.start()
    time.sleep(0.4)
    listed = a.call("POST", "wbridge/backend/models", {"backend": "alpha"})[1]["models"]
    assert [m["loading"] for m in listed if m["id"] == "m-big"] == [True], listed
    second = a.call("POST", "wbridge/backend/model", {"backend": "alpha", "id": "m-big", "action": "unload"})[1]
    t.join()
    assert second == {"ok": False, "message": "that model is already loading or unloading"} and first[0][1]["loaded"] is True, (second, first)


# own test: its own stand-in door and state (a different thing is changed or refused on it)
def a_save_that_would_break_a_callers_choice_is_refused_in_wbridges_words_and_writes_nothing():
    w = Standin()
    w.start()
    a = made(w)
    w.models["labonly"] = {"tries": ["lab:lab-1"]}
    w.choices = {"mine": {"gm": "labonly", "aux": "default", "length": "long"}}
    broken = 'this would break app1\'s choices (choice "mine": gm model "labonly" would have no working backend); change the choice first'
    out = a.call("POST", "wbridge/models", {"models": {"fast": {"tries": ["lab:lab-1"], "params": {}}}})[1]
    assert out == {"ok": False, "message": broken, "field": None} and "labonly" in w.models, out
    out = a.call("POST", "wbridge/backends", {"backends": []})[1]
    assert out["ok"] is False and out["message"] == broken and [b["name"] for b in w.backends] == ["lab", "lab2"], out
    out = a.call("POST", "wbridge/callers", {"callers": {"app1": {"choices": {"mine": {"gm": "nope", "aux": "default", "length": "short"}}}}})[1]
    assert out["ok"] is False and 'choice "mine"' in out["message"] and w.choices["mine"]["gm"] == "labonly", out
    out = a.call("POST", "wbridge/callers", {"callers": {"generic": {"choices": {}}}})[1]
    assert out["ok"] is False and "generic" in out["message"], out  # (only a caller with choices takes a PUT)
    ok = a.call("POST", "wbridge/callers", {"callers": {"app1": {"choices": {"mine": {"gm": "default", "aux": "default", "length": "short"}}}}})[1]
    assert ok["ok"] and ok["callers"]["callers"]["app1"]["choices"]["mine"]["source"] == "route.json", ok
    assert a.call("POST", "wbridge/models", {"models": {}})[1]["ok"], "the models can go once the choice no longer needs them"
    assert a.call("POST", "wbridge/models", {"models": []})[0] == 400 and a.call("POST", "wbridge/callers", {"callers": []})[0] == 400


try:
    for f in (the_state_reads_models_and_callers_and_never_the_old_profiles, the_new_backend_paths_go_through_with_the_token_and_the_door_rules,
              a_path_part_that_is_not_one_plain_part_never_reaches_wbridge, wbridges_refusals_conflicts_and_failures_are_shown_in_its_own_words,
              a_backends_own_403_is_shown_in_its_words_and_only_a_401_or_a_bare_403_is_the_token,
              a_list_is_read_in_a_short_time_and_a_load_that_runs_long_says_it_is_still_going,
              a_second_action_on_a_model_while_one_runs_is_a_409_and_the_first_still_ends,
              a_save_that_would_break_a_callers_choice_is_refused_in_wbridges_words_and_writes_nothing):
        timed(f)
        stop_all()
finally:
    stop_all()
print("wbridge control checks: ok")
