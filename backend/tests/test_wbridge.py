#!/usr/bin/env python3
"""The app's Wbridge client (backend/waudio/wbridge.py) and its API (server/hub_api.py: GET wbridge, wbridge/start …),
against a stand-in Wbridge (wbridge_kit.py) and a stand-in launchctl (never the real one): every admin call carries
the token read fresh from its file and never an Origin header; the token never reaches the page; the state is stopped,
starting, running, stopping, not answering, or "no control door yet" (a 404, or no token file); Start removes the
stopped file and kicks the watchdog; Stop when idle waits for a call in flight, Stop now doesn't; Restart stops when
idle, waits (bounded) until Wbridge stops answering, then starts; Wbridge's own refusal of an option or a profile
comes back with its words and the setting it names; a test of a backend says what it said.

  python3 backend/tests/test_wbridge.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import http.client, json, logging, time
from types import SimpleNamespace
from modelserver_kit import timed
from hub_kit import stop_all
from wbridge_kit import TOKEN, Standin, wait
from waudio.server.api import Api
from waudio.wbridge import BAD_TOKEN, STOPPED_SET, Wbridge, WbridgeError


def client(w, **k):
    """A client of that stand-in, with the stand-in's own launchctl (the real one is never run)."""
    return Wbridge(base=w.base, folder=w.folder, run=w.runner, uid=501, poll_s=0.05, **k)


def api(w, **k):
    return Api(SimpleNamespace(wbridge=client(w, **k), hub=None))


def settled(c, state, within=10):
    assert wait(lambda: c.state()["state"] == state, within), (state, c.state()["state"])


def a_call_carries_the_token_read_fresh_and_never_an_origin():
    w = Standin()
    w.start()
    c = client(w)
    assert c.state()["state"] == "running"
    method, path, headers, _ = [x for x in w.seen if x[1] == "/admin/status"][-1]
    assert headers["Authorization"] == f"Bearer {TOKEN}" and "Origin" not in headers, headers
    assert headers["Host"] == f"127.0.0.1:{w.port}", headers
    assert not w.refused, w.refused
    (w.folder / "admin-token").write_text("a-new-token\n")  # read on every call: the old one is no longer taken
    s = c.state()
    assert s["state"] == "no_door" and "control token" in s["message"], s
    w.token = "a-new-token"
    assert c.state()["state"] == "running", "a new token in the file wasn't read"
    assert [r[1] for r in w.refused] == ["token"], w.refused


def the_stand_in_itself_refuses_an_origin_a_wrong_host_and_no_token():
    w = Standin()
    w.start()
    for headers, why in (({"Origin": "http://evil.example", "Authorization": f"Bearer {TOKEN}"}, "origin"),
                         ({"Host": "evil.example:11434", "Authorization": f"Bearer {TOKEN}"}, "host"), ({}, "token")):
        conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=5)
        conn.request("GET", "/admin/status", headers=headers)
        assert conn.getresponse().status in (401, 403), why
        conn.close()
    assert [r[1] for r in w.refused] == ["origin", "host", "token"], w.refused


