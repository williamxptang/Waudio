#!/usr/bin/env python3
"""The hub's LLM is Wbridge's alone (no setting; backend/waudio/hub/server.py, backends.Wbridge), against a stand-in
Wbridge (wbridge_kit.py): the caller's request, as the hub checked it (the parsed copy, so what is checked is what Wbridge reads),
reaches /route/v1 and the answer comes back byte for byte (streamed,
with a tool call, or one JSON body), with Wbridge's key from the keychain and the caller's own token never sent on; a
caller without a token (or one not allowed that profile) never reaches it; Wbridge not running is a 503 in OpenAI's shape
saying so; /v1/models lists Wbridge's profiles to a caller allowed the LLM, and is the asr/tts/ocr catalog alone (200) when Wbridge
is down or the caller may not use the LLM; the call is counted as the caller's; and an older config.toml that still names
the retired llm, llm_profiles, providers and llm_via is read and ignored: the call goes to Wbridge all the same.

  python3 backend/tests/test_hub_wbridge.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from waits import SLOW
# needs: macos
import http.client, json, logging, threading, time
from modelserver_kit import timed
from hub_kit import ask, hub, log_lines, stop_all
from wbridge_kit import CHUNKS, CTX_400, ERROR_EVENT, KEY, ONE, Standin, wait
from waudio import NAME
from waudio.hub.settings import SettingsError, parse

BODY = b'{"model":"fast",  "stream": true,"messages":[{"role":"user","content":"h\xc3\xa9llo \\u2603"}],"tools":[{"type":"function","function":{"name":"lookup"}}]}'


def wbridge_hub(standin, **table):
    return hub({"wbridge_url": standin.route, **table}, keys={"wbridge": KEY})


def posts(standin):
    return [x for x in standin.seen if x[0] == "POST" and x[1].startswith("/route/v1/")]


def wbridges_answers_go_through_byte_for_byte_streamed_plain_completions_refusals_errors_pings_and_its_backend_name():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    token = h.callers.add("tester", profiles=["*"])
    got = ask(h, "POST", "/v1/chat/completions", BODY, token)  # streamed, with a tool call
    assert got["status"] == 200, got
    assert got["headers"]["content-type"].startswith("text/event-stream"), got["headers"]
    assert got["body"] == b"".join(CHUNKS), got["body"]  # Wbridge's bytes, tool call and all
    sent = posts(w)
    assert len(sent) == 1 and sent[0][1] == "/route/v1/chat/completions", sent
    assert json.loads(sent[0][3]) == json.loads(BODY), sent[0][3]  # the request as parsed, nothing else added or lost
    assert "\u00e9llo \u2603".encode() in sent[0][3], sent[0][3]  # (written whole, not as \\u escapes)
    assert sent[0][2]["Authorization"] == f"Bearer {KEY}", sent[0][2]
    assert token not in json.dumps(sent[0][2]) and token.encode() not in sent[0][3]
    assert wait(lambda: log_lines(h)), "the call was never counted"
    line = log_lines(h)[-1]
    assert line["caller"] == "tester" and line["backend"] == "wbridge" and line["status"] == 200, line
    assert line["tokens_in"] == 13 and line["tokens_out"] == 5, line  # counted from Wbridge's own usage
    raw = b'{"model":"opus", "messages":[{"role":"user","content":"hi"}]}'  # one JSON body, then the completions path
    got = ask(h, "POST", "/v1/chat/completions", raw, token)
    assert got["status"] == 200 and json.loads(got["body"]) == ONE, got
    got = ask(h, "POST", "/v1/completions", b'{"model":"opus","prompt":"hi"}', token)
    assert got["status"] == 200, got
    assert [x[1] for x in posts(w)] == ["/route/v1/chat/completions"] * 2 + ["/route/v1/completions"], posts(w)
    assert json.loads(posts(w)[1][3]) == json.loads(raw)
    backend = f"x-{NAME.lower()}-backend"
    ctx = {"content-type": "application/json"}
    rows = (  # (the request, the status, the body as bytes or as JSON, headers that must be there)
        ({"model": "refuse-me", "messages": []}, 400, {"error": {"message": "no such profile: refuse-me"}}, {}),
        ({"model": "error-event", "stream": True, "messages": []}, 200, b"".join(ERROR_EVENT), {}),  # its error event, not the hub's 502
        ({"model": "ctx-400", "messages": []}, 400, CTX_400, ctx),  # its own words and codes, not re-worded
        ({"model": "pings", "stream": True, "messages": []}, 200, b": ping\n\n" * 4 + b"".join(CHUNKS), {}),
        ({"model": "says-waudio", "messages": []}, 200, None, {backend: "wbridge:gpubox"}),
        ({"model": "says-wbridge", "messages": []}, 200, None, {backend: "wbridge:gpubox"}),
        ({"model": "opus", "messages": []}, 200, None, {backend: "wbridge:claude"}),
        ({"model": "opus", "stream": True, "messages": []}, 200, None, {backend: "wbridge"}),  # it says nothing: just wbridge
    )
    for request, status, body, headers in rows:
        got = ask(h, "POST", "/v1/chat/completions", request, token)
        assert got["status"] == status, (request["model"], got["status"], got["body"][:200])
        if isinstance(body, dict):
            assert json.loads(got["body"]) == body, (request["model"], got["body"])
        elif body is not None:
            assert got["body"] == body, (request["model"], got["body"])
        for name, value in headers.items():  # may be empty: most rows name no header
            assert got["headers"][name] == value, (request["model"], got["headers"])
    sent = len(posts(w))
    wrong = hub({"wbridge_url": w.route}, keys={"wbridge": "not-its-key"})
    token = wrong.callers.add("tester", profiles=["*"])
    got = ask(wrong, "POST", "/v1/chat/completions", BODY, token)
    assert got["status"] == 401 and json.loads(got["body"]) == {"error": {"message": "wrong key"}}, got  # its own 401, as it said it
    nokey = hub({"wbridge_url": w.route}, keys={})
    token = nokey.callers.add("tester", profiles=["*"])
    got = ask(nokey, "POST", "/v1/chat/completions", BODY, token)
    assert got["status"] == 502 and "key" in json.loads(got["body"])["error"]["message"], got
    assert len(posts(w)) == sent + 1, "a call with no key was sent without one"


# own test: a state that can't be shared: it counts from a stand-in nothing has called yet (`not posts(w)`), which every check that goes through spoils
def a_caller_or_a_request_that_is_refused_never_reaches_wbridge():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    mine = h.callers.add("limited", profiles=["fast"])
    for token, body, status in ((None, BODY, 401), ("wh_not-a-token", BODY, 401),
                                (mine, b'{"model":"opus","messages":[]}', 403)):  # a profile it isn't allowed
        got = ask(h, "POST", "/v1/chat/completions", body, token)
        assert got["status"] == status, (token, got["status"], got["body"][:200])
    assert not posts(w), "a refused call reached Wbridge"
    assert ask(h, "POST", "/v1/chat/completions", BODY, mine)["status"] == 200 and len(posts(w)) == 1
    token = h.callers.add("tester", profiles=["*"])
    for model in ("", "  ", None, 5, True, ["a"]):  # the model must be a name or left out
        got = ask(h, "POST", "/v1/chat/completions", {"model": model, "messages": []}, token)
        assert got["status"] == 400 and "model" in json.loads(got["body"])["error"]["message"], (model, got["status"])
    assert len(posts(w)) == 1, "a call with a bad model reached Wbridge"
    got = ask(h, "POST", "/v1/chat/completions", b'{"messages":[{"role":"user","content":"\xc3\xa9"}], "x": 1}', token)
    assert got["status"] == 200
    sent = json.loads(posts(w)[1][3])
    assert sent == {"messages": [{"role": "user", "content": "\u00e9"}], "x": 1, "model": "default"}, sent  # only that field added
    only_default = h.callers.add("onlydefault", profiles=["default"])
    assert ask(h, "POST", "/v1/chat/completions", {"model": "", "messages": []}, only_default)["status"] == 400
    assert ask(h, "POST", "/v1/chat/completions", {"model": "opus", "messages": []}, only_default)["status"] == 403
    assert len(posts(w)) == 2


def wbridge_not_running_is_a_503_in_openais_shape_and_comes_back():
    w = Standin()  # never started: nothing answers at its port
    h = wbridge_hub(w)
    token = h.callers.add("tester", profiles=["*"])
    got = ask(h, "POST", "/v1/chat/completions", BODY, token)
    err = json.loads(got["body"])["error"]
    assert got["status"] == 503 and err["message"] == "Wbridge isn't running", (got["status"], err)
    assert err["code"] == 503 and err["type"], err
    again = ask(h, "POST", "/v1/chat/completions", BODY, token)  # no cool-down: asked again, it answers when it is back
    assert again["status"] == 503
    w.start()
    got = ask(h, "POST", "/v1/chat/completions", BODY, token)
    assert got["status"] == 200 and got["body"] == b"".join(CHUNKS)


# own test: a GET of a list, not a call: two callers of different grants and a second stand-in that is never started
def models_are_wbridges_profiles_limited_to_what_the_caller_may_use():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    every, mine = h.callers.add("every", profiles=["*"]), h.callers.add("limited", profiles=["fast"])
    ids = lambda t: [m["id"] for m in json.loads(ask(h, "GET", "/v1/models", None, t)["body"])["data"]]
    assert ids(every) == ["fast", "opus"], ids(every)
    assert ids(mine) == ["fast"], ids(mine)
    down = Standin()
    dead = wbridge_hub(down)
    got = ask(dead, "GET", "/v1/models", None, dead.callers.add("x", profiles=["*"]))
    out = json.loads(got["body"])
    assert got["status"] == 200 and out["data"] == [], got  # the catalog never fails with Wbridge
    assert set(out[NAME.lower()]) >= {"asr", "tts", "ocr"} and out["wbridge"]["state"], out  # still there, with a short note
    nollm = h.callers.add("nollm", services=["asr", "tts"], profiles=["*"])  # not allowed the LLM: no Wbridge list, no call to it
    seen = len(w.seen)
    out = json.loads(ask(h, "GET", "/v1/models", None, nollm)["body"])
    assert out["data"] == [] and "wbridge" not in out and "asr" in out[NAME.lower()], out
    assert len(w.seen) == seen, "a caller not allowed the LLM made the hub ask Wbridge for its list"


def the_apps_own_question_goes_to_the_profile_it_names():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    out = h.ask_llm("fast", "Say hi.")
    assert out["text"] == "from wbridge" and out["backend"] == "wbridge:claude", out
    assert json.loads(posts(w)[-1][3])["model"] == "fast"


# own test: a different hub: an older config.toml's retired settings, so there is no Wbridge hub to share
def an_older_config_that_names_its_own_llm_routing_is_ignored_and_the_call_goes_to_wbridge():
    w = Standin()
    w.start()
    old = {"llm": ["server:qwen4", "deepseek:deepseek-chat"], "llm_profiles": {"fast": ["claude:claude-sonnet-5-5"]}, "llm_via": "",
           "providers": {"deepseek": {"url": "https://api.deepseek.com/v1", "models": ["deepseek-chat"]},
                         "claude": {"kind": "claude", "command": "~/.local/bin/claude", "models": ["claude-sonnet-5-5"]}}}
    h = hub({**old, "wbridge_url": w.route}, keys={"wbridge": KEY, "deepseek": "sk-not-for-wbridge"})  # (that key is never sent on)
    assert sorted(h.router.backends) == ["wbridge"], sorted(h.router.backends)  # no provider backend, no model server's LLM
    token = h.callers.add("tester", profiles=["*"])
    got = ask(h, "POST", "/v1/chat/completions", {"model": "fast", "messages": [{"role": "user", "content": "hi"}], "stream": True}, token)
    assert got["status"] == 200 and got["body"] == b"".join(CHUNKS), got  # Wbridge's answer, not a provider's
    assert [x[1] for x in posts(w)] == ["/route/v1/chat/completions"] and posts(w)[0][2]["Authorization"] == f"Bearer {KEY}", posts(w)
    assert json.loads(posts(w)[0][3])["model"] == "fast"  # the caller's profile, passed on as it came
    assert "sk-not-for-wbridge" not in json.dumps(posts(w)[0][2])
    bare = ask(h, "POST", "/v1/chat/completions", {"messages": []}, token)  # no model: Wbridge's "default"
    assert bare["status"] == 200 and json.loads(posts(w)[1][3])["model"] == "default", bare


def the_setting_is_checked():
    for table in ({"wbridge_url": "http://example.com/route/v1"},
                  {"wbridge_url": "https://evil.example/route/v1"}, {"wbridge_url": "https://127.0.0.1:11434/route/v1"},
                  {"wbridge_url": "http://127.0.0.1.evil.example/route/v1"}, {"wbridge_url": "http://x@127.0.0.1:11434/route/v1"}):
        try:
            parse(table)
        except SettingsError:
            continue
        raise AssertionError(f"{table} was accepted")
    for url in ("http://127.0.0.1:11434/route/v1", "http://localhost:9/route/v1", "http://[::1]:5/route/v1"):
        assert parse({"wbridge_url": url}).wbridge_url == url, url
    # a provider that once had the name "wbridge" (and its key, which is Wbridge's) is no longer a thing: ignored, so a call
    # still goes to Wbridge and the old provider's own url is never called
    w = Standin()
    w.start()
    h = wbridge_hub(w, providers={"wbridge": {"url": "http://127.0.0.1:9/v1"}}, llm_via="wbridge")
    token = h.callers.add("tester", profiles=["*"])
    assert ask(h, "POST", "/v1/chat/completions", {"model": "fast", "messages": []}, token)["status"] == 200 and len(posts(w)) == 1


# own test: the request as Wbridge reads it: a repeated key and a selector field, which the byte-for-byte check never sends
def what_is_checked_is_what_wbridge_reads():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    only = h.callers.add("onlyfast", profiles=["fast"])
    twice = b'{"model":"fast","model":"opus","messages":[]}'  # parsers differ on a repeated key: the last wins here
    got = ask(h, "POST", "/v1/chat/completions", twice, only)
    assert got["status"] == 403, got  # checked as "opus", and refused
    twice = b'{"model":"opus","model":"fast","messages":[]}'
    got = ask(h, "POST", "/v1/chat/completions", twice, only)
    assert got["status"] == 200, got
    sent = posts(w)[-1][3]
    assert json.loads(sent)["model"] == "fast" and sent.count(b'"model"') == 1, sent  # one "model", the one checked
    for extra in ({"models": ["opus"]}, {"models": "opus"}):  # another way some servers choose a profile
        got = ask(h, "POST", "/v1/chat/completions", {"model": "fast", "messages": [], **extra}, only)
        assert got["status"] == 400 and "models" in json.loads(got["body"])["error"]["message"], got
    assert len(posts(w)) == 1, "a refused request reached Wbridge"


def a_missing_key_is_no_warning_and_a_refused_one_is():
    """Nothing needs Wbridge's key until a program asks the LLM through the hub: without one nothing is on the owner's
    list, not even after such a call (the program is told). A saved key Wbridge refuses is."""
    listed = lambda: "wbridge-refused" in {a["key"] for a in h.attention.list()}
    w = Standin()
    w.start()
    h = hub({"wbridge_url": w.route}, keys={})
    b = h.router.backends["wbridge"]
    assert h.router.check("wbridge") == (True, False)  # (the hub's own look may have said so already) reachable, but not ready: no key
    assert not listed(), h.attention.list()
    got = ask(h, "POST", "/v1/chat/completions", {"model": "fast", "messages": []}, h.callers.add("tester", profiles=["*"]))
    assert got["status"] >= 400 and "no key here" in json.loads(got["body"])["error"]["message"], got
    assert not posts(w) and not listed(), h.attention.list()
    assert not b.wants_probe(), "no more probes while no key is saved"
    assert not [x for x in w.seen if x[0] == "GET"], "a probe reached Wbridge without a key"
    b.set_key(KEY)  # saved
    assert b.wants_probe() and h.router.check("wbridge") == (True, True)
    assert not listed(), h.attention.list()
    b.set_key("wh_not-the-key")
    assert h.router.check("wbridge") == (True, False) and listed(), "a saved key Wbridge refuses is the owner's to fix"
    b.set_key("")  # removed: nothing left to fix
    h.router.check("wbridge")
    assert not listed(), h.attention.list()


def a_wbridge_that_is_off_is_no_warning():
    """Off, or stopped by the owner: its own page says it, and a program that asks is told."""
    w = Standin()  # never started: nothing answers there
    h = wbridge_hub(w)
    now = [h.router.clock()]
    h.router.clock = lambda: now[0]
    for _ in range(2):
        assert h.router.check("wbridge") == (False, False)
        now[0] += 600
    assert not [a["key"] for a in h.attention.list() if a["key"].startswith("wbridge")], h.attention.list()


def a_key_just_saved_is_never_undone_by_an_older_read():
    from waudio.hub.backends import Wbridge
    reading, go = threading.Event(), threading.Event()

    def slow(name):  # the keychain, read before the save, answering after it
        reading.set(); go.wait(10)
        return None
    b = Wbridge("http://127.0.0.1:9/route/v1", secret=slow)
    assert b.key_saved() is False and reading.wait(10 * SLOW)
    b.set_key(KEY)
    go.set()
    end = time.monotonic() + 10
    while b._refreshing and time.monotonic() < end:
        time.sleep(0.01)
    assert not b._refreshing and b.key_saved(), "the older read took the saved key away"


def a_call_the_router_carries_without_a_key_lists_nothing_either():
    from waudio.hub.errors import HubError
    h = hub({}, keys={})
    h.router._failed("wbridge", HubError("refused", "Wbridge has no key here"))
    assert not [a for a in h.attention.list() if a["key"].startswith("wbridge")], h.attention.list()


# own test: a different client: a raw http.client connection that is closed mid-answer, which `ask` (one whole answer) cannot do
def a_caller_that_leaves_closes_the_connection_to_wbridge():
    w = Standin()
    w.start()
    h = wbridge_hub(w)
    token = h.callers.add("tester", profiles=["*"])
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=10)
    c.request("POST", "/v1/chat/completions", json.dumps({"model": "hang", "stream": True, "messages": []}),
              {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    r = c.getresponse()
    assert r.status == 200 and r.read1(100)
    assert not w.upstream_closed
    c.close()  # the caller leaves
    assert wait(lambda: w.upstream_closed, 8), "Wbridge's answer was left running after its caller left"


def a_key_with_a_line_break_is_never_in_an_answer_or_the_log():
    seen = []

    class Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    catch, logger = Catch(), logging.getLogger("waudio")
    logger.addHandler(catch)
    try:
        w = Standin()
        w.start()
        for key in ("secret-part-one\nsecret-part-two", "secret-one\r\nX-Injected: 1"):
            h = hub({"wbridge_url": w.route}, keys={"wbridge": key})
            token = h.callers.add("tester", profiles=["*"])
            got = ask(h, "POST", "/v1/chat/completions", BODY, token)
            assert got["status"] == 502 and b"secret" not in got["body"], got
            time.sleep(0.3)
            assert not [m for m in seen if "secret" in m], seen
        assert not posts(w)
    finally:
        logger.removeHandler(catch)


try:
    for f in (wbridges_answers_go_through_byte_for_byte_streamed_plain_completions_refusals_errors_pings_and_its_backend_name,
              a_caller_or_a_request_that_is_refused_never_reaches_wbridge, wbridge_not_running_is_a_503_in_openais_shape_and_comes_back,
              models_are_wbridges_profiles_limited_to_what_the_caller_may_use,
              the_apps_own_question_goes_to_the_profile_it_names, an_older_config_that_names_its_own_llm_routing_is_ignored_and_the_call_goes_to_wbridge,
              the_setting_is_checked, what_is_checked_is_what_wbridge_reads,
              a_missing_key_is_no_warning_and_a_refused_one_is, a_wbridge_that_is_off_is_no_warning,
              a_key_just_saved_is_never_undone_by_an_older_read, a_call_the_router_carries_without_a_key_lists_nothing_either, a_caller_that_leaves_closes_the_connection_to_wbridge,
              a_key_with_a_line_break_is_never_in_an_answer_or_the_log):
        timed(f)
        stop_all()
finally:
    stop_all()
print("hub through wbridge checks: ok")