def the_token_never_reaches_the_page():
    w = Standin()
    w.start()
    a = api(w)
    seen = []
    for method, name, body in (("GET", "wbridge", {}), ("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "bogus"}}),
                               ("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "low"}}),
                               ("POST", "wbridge/backends", {"backends": []}), ("POST", "wbridge/models", {"models": {}}),
                               ("POST", "wbridge/test", {"backend": "gpubox"}), ("POST", "wbridge/stop", {"when": "bogus"})):
        status, out = a.call(method, name, body)
        seen.append(json.dumps(out))
    assert len(seen) == 7 and all(TOKEN not in x for x in seen), "the admin token was sent to the page"
    assert '"state": "running"' in seen[0]


def start_removes_the_stopped_file_kicks_the_watchdog_and_waits_for_it_to_answer():
    w = Standin()  # not running; its "stopped" file is there
    (w.folder / "stopped").write_text("")
    c = client(w)
    assert c.state()["state"] == "stopped"
    c.start()
    assert not (w.folder / "stopped").exists()
    assert w.runs == [["launchctl", "kickstart", "gui/501/com.wbridge.watchdog"]], w.runs
    assert c.state()["state"] == "starting", c.state()["state"]
    settled(c, "running")


def a_start_that_launchctl_cannot_do_says_so_in_words():
    w = Standin()
    c = Wbridge(base=w.base, folder=w.folder, run=lambda argv: (113, "Could not find service"), uid=501)
    try:
        c.start()
        raise AssertionError("a failed launchctl was taken as a start")
    except ValueError as e:
        assert "watchdog isn't installed" in str(e), e
    assert c.state()["state"] == "unreachable" and "watchdog" in c.state()["problem"]


def a_wbridge_that_should_run_and_doesnt_answer_is_not_answering():
    w = Standin()
    c = client(w)
    s = c.state()
    assert s["state"] == "unreachable" and s["door"] is True, s


def stop_restart_and_the_state_each_run_on_a_timeline_of_their_own():
    """Each row is one timeline on a stand-in of its own, started before it and put away after it, with the client the row names
    (a shortened restart, stop or status wait where the row is about that wait)."""
    rows = []

    def row(**kw):
        return lambda f: rows.append((f, kw)) or f

    @row()
    def stop_when_idle_waits_for_a_call_in_flight_and_stop_now_does_not(w, c):
        w.in_flight = 1  # a call in flight
        c.stop("idle")
        time.sleep(0.4)
        assert w.up, "it stopped with a call in flight"  # (Wbridge writes its stopped mark at once, and ends when idle)
        assert c.state()["state"] == "stopping", c.state()["state"]
        w.in_flight = 0
        settled(c, "stopped")
        assert (w.folder / "stopped").exists()
        w.start()
        (w.folder / "stopped").unlink()
        w.in_flight = 1
        c.stop("now")
        settled(c, "stopped", 5)  # ended with the call in flight

    @row()
    def restart_stops_when_idle_waits_until_it_stops_answering_then_starts(w, c):
        w.in_flight = 1
        c.restart()
        assert c.state()["state"] == "stopping" and not w.runs, "it started again before it had stopped"
        time.sleep(0.4)
        assert not w.runs and c.state()["state"] == "stopping", "a restart didn't wait for the call in flight"
        w.in_flight = 0
        settled(c, "running")
        assert len(w.runs) == 1 and not (w.folder / "stopped").exists(), (w.runs, c.state())
        assert wait(lambda: c.restarting is False, 5)

    @row(restart_wait_s=0.4)
    def restart_waits_only_so_long_and_then_says_it_did_not_start(w, c):
        w.in_flight = 1
        c.restart()
        assert wait(lambda: c.restarting is False, 5), "the wait for it to stop has no end"
        assert not w.runs and "didn't stop in time" in c.state()["problem"], (w.runs, c.state())
        w.in_flight = 0
        settled(c, "stopped")

    @row()
    def the_state_follows_what_wbridge_says_of_its_stop_and_a_second_stop_is_no_error(w, c):
        w.in_flight = 1
        c.stop("idle")
        other = client(w)  # another program (or a page reloaded): no timers of its own, it still sees the stop under way
        s = other.state()
        assert s["state"] == "stopping" and s["status"]["stopping"] == "idle" and s["status"]["stopped_mark"] is True, s["state"]
        assert other.stop("idle")["stopping"] is True  # Wbridge answers 409 to a repeat: it is on its way down already
        assert len([x for x in w.seen if x[1] == "/admin/stop"]) == 2
        other.stop("now")  # now after idle is allowed, and ends the wait
        w.in_flight = 0
        settled(c, "stopped")
        (w.folder / "stopped").unlink()  # the mark with Wbridge answering and no stop under way: running, with its words
        w.start()
        (w.folder / "stopped").write_text("")
        s = client(w).state()
        assert s["state"] == "running" and s["problem"] == STOPPED_SET and s["status"]["stopped_mark"] is True, s

    @row(stop_wait_s=0.4)
    def stopping_always_ends_a_stop_that_didnt_stop_it_and_a_leftover_file(w, c):
        w.ignore_stop = True  # Stop now was asked, its file set, and it goes on answering
        c.stop("now")
        assert c.state()["state"] == "stopping"
        time.sleep(0.6)
        s = c.state()
        assert s["state"] == "running" and s["problem"] == STOPPED_SET, s
        w.ignore_stop = False
        c.restart()  # the button then is Restart: it stops, then starts (which removes the file)
        settled(c, "running")
        assert not (w.folder / "stopped").exists() and c.state()["problem"] == "", c.state()
        (w.folder / "stopped").write_text("")  # a leftover file, Wbridge answering, no stop asked
        s = c.state()
        assert s["state"] == "running" and s["problem"] == STOPPED_SET, s
        c.start()  # Start removes it
        assert not (w.folder / "stopped").exists() and c.state()["problem"] == ""

    @row()
    def a_restart_nobody_polled_shows_running_when_wbridge_is_back(w, c):
        c.restart()
        assert wait(lambda: w.runs and w.up and not c.restarting, 10)
        assert c.state()["state"] == "running", c.state()["state"]  # not "stopping" for 15 minutes

    @row()
    def stop_now_writes_its_own_stopped_file_only_when_nothing_could_answer(w, c):
        for code in (500, 413):  # Wbridge answered, with an error: shown, nothing written, not "stopping"
            w.stop_status = code
            try:
                c.stop("now")
                raise AssertionError(f"a {code} was taken as a stop")
            except ValueError as e:
                assert "stopped mark" in str(e) or "413" in str(e) or "answered" in str(e), e
            assert not (w.folder / "stopped").exists() and c.state()["state"] == "running" and c.stopping_until == 0.0, code
        w.stop_status = 0
        w.token = "rotated"  # a token that isn't taken: the same
        try:
            c.stop("now")
            raise AssertionError("a refused token was taken as a stop")
        except ValueError:
            pass
        assert not (w.folder / "stopped").exists() and c.stopping_until == 0.0

    @row(timeout_s=0.5)
    def a_slow_status_is_slow_not_down_and_nothing_there_is_down(w, c):
        s = c.state()
        assert s["state"] == "running" and not s.get("slow")
        w.status_delay = 1.5  # it waits on a slow server: longer than the client's wait
        s = c.state()
        assert s["state"] == "running" and s["slow"] is True and s["status"], s["state"]  # as it was
        s = client(w, timeout_s=0.5).state()  # a client that has seen nothing yet
        assert s["state"] == "running" and s["slow"] is True, s["state"]
        w.halt()  # nothing answers at all: down
        s = c.state()
        assert s["state"] == "unreachable" and not s.get("slow"), s["state"]

    @row()
    def stop_now_works_while_stopping_and_during_a_restarts_stop_and_the_restart_ends_there(w, c):
        w.in_flight = 1  # a hung call
        c.stop("idle")
        assert c.state()["state"] == "stopping"
        c.stop("now")  # Wbridge takes now during a pending idle (202)
        assert [json.loads(x[3])["when"] for x in w.seen if x[1] == "/admin/stop"] == ["idle", "now"]
        settled(c, "stopped")
        w2 = Standin()
        w2.start()
        c2 = client(w2)
        w2.in_flight = 1
        c2.restart()
        assert c2.state()["state"] == "stopping"
        c2.stop("now")  # not ignored because the restart is under way
        assert [json.loads(x[3])["when"] for x in w2.seen if x[1] == "/admin/stop"] == ["idle", "now"]
        settled(c2, "stopped")
        assert wait(lambda: c2.acting is False and c2.restarting is False, 5)
        time.sleep(0.3)
        assert not w2.runs and c2.state()["state"] == "stopped", (w2.runs, c2.state()["state"])  # it was not started again

    assert len(rows) == 9, "a timeline row was left out"
    for f, kw in rows:
        def go(f=f, kw=kw):
            w = Standin()
            w.start()
            f(w, client(w, **kw))
        go.__name__ = f.__name__
        timed(go)
        stop_all()


def restart_of_one_that_is_not_answering_is_just_a_start():
    w = Standin()
    c = client(w)
    c.restart()
    assert len(w.runs) == 1
    settled(c, "running")


def no_control_door_is_said_plainly_and_stop_needs_it():
    w = Standin(door=False)  # no token file, and Wbridge answers 404 to /admin
    w.start()
    c = client(w)
    s = c.state()
    assert s["state"] == "no_door" and s["door"] is False and "no control door yet" in s["message"], s
    try:
        c.stop("idle")
        raise AssertionError("stopped without a door")
    except ValueError as e:
        assert "no control door" in str(e)
    w2 = Standin(door=True)  # a token file but Wbridge answers 404 (an older Wbridge)
    w2.door = False
    w2.start()
    s = client(w2).state()
    assert s["state"] == "no_door" and s["door"] is True, s
    w3 = Standin(door=False)  # no door, and not running at all: stopped by its file, Start still works
    (w3.folder).mkdir(exist_ok=True)
    (w3.folder / "stopped").write_text("")
    c3 = client(w3)
    s = c3.state()
    assert s["state"] == "stopped" and s["door"] is False, s
    c3.start()
    assert w3.runs


def the_api_layer_answers_a_refused_option_a_backend_test_and_an_odd_backend_name():
    """Each row is one thing the Api layer (not the client) answers, on a stand-in of its own, started before it and put away after it."""
    rows = []

    def row(f):
        rows.append(f)
        return f

    @row
    def wbridges_refusal_comes_back_with_its_words_and_nothing_is_invented(w, a):
        status, out = a.call("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "extreme"}})
        assert status == 200 and out == {"ok": False, "message": "MAIN_EFFORT must be one of low, medium, high, xhigh, max", "field": None}, out
        assert w.options["MAIN_EFFORT"] == "high"
        status, out = a.call("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "low", "cache_split": False}})
        assert out["ok"] and out["options"]["options"]["MAIN_EFFORT"]["pending_restart"] is True and w.options["cache_split"] is False, out
        put = [x for x in w.seen if x[0] == "PUT" and x[1] == "/admin/options"][-1]
        assert json.loads(put[3]) == {"MAIN_EFFORT": "low", "cache_split": False}, put[3]  # the flat {NAME: value}, only what changed
        status, out = a.call("POST", "wbridge/options", {"values": {"MAIN_MODEL": None}})  # null removes the saved value
        assert out["ok"] and out["options"]["options"]["MAIN_MODEL"]["value"] is None and "MAIN_MODEL" not in w.saved, out
        w.broken = "options.json is broken: Unexpected token"  # a 409: its words, as they are
        status, out = a.call("POST", "wbridge/options", {"values": {"MAIN_MODEL": "x"}})
        assert out == {"ok": False, "message": "options.json is broken: Unexpected token", "field": None}, out
        status, out = a.call("POST", "wbridge/models", {"models": {"opus": {"tries": ["claude:claude-opus-5-5"]}}})
        assert out["ok"] is False and 'model "opus"' in out["message"] and "clashes" in out["message"], out
        status, out = a.call("POST", "wbridge/models", {"models": {"mine": {"tries": ["claude:claude-opus-5-5"], "params": {}}}})
        assert out["ok"] and out["models"]["models"]["mine"]["source"] == "route.json" and out["models"]["models"]["default"]["source"] == "built-in", out
        assert json.loads([x for x in w.seen if x[0] == "PUT" and x[1] == "/admin/models"][-1][3]) == {"models": {"mine": {"tries": ["claude:claude-opus-5-5"], "params": {}}}}
        assert not [x for x in w.seen if "/admin/profiles" in x[1]], "the old /admin/profiles was used"
        lab = {"name": "lab2", "kind": "openai", "url": "https://lab.example/v1", "models": ["m"], "key_env": "ROUTE_LAB2"}
        status, out = a.call("POST", "wbridge/backends", {"backends": [lab]})
        assert out["ok"] and w.backends == [lab], out
        got = out["backends"]["backends"]
        assert [b["name"] for b in got] == ["claude", "deepseek", "gpubox", "alpha", "beta", "lab2"] and got[5]["key_set"] is False and got[0]["source"] == "built-in", got
        status, out = a.call("POST", "wbridge/backends", {"backends": [{**lab, "key_env": "SOMETHING_ELSE"}]})
        assert out["ok"] is False and "ROUTE_<NAME>" in out["message"] and w.backends == [lab], out
        status, out = a.call("POST", "wbridge/backends", {"backends": [{**lab, "secret": "x"}]})
        assert out["ok"] is False and "unknown field" in out["message"], out

    @row
    def a_test_of_a_backend_says_what_it_said_and_a_down_wbridge_is_an_error(w, a):
        assert a.call("POST", "wbridge/test", {"backend": "deepseek"})[1] == {"ok": True, "seconds": 0.12, "error": None}
        assert a.call("POST", "wbridge/test", {"backend": "gpubox"})[1] == {"ok": False, "seconds": 0.12, "error": "asleep"}
        status, out = a.call("POST", "wbridge/test", {"backend": "nobody"})  # a 404 with Wbridge's words is not "no control door"
        assert status == 200 and out["ok"] is False and out["error"].startswith("no backend nobody"), (status, out)
        w.halt()
        status, out = a.call("POST", "wbridge/test", {"backend": "gpubox"})
        assert status == 400 and "didn't answer" in out["error"], (status, out)

    @row
    def a_test_names_a_backend_by_a_plain_name_only(w, a):
        for bad in ("..", ".", "a/b", "a b", "", "x?y", "é", "Deepseek", "a+b"):
            status, out = a.call("POST", "wbridge/test", {"backend": bad})
            assert status == 400, (bad, status, out)
        assert not [x for x in w.seen if x[1].startswith("/admin/test")]
        assert a.call("POST", "wbridge/test", {"backend": "deepseek-2.x_y"})[0] == 200  # (asked: Wbridge says it has none)
        assert [x[1] for x in w.seen if x[1].startswith("/admin/test")] == ["/admin/test/deepseek-2.x_y"]

    assert len(rows) == 3, "an Api row was left out"
    for f in rows:
        def go(f=f):
            w = Standin()
            w.start()
            f(w, api(w))
        go.__name__ = f.__name__
        timed(go)
        stop_all()


def wbridges_key_goes_to_the_keychain_under_its_name_is_never_sent_back_and_a_key_with_a_line_break_is_refused():
    from waudio import platforms as osd
    kept, real = {}, getattr(osd, "set_secret", None)
    osd.set_secret = lambda name, value: (kept.__setitem__(name, value) if value else kept.pop(name, None)) or True
    try:
        a = Api(SimpleNamespace(wbridge=None, hub=None, cfg={}))
        status, out = a.call("POST", "wbridge/key", {"value": " wb-key-123 "})
        assert status == 200 and out == {"saved": True} and kept == {"wbridge": "wb-key-123"}, (status, out, kept)
        assert a.call("POST", "wbridge/key", {"value": ""})[1] == {"saved": False} and not kept
        status, out = a.call("POST", "hub/key", {"name": "elsewhere", "value": "x"})
        assert status == 400 and not kept, (status, out)  # only a provider's, or Wbridge's own
        for bad in ("zzz1\nzzz2", "zzz1\r\nzzz2", "zzz\u00e9"):  # a key that is not one plain line is refused, kept nowhere, never echoed
            status, out = a.call("POST", "wbridge/key", {"value": bad})
            assert status == 400 and not kept and "zzz" not in json.dumps(out), (bad, status, out)
    finally:
        osd.set_secret = real


def a_token_that_is_not_one_plain_line_is_never_in_the_page_or_the_log():
    seen = []

    class Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    catch, logger = Catch(), logging.getLogger("waudio")
    logger.addHandler(catch)
    try:
        for bad in ("sneaky-one\nsneaky-two", "sneaky-one\r\nX-Injected: 1", "sneaky-\u00e9\u4e2d"):
            w = Standin(token="sneaky-one")
            (w.folder / "admin-token").write_text(bad + "\n")
            w.start()
            a = api(w)
            outs = [json.dumps(a.call("GET", "wbridge", {})), json.dumps(a.call("POST", "wbridge/stop", {"when": "now"})),
                    json.dumps(a.call("POST", "wbridge/options", {"values": {"MAIN_MODEL": "x"}})), json.dumps(a.call("POST", "wbridge/test", {"backend": "claude"}))]
            assert all("sneaky" not in o for o in outs), outs
            s = a.call("GET", "wbridge", {})[1]
            assert s["state"] == "no_door" and s["door"] is False and s["problem"] == BAD_TOKEN, s
            assert not w.seen, "a bad token was sent"
        assert not [m for m in seen if "sneaky" in m], seen
        assert Wbridge(base="http://127.0.0.1:1", folder=w.folder).token() is None
    finally:
        logger.removeHandler(catch)


# own test: a different client: a Wbridge subclass whose token() skips the file check, which no shared client has
def a_header_that_cannot_be_sent_never_reaches_the_pages_words_even_if_the_file_check_is_bypassed():
    w = Standin()
    w.start()

    class Sloppy(Wbridge):
        def token(self):
            return "leak-one\nleak-two"  # as if the file check let a line break by

    a = Api(SimpleNamespace(wbridge=Sloppy(base=w.base, folder=w.folder, run=w.runner, uid=501), hub=None))
    out = [json.dumps(a.call("POST", "wbridge/options", {"values": {"MAIN_MODEL": "x"}})), json.dumps(a.call("POST", "wbridge/test", {"backend": "claude"}))]
    assert all("leak" not in o for o in out), out
    assert "couldn't be made" in out[0], out[0]


def stop_now_sets_the_stopped_file_even_with_no_door_and_a_failing_write_has_no_path():
    w = Standin(door=False)  # no admin-token, nothing answering
    c = client(w)
    assert c.state()["state"] == "unreachable"
    c.stop("now")
    assert (w.folder / "stopped").exists() and c.state()["state"] == "stopped"
    other = Standin(door=False, folder=w.folder / "stopped" / "inside")  # a folder that can't be made
    c2 = client(other)
    try:
        c2.stop("now")
        raise AssertionError("a write that failed was taken as done")
    except ValueError as e:
        assert str(w.folder) not in str(e) and "stopped file" in str(e), e


# own test: a different runner and threads: a launchctl stand-in that blocks on a gate while other calls overlap it
def one_start_stop_or_restart_at_a_time_and_one_client():
    w = Standin()
    w.start()
    gate, ran = __import__("threading").Event(), []

    def slow(argv):
        ran.append(argv)
        gate.wait(5)
        return 0, ""

    c = Wbridge(base=w.base, folder=w.folder, run=slow, uid=501, poll_s=0.05)
    (w.folder / "stopped").write_text("")
    first = __import__("threading").Thread(target=c.start)
    first.start()
    assert wait(lambda: ran, 5)
    again = c.start()  # a second Start while one is under way: ignored, the state comes back
    assert "state" in again and len(ran) == 1, (again, ran)
    assert c.stop("now")["state"] and c.restart()["state"], "a stop or restart during a start wasn't ignored"
    gate.set()
    first.join(5)
    assert len(ran) == 1 and w.up
    apps = [SimpleNamespace(wbridge=None, hub=None) for _ in range(1)]
    made, ths = [], []
    for _ in range(8):
        t = __import__("threading").Thread(target=lambda: made.append(Api(apps[0])._wbridge()))
        ths.append(t)
        t.start()
    for t in ths:
        t.join(5)
    assert len(made) == 8 and len({id(m) for m in made}) == 1, "two first calls made two clients"


def after_any_action_ends_by_any_path_the_next_one_is_accepted():
    from waudio.wbridge import STOP_WAIT_S, RESTART_WAIT_S
    assert STOP_WAIT_S >= 930 and RESTART_WAIT_S >= 930, "the waits end before Wbridge's own 900 s cap does"

    def next_start_goes_through(c, w):
        before = len(w.runs)
        assert c.acting is False, "an action is still marked as under way"
        c.start()
        assert len(w.runs) == before + 1, "the next Start was ignored"

    w = Standin()  # restart while nothing answers (the page's button then says Restart), then Stop and Start
    c = client(w)
    c.restart()
    assert len(w.runs) == 1 and c.acting is False, (w.runs, c.acting)
    settled(c, "running")
    c.stop("now")  # it reaches the door
    assert [x[1] for x in w.seen if x[1] == "/admin/stop"] == ["/admin/stop"], "Stop was ignored after a Restart"
    settled(c, "stopped")
    next_start_goes_through(c, w)
    settled(c, "running")
    w2 = Standin()  # a start that launchctl can't do
    c2 = Wbridge(base=w2.base, folder=w2.folder, run=lambda argv: (113, "Could not find service"), uid=501)
    try:
        c2.start()
    except ValueError:
        pass
    assert c2.acting is False
    w3 = Standin(door=False)  # a stop with no door
    w3.start()
    c3 = client(w3)
    try:
        c3.stop("idle")
    except ValueError:
        pass
    assert c3.acting is False
    w4 = Standin()  # a restart whose stop Wbridge refuses (the token isn't taken)
    w4.start()
    c4 = client(w4)
    w4.token = "rotated"
    try:
        c4.restart()
        raise AssertionError("a refused stop was taken as done")
    except ValueError:
        pass
    assert c4.acting is False and c4.restarting is False
    w4.token = TOKEN
    c4.restart()  # and it works after that
    settled(c4, "running")
    assert wait(lambda: c4.acting is False, 5)
    next_start_goes_through(c4, w4)


# own test: a different client: raw sockets to the stand-in and a client whose base is localhost, not the shared 127.0.0.1 one
def the_door_rules_wrong_token_localhost_empty_origin_and_options_checked_before_409():
    w = Standin()
    w.start()
    conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=5)
    conn.request("GET", "/admin/status", headers={"Authorization": "Bearer wrong"})
    assert conn.getresponse().status == 401
    conn.close()
    conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=5)
    conn.request("GET", "/admin/status", headers={"Authorization": f"Bearer {TOKEN}", "Origin": ""})
    assert conn.getresponse().status == 403, "an empty Origin header was let in"
    conn.close()
    c = Wbridge(base=f"http://localhost:{w.port}", folder=w.folder, run=w.runner, uid=501)
    s = c.call("GET", "/admin/status")
    assert s["started"].endswith("Z") and __import__("datetime").datetime.fromisoformat(s["started"].replace("Z", "+00:00"))
    assert w.seen[-1][2]["Host"] == f"localhost:{w.port}", w.seen[-1][2]
    w.broken = "options.json is broken: x"  # a bad value is a 400 first, the broken file is a 409 for a good one
    assert api(w).call("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "extreme"}})[1]["message"].startswith("MAIN_EFFORT must be")
    assert "broken" in api(w).call("POST", "wbridge/options", {"values": {"MAIN_EFFORT": "low"}})[1]["message"]


try:
    for f in (a_call_carries_the_token_read_fresh_and_never_an_origin, the_stand_in_itself_refuses_an_origin_a_wrong_host_and_no_token,
              the_token_never_reaches_the_page, start_removes_the_stopped_file_kicks_the_watchdog_and_waits_for_it_to_answer,
              a_start_that_launchctl_cannot_do_says_so_in_words, a_wbridge_that_should_run_and_doesnt_answer_is_not_answering,
              stop_restart_and_the_state_each_run_on_a_timeline_of_their_own, restart_of_one_that_is_not_answering_is_just_a_start,
              no_control_door_is_said_plainly_and_stop_needs_it,
              the_api_layer_answers_a_refused_option_a_backend_test_and_an_odd_backend_name,
              wbridges_key_goes_to_the_keychain_under_its_name_is_never_sent_back_and_a_key_with_a_line_break_is_refused,
              a_token_that_is_not_one_plain_line_is_never_in_the_page_or_the_log,
              a_header_that_cannot_be_sent_never_reaches_the_pages_words_even_if_the_file_check_is_bypassed,
              stop_now_sets_the_stopped_file_even_with_no_door_and_a_failing_write_has_no_path,
              one_start_stop_or_restart_at_a_time_and_one_client, after_any_action_ends_by_any_path_the_next_one_is_accepted,
              the_door_rules_wrong_token_localhost_empty_origin_and_options_checked_before_409):
        timed(f)
        stop_all()
finally:
    stop_all()
print("wbridge client checks: ok")
