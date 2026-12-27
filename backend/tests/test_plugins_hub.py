#!/usr/bin/env python3
"""Plugins and the real hub (backend/waudio/plugins/host.py, backend/waudio/hub/; the example plugin
examples/hello-hub): the example's page, check and actions work (reading aloud with a voice the hub lists, never a
guessed one), and its hub calls are logged and counted under its
own name; a plugin's call to a service outside its `uses` is refused by the hub; its token lets it use nothing more
once its process ends (forgotten, turned off, stopped when idle, or changed); the hub refuses a plugin's sound in
quiet hours whatever its action declared; a plugin's day's cap holds, and a new approval keeps it.

Its actions from outside (hub/grants.py, server.py, host.py run_for; docs/hub.md "Session grants"): a session grant
is given only on the owner's Allow in a dialog that shows the asker's code, and its token only once; a grant reaches
only its plugin's actions and jobs (no service, no other plugin), as does a caller given plugin:<id>, and nothing
else does; an action that changes something runs only on the owner's Allow at that moment (always-allowed ones
without asking; a caller can't say yes itself); a grant ends on time, unused, revoked, with its plugin turned off or
forgotten; asks are one at a time and few, a No pauses the asker (No's to several pause every ask: a renamed asker
gains nothing; a probe for a plugin costs an ask), and a bad ask, a web page or another host is refused; a plugin
turned off while its dialog is open gets no grant; a grant reaches no service and none of the hub's lists; the dialog
shows the params whole and safe (too long: refused, never shown cut); three No's end a grant; an action that can't
run never asks; plugin calls count toward the cap, a job's polls don't; one dialog at a time, and only the owner's
own Allow is a yes (only their own No counts against a grant); a grant revoked while its dialog is open runs nothing;
an ask's body is small; the app links the owner's dialog, and macOS's dialog is read right.

  python3 backend/tests/test_plugins_hub.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import json, threading, time
from pathlib import Path
from modelserver_kit import timed, wait_for
from waudio import NAME
from hub_kit import MacStandin, ask, hub, log_lines, stop_all as stop_hubs
from plugin_kit import EXAMPLE, SCRATCH, host, plugin, root, stop_all

EX = "examples.hello-hub"


class OtherVoices(MacStandin):
    """This Mac with voices the example can't know in advance: it reads only with one of them."""

    def voices(self):
        return ["en-gb-ada", "tom"]

    def speak(self, text, voice, persona, mood, on_chunk, gone, on_rate):
        if voice not in self.voices():
            from waudio.engine import tts
            raise tts.VoiceMissing(voice)
        return super().speak(text, voice, persona, mood, on_chunk, gone, on_rate)


def the_example_plugin_works_and_its_calls_are_its_own():
    played = []
    h = hub(None, mac=OtherVoices(), llm=True, played=played)
    ph = host(EXAMPLE.parent, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
    assert [p["id"] for p in ph.list()] == [EX], ph.problems
    ph.approve(EX)
    page = ph.page(EX)
    assert page["rows"][0] == {"label": "Hub", "value": "reachable", "tone": "ok"}, page
    assert all(r["tone"] == "ok" for r in ph.check(EX)["rows"])
    cases = [  # (action, words its message holds, the owner's yes)
        ("ask", "from wbridge", False),
        ("read-page", "read on this mac", False),
        ("speak", "said hello", False),
        ("save-note", "saved", True),
    ]
    assert cases
    for action, words, yes in cases:
        out = ph.run(EX, action, confirmed=yes)
        assert out["ok"] and words in out["message"], (action, out)
    job = ph.run(EX, "round-trip")["job"]
    assert wait_for(lambda: ph.job(job)["done"], within=20), ph.job(job)
    assert ph.job(job)["result"] == {"ok": True, "message": "heard: hello from this mac"}, ph.job(job)
    assert played == [("Hello from a plugin.", None, None)], played
    assert wait_for(lambda: len([l for l in log_lines(h) if l["caller"] == f"plugin.{EX}"]) >= 6, within=3)
    mine = {l["service"] for l in log_lines(h) if l["caller"] == f"plugin.{EX}"}
    assert {"llm", "ocr", "speak", "tts", "asr", "catalog"} <= mine, mine
    day = h.usage.summary(1)[h.usage.today()][f"plugin.{EX}"]
    services = [l for l in log_lines(h) if l["caller"] == f"plugin.{EX}" and l["service"] not in ("catalog", "status")]
    assert day["calls"] == len(services) and day["looks"] >= 1, day  # its calls, and its reads of the hub's lists


def a_call_outside_its_uses_is_refused_by_the_hub():
    h = hub(None, mac=MacStandin(), llm=True)
    cases = [  # (its uses, the service it calls, answered 200?)
        (["llm"], "llm", True),
        (["llm"], "tts", False),
    ]
    assert cases
    for uses, service, allowed in cases:
        r = root()
        plugin(r, flags=("--use", service), uses=uses)
        ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
        ph.approve("tests.standin")
        out = ph.run("tests.standin", "use")
        assert out["ok"] == allowed and out["message"] == ("200" if allowed else "403"), (uses, service, out)
        ph.forget("tests.standin")  # the next case makes its own


def token_of(ph, pid="tests.standin"):
    """The token its running process was given (in its hello)."""
    ph.page(pid)
    return ph.plugins[pid].token


def a_plugins_token_is_worth_nothing_once_its_process_ends():
    h = hub(None, mac=MacStandin(), llm=True)
    cases = ["forgotten", "turned off", "stopped when idle", "changed"]
    assert cases
    for how in cases:
        r = root()
        folder = plugin(r, uses=["llm"])
        ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
        ph.approve("tests.standin")
        token = token_of(ph)
        assert h.callers.who(token) is not None, how
        if how == "forgotten":
            ph.forget("tests.standin")
        elif how == "turned off":
            ph.turn_off("tests.standin")
        elif how == "stopped when idle":
            ph.policy.idle_stop_s = 0
            ph.stop_idle()
        else:
            (folder / "new.txt").write_text("an update")
            ph.scan()
        assert h.callers.who(token) is None, f"{how}: its token still works"
        ph.forget("tests.standin")


def the_hub_refuses_a_plugins_sound_in_quiet_hours():
    cases = [  # (quiet hours, answered 200?)
        ("00:00-23:59", False),  # always quiet: refused, though its action didn't say it makes sound
        ("00:00-00:00", True),
    ]
    assert cases
    for quiet, allowed in cases:
        played = []
        h = hub(None, mac=MacStandin(), llm=True, played=played)
        r = root()
        plugin(r, flags=("--use", "speak"), uses=["speak"])
        ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}", quiet=quiet)
        ph.approve("tests.standin")
        out = ph.run("tests.standin", "use")
        assert out["message"] == ("200" if allowed else "403") and bool(played) == allowed, (quiet, out, played)


def a_plugins_day_cap_holds_and_a_new_approval_keeps_it():
    h = hub(None, mac=MacStandin(), llm=True)
    r = root()
    plugin(r, flags=("--use", "llm"), uses=["llm"])
    ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}", daily_calls=1)
    ph.approve("tests.standin")
    assert [ph.run("tests.standin", "use")["message"] for _ in range(2)] == ["200", "429"]
    ph.policy.daily_calls = 5  # the default for new plugins changes; this one's cap stays as it was
    ph.approve("tests.standin")
    assert ph.run("tests.standin", "use")["message"] == "429"


OWN = f"/v1/{NAME.lower()}"
SI = "tests.standin"
CODE = "maple-tiger-seven"


class Owner:
    """The owner at the dialog: answers as told (True Allow, False Deny), and keeps what each dialog said."""

    def __init__(self, answer=True, hold=None):
        self.answer, self.hold, self.seen, self.buttons = answer, hold, [], []

    def __call__(self, title, text, timeout_s, remember=None):
        self.seen.append(text)
        self.buttons.append(remember)
        if self.hold is not None:
            self.hold.wait(10)
        return self.answer


def outside(owner=None, table=None, always=()):
    """A hub with the stand-in plugin approved, the owner's dialog answered by owner."""
    h = hub(table, mac=MacStandin())
    r = root()
    plugin(r, uses=["llm"])
    ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}", always=always)
    ph.approve(SI)
    ph.ask_owner = owner
    h.grants.prompt.fn = owner
    return h, ph


def asked(h, plugin=SI, code=CODE, caller="claude-code", headers=None):
    return ask(h, "POST", f"{OWN}/grants", {"caller": caller, "plugin": plugin, "code": code}, headers=headers)


def answer_of(h, r):
    """The ask's answer once the owner gave it."""
    assert r["status"] == 200, r
    path = json.loads(r["body"])["poll"]
    out = {}
    assert wait_for(lambda: out.update(json.loads(ask(h, "GET", path)["body"])) or out.get("state") != "pending", 5)
    return out, path


def grant(h, **k):
    out, _ = answer_of(h, asked(h, **k))
    assert out["state"] == "allowed", out
    return out["token"]


def act(h, token, action="change", params=None, plugin=SI, body=None):
    r = ask(h, "POST", f"{OWN}/plugins/{plugin}/actions/{action}", body if body is not None else {"params": params or {}},
            token=token)
    return r["status"], json.loads(r["body"]) if r["body"] else None


def a_session_grant_is_given_only_on_the_owners_allow():
    cases = [  # (the owner's answer: True Allow, False Deny, None no dialog on this platform, the state the asker gets)
        (True, "allowed"),
        (False, "denied"),
        (None, "denied"),
    ]
    assert cases
    for answer, state in cases:
        owner = Owner(answer) if answer is not None else None
        h, ph = outside(owner)
        out, path = answer_of(h, asked(h))
        assert out["state"] == state, (answer, out)
        if owner is not None:
            assert len(owner.seen) == 1 and CODE in owner.seen[0] and "claude-code" in owner.seen[0], owner.seen
        if state == "allowed":
            assert out["token"].startswith("wg_") and out["expires_in"] == 3600, out
            assert json.loads(ask(h, "GET", path)["body"]) == {"state": "taken"}  # its token is given once
            assert out["token"] not in json.dumps(h.grants.list())  # the owner's list never holds it
        else:
            assert "token" not in out


# own test: what the plugin hears, not the grant itself
def the_plugin_hears_of_its_grant_only_on_the_owners_allow():
    """On the owner's Allow the plugin is told whom it was granted to (it can get ready then);
    on a Deny it hears nothing."""
    import tempfile
    cases = [(True, [{"by": "claude-code"}]), (False, [])]
    assert cases
    for answer, told in cases:
        seen = Path(tempfile.mkdtemp(dir=str(SCRATCH))) / "seen.jsonl"
        h = hub(None, mac=MacStandin())
        r = root()
        plugin(r, uses=["llm"], flags=("--seen", str(seen)))
        ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
        ph.approve(SI)
        ph.ask_owner = h.grants.prompt.fn = Owner(answer)
        out, _ = answer_of(h, asked(h))
        heard = lambda: [m["granted"] for m in map(json.loads, seen.read_text().splitlines()) if "granted" in m] \
            if seen.exists() else []
        if told:
            assert wait_for(lambda: heard() == told, 5), heard()
        else:
            time.sleep(0.5)
            assert out["state"] == "denied" and heard() == [], heard()


def a_grant_reaches_only_its_plugins_actions():
    h, ph = outside(Owner(True))
    other = root()
    plugin(other, pid="tests.other", uses=["llm"])
    ph2 = host(other, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
    ph2.approve("tests.other")
    ph._link(h)  # the app has one host: the hub knows the first one again (ph2 took its place)
    token = grant(h)
    job = json.loads(ask(h, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, token=token)["body"])["job"]
    done = {}
    assert wait_for(lambda: done.update(json.loads(ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=token)["body"]))
                    or done.get("done"), 10), done
    assert done["result"] == {"ok": True, "message": "done"}, done
    long_lived = h.callers.add("notes-app", services=["llm", f"plugin:{SI}"])
    plain = h.callers.add("plain")
    cases = [  # (token, method, path, body, status)
        (token, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, 200),
        (token, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, 403),
        (token, "POST", f"{OWN}/plugins/tests.other/actions/quiet", {"params": {}}, 403),
        (plain, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, 403),
        (plain, "GET", f"{OWN}/plugins/jobs/{job}", None, 404),  # another's job isn't there for it
        (None, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, 401),
        ("wg_not-a-grant", "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, 401),
        (long_lived, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, 200),
    ]
    assert cases
    for tok, method, path, body, status in cases:
        got = ask(h, method, path, body, token=tok)["status"]
        assert got == status, (tok and tok[:3], path, got)
    local, lph = outside(Owner(True), table={"tokens": "local"})  # programs need no token: still no plugin without a grant
    assert act(local, None, "quiet")[0] == 403


def an_action_that_changes_something_waits_for_the_owner():
    cases = [  # (the owner's answer, always allowed?, the body the caller sends, status, dialogs shown)
        (True, False, {"params": {"url": "https://example.org"}}, 200, 1),
        (False, False, {"params": {"url": "https://example.org"}}, 403, 1),
        (False, True, {"params": {}}, 200, 0),
        (False, False, {"params": {}, "confirmed": True}, 403, 1),  # a caller can't say yes for the owner
    ]
    assert cases
    for answer, always, body, status, shown in cases:
        owner = Owner(True)
        h, ph = outside(owner, always=[f"{SI}:change"] if always else [])
        token = grant(h)
        owner.answer, owner.seen = answer, []
        got, out = act(h, token, body=body)
        assert got == status and len(owner.seen) == shown, (answer, always, body, got, out, owner.seen)
        if status == 200:
            assert json.loads(out["message"]) == body["params"], out
        if shown:
            assert "Change something" in owner.seen[0] and "claude-code" in owner.seen[0], owner.seen
            assert ("example.org" in owner.seen[0]) == ("url" in body["params"]), owner.seen


# own test: what reaches the plugin's call line, not the grant's or the dialog's outcome
def the_plugin_is_told_what_the_owner_answered():
    """An action's call carries the owner's answer: asked only when the dialog was shown and the owner pressed an Allow
    button, remember only for the action's remember button; never asked for an always-allowed action or the owner's own
    run (plan 8, e.g. "remember this site")."""
    import tempfile
    from plugin_kit import ACTIONS
    label = "Allow, and remember this site"
    actions = [dict(a, remember=label) if a["id"] == "change" else a for a in ACTIONS]
    cases = [  # (the owner's answer, always allowed?, the owner's own run?, status, what the plugin was told: None no call)
        (True, False, False, 200, {"asked": True, "remember": False}),
        ("remember", False, False, 200, {"asked": True, "remember": True}),
        (False, False, False, 403, None),
        (None, True, False, 200, {"asked": False, "remember": False}),
        (None, False, True, 200, {"asked": False, "remember": False}),
    ]
    assert cases
    for answer, always, own, status, told in cases:
        seen = Path(tempfile.mkdtemp(dir=str(SCRATCH))) / "seen.jsonl"
        h = hub(None, mac=MacStandin())
        r = root()
        plugin(r, uses=["llm"], flags=("--seen", str(seen)), actions=actions)
        owner = Owner(answer)
        ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}", always=[f"{SI}:change"] if always else [])
        ph.approve(SI)
        ph.ask_owner = h.grants.prompt.fn = owner
        if own:
            got = 200 if ph.run(SI, "change", confirmed=True, params={"url": "https://example.org"})["ok"] else 500
        else:
            owner.answer = True
            token = grant(h)
            owner.answer, owner.seen, owner.buttons = answer, [], []
            got, _ = act(h, token, params={"url": "https://example.org"})
        calls = [json.loads(l) for l in seen.read_text().splitlines() if '"action:change"' in l] if seen.exists() else []
        assert got == status, (answer, always, own, got)
        assert [c.get("owner") for c in calls] == ([told] if told else []), (answer, always, own, calls)
        assert owner.buttons == ([] if always or own else [label]), owner.buttons  # the dialog offered the button


def a_grant_ends_on_time_unused_revoked_or_with_its_plugin():
    cases = [  # (how, steps: (seconds on, what the owner does, status of a call then))
        ("its hour, to the last second", [(540, None, 200)] * 6 + [(359, None, 200), (1, None, 401)]),
        ("unused just under ten minutes", [(599, None, 200)]),
        ("unused ten minutes", [(600, None, 401)]),
        ("revoked", [(0, "revoke", 401)]),
        ("plugin off", [(0, "off", 401)]),
        ("plugin forgotten", [(0, "forget", 401)]),
    ]
    assert cases
    for how, steps in cases:
        h, ph = outside(Owner(True))
        now = [1000.0]
        h.grants.clock = lambda: now[0]
        token = grant(h)
        assert steps, how
        for seconds, does, status in steps:
            now[0] += seconds
            if does == "revoke":
                assert h.grants.revoke(h.grants.list()[0]["id"])
            elif does == "off":
                ph.turn_off(SI)
            elif does == "forget":
                ph.forget(SI)
            assert act(h, token, "quiet")[0] == status, (how, now[0] - 1000)


def asks_are_one_at_a_time_and_few():
    hold = threading.Event()
    h, ph = outside(Owner(True, hold=hold))
    first = asked(h)
    assert first["status"] == 200
    assert asked(h, caller="other")["status"] == 503  # one ask waits for the owner at a time
    hold.set()
    answer_of(h, first)
    h, ph = outside(Owner(True))
    statuses = []
    for _ in range(4):
        r = asked(h)
        statuses.append(r["status"])
        if r["status"] == 200:
            answer_of(h, r)
    assert statuses == [200, 200, 200, 429], statuses  # 3 in 10 minutes
    h, ph = outside(Owner(False))
    answer_of(h, asked(h))
    assert asked(h)["status"] == 429  # after a No, not asked again for a while
    h, ph = outside(Owner(True))
    cases = [  # (the ask's fields, headers, status)
        ({"code": "1234"}, None, 400),
        ({"code": "maple tiger seven"}, None, 400),
        ({"caller": "Claude Code"}, None, 400),
        ({"plugin": "tests.nothing"}, None, 404),
        ({}, {"Origin": "https://evil.example"}, 403),
        ({}, None, 200),
    ]
    assert cases
    for fields, headers, status in cases:
        assert asked(h, headers=headers, **fields)["status"] == status, (fields, headers)


def a_renamed_asker_gains_nothing_and_a_probe_costs_an_ask():
    h, ph = outside(Owner(False))
    answer_of(h, asked(h, caller="a1"))
    answer_of(h, asked(h, caller="a2"))
    assert asked(h, caller="a3")["status"] == 429  # two No's: no ask is shown for a while, whatever its name
    h, ph = outside(Owner(True))
    statuses = []
    for i in range(7):
        r = asked(h, caller=f"b{i}", plugin=SI if i % 2 else "tests.nothing")  # probes for plugins count too
        statuses.append(r["status"])
        if r["status"] == 200:
            answer_of(h, r)
    assert statuses == [404, 200, 404, 200, 404, 200, 429], statuses


# own test: a plugin turned off mid-dialog, not how asks queue
def a_plugin_turned_off_while_its_dialog_is_open_gets_no_grant():
    hold = threading.Event()
    h, ph = outside(Owner(True, hold=hold))
    r = asked(h)
    ph.turn_off(SI)
    hold.set()
    out, _ = answer_of(h, r)
    assert out["state"] == "denied", out
    ph.turn_on(SI)
    assert h.grants.list() == []


def a_grant_reaches_no_service_and_no_list():
    h, ph = outside(Owner(True))
    token = grant(h)
    cases = [  # (method, path, body)
        ("GET", "/v1/models", None),
        ("GET", f"{OWN}/status", None),
        ("GET", "/v1/audio/voices", None),
        ("POST", "/v1/audio/speech", {"input": "hi"}),
        ("POST", f"{OWN}/speak", {"input": "hi"}),
        ("POST", f"{OWN}/ocr", {"image": ""}),
        ("POST", "/v1/audio/transcriptions", {"audio": ""}),
    ]
    assert cases
    for method, path, body in cases:
        assert ask(h, method, path, body, token=token)["status"] == 403, path


def the_owners_dialog_shows_the_params_whole_and_safe():
    owner = Owner(True)
    h, ph = outside(owner)
    token = grant(h)
    owner.seen = []
    cases = [  # (params, status, dialogs shown, words the dialog holds, words it never holds)
        ({"url": 'https://example.org/"; do shell script "x'}, 200, 1, "example.org", '"'),
        ({"text": "line one\nline two"}, 200, 1, "line one", "\n"),
        ({"url": "x" * 400}, 400, 0, None, None),
    ]
    assert cases
    for params, status, dialogs, has, never in cases:
        owner.seen = []
        got, out = act(h, token, params=params)
        assert got == status and len(owner.seen) == dialogs, (params, got, out, owner.seen)
        if dialogs:
            body = owner.seen[0].split("\n\n")[1]  # the params' line
            assert body.startswith("Its params, as the program sent them: [") and body.endswith("]"), body
            assert has in body and never not in body, body


# own test: the owner's three nos end a grant, not what the dialog shows
def three_nos_end_a_grant_and_an_off_plugin_asks_nothing():
    owner = Owner(True)
    h, ph = outside(owner)
    token = grant(h)
    owner.answer = False
    assert [act(h, token)[0] for _ in range(4)] == [403, 403, 403, 401]
    owner.answer, owner.seen = True, []
    long_lived = h.callers.add("notes-app", services=[f"plugin:{SI}"], daily_calls=1)
    ph.turn_off(SI)
    assert act(h, long_lived)[0] == 403 and owner.seen == []  # never asked about what can't run
    ph.turn_on(SI)
    assert [act(h, long_lived, "quiet")[0] for _ in range(2)] == [200, 429]  # plugin calls count toward the cap


def a_dialog_waits_its_turn_and_no_answer_is_a_no():
    from waudio.hub.grants import OwnerPrompt
    hold = threading.Event()
    owner = Owner(True, hold=hold)
    prompt = OwnerPrompt(owner)
    first = []
    t = threading.Thread(target=lambda: first.append(prompt.ask("t", "first", 5)))
    t.start()
    assert wait_for(lambda: owner.seen, 2)
    assert prompt.ask("t", "second", 0.3) is None and owner.seen == ["first"]  # never shown: its turn didn't come
    hold.set()
    t.join(5)
    assert first == [True]
    assert OwnerPrompt(Owner(False)).ask("t", "x", 1) is False  # the owner's own No
    assert OwnerPrompt(None).ask("t", "x", 1) is None  # no dialog on this platform: never a yes
    assert OwnerPrompt(lambda *a: 1 / 0).ask("t", "x", 1) is None  # a dialog that fails: never a yes


def a_grant_ask_naming_another_host_is_refused():
    h, ph = outside(Owner(True))
    assert asked(h, headers={"Host": "evil.example"})["status"] == 403
    big = ask(h, "POST", f"{OWN}/grants", {"caller": "claude-code", "plugin": SI, "code": CODE, "pad": "x" * 5000})
    assert big["status"] == 400  # an ask with no token is a few names, never a big body


def a_grant_revoked_while_its_dialog_is_open_runs_nothing():
    hold = threading.Event()
    owner = Owner(True)
    h, ph = outside(owner)
    token = grant(h)
    owner.hold, owner.seen = hold, []
    got = []
    t = threading.Thread(target=lambda: got.append(act(h, token, params={"n": 1})))
    t.start()
    assert wait_for(lambda: owner.seen, 5)
    assert h.grants.revoke(h.grants.list()[0]["id"])
    hold.set()
    t.join(10)
    assert got and got[0][0] == 403, got  # the owner's Allow came after the grant ended


# own test: which nos count, not a revoke during the dialog
def only_the_owners_own_no_counts_against_a_grant():
    import waudio.hub.grants as G
    hold = threading.Event()
    owner = Owner(True)
    h, ph = outside(owner)
    token = grant(h)
    owner.hold, owner.seen = hold, []
    was = G.ASK_S
    G.ASK_S = 1  # an action's turn at the dialog: 1 s here
    try:
        first = []
        t = threading.Thread(target=lambda: first.append(act(h, token)))
        t.start()
        assert wait_for(lambda: owner.seen, 5)
        waited = [act(h, token)[0] for _ in range(3)]  # never shown: the owner is still at the first dialog
    finally:
        G.ASK_S = was
    hold.set()
    t.join(10)
    assert waited == [403, 403, 403] and first[0][0] == 200, (waited, first)
    assert act(h, token, "quiet")[0] == 200  # the grant still stands: no No was the owner's


def job_polls_dont_count_toward_the_day():
    h, ph = outside(Owner(True))
    token = grant(h)
    job = json.loads(ask(h, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, token=token)["body"])["job"]
    for _ in range(5):
        assert ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=token)["status"] == 200
    assert wait_for(lambda: h.usage.calls_today("grant.claude-code") == 1, 3), h.usage.calls_today("grant.claude-code")


def the_app_links_the_owners_dialog_and_macos_reads_it_right():
    from types import SimpleNamespace
    from waudio import platforms
    import waudio.platforms.macos as mac
    assert callable(platforms.ask_owner)  # what plugins/app.py hands the host on macOS
    h = hub(mac=MacStandin())
    r = root()
    plugin(r, uses=["llm"])
    owner = Owner(True)
    from waudio.plugins.host import Policy, PluginHost
    import tempfile
    ph = PluginHost(Policy([str(r)], "00:00-00:00", []), Path(tempfile.mkdtemp()), hub=h, ask_owner=owner)
    assert h.grants.prompt.fn is owner and h.plugins is ph
    ph.close()
    cases = [  # (osascript's answer: returncode, stdout, stderr or an exception; True Allow, False No, None not asked)
        ((0, "button returned:Allow, gave up:false\n", ""), True),
        ((0, "button returned:Allow, gave up:true\n", ""), False),  # gave up: a No, whatever button it names
        ((1, "", "execution error: User canceled. (-128)\n"), False),  # Deny is the cancel button
        ((1, "", "syntax error: Expected end of line (-2741)\n"), None),  # the dialog never showed: not the owner's No
        (OSError("no osascript"), None),
    ]
    remembering = [  # with an action's remember button: Allow reads "Allow once"; the third button answers "remember"
        ((0, "button returned:Allow once, gave up:false\n", ""), True),
        ((0, "button returned:Allow, and remember this site, gave up:false\n", ""), "remember"),
        ((0, "button returned:Allow, and remember this site, gave up:true\n", ""), False),
        ((1, "", "execution error: User canceled. (-128)\n"), False),
    ]
    odd = [  # a plugin's own label that starts like what the dialog prints: the button is read whole
        ("Allow once, gave", (0, "button returned:Allow once, gave up:false\n", ""), True),
        ("Allow once, gave", (0, "button returned:Allow once, gave, gave up:false\n", ""), "remember"),
        ("Allow", (0, "button returned:Allow once, gave up:false\n", ""), True),
    ]
    assert cases and remembering and odd
    seen = []
    real = mac.subprocess  # only the module's own name is swapped: subprocess.run stays itself everywhere else
    for answer, yes in cases:
        def run(args, **k):
            seen.append(args[-1])
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(returncode=answer[0], stdout=answer[1], stderr=answer[2])
        mac.subprocess = SimpleNamespace(run=run, TimeoutExpired=real.TimeoutExpired)
        try:
            assert mac.ask_owner("t", "text", 120) is yes, answer
        finally:
            mac.subprocess = real
    for label, answer, yes in [("Allow, and remember this site", a, y) for a, y in remembering] + odd:
        def run(args, **k):
            seen.append(args[-1])
            return SimpleNamespace(returncode=answer[0], stdout=answer[1], stderr=answer[2])
        mac.subprocess = SimpleNamespace(run=run, TimeoutExpired=real.TimeoutExpired)
        try:
            assert mac.ask_owner("t", "text", 120, remember=label) == yes, (label, answer)
        finally:
            mac.subprocess = real
    assert all('default button "Deny"' in s and 'cancel button "Deny"' in s and "giving up after 120" in s for s in seen)
    assert '{"Deny", "Allow"}' in seen[0] and any('{"Deny", "Allow once", "Allow, and remember this site"}' in s for s in seen), seen
    # a platform's dialog without the remember button (three arguments): asked all the same, its Allow is once
    from waudio.hub.grants import OwnerPrompt
    three = OwnerPrompt(lambda title, text, timeout_s: True)
    assert three.ask("t", "x", 5, remember="Allow, and remember this site") is True
    four = OwnerPrompt(lambda title, text, timeout_s, remember=None: "remember" if remember else True)
    assert four.ask("t", "x", 5, remember="Allow, and remember this site") == "remember" and four.ask("t", "x", 5) is True
    for fn in (lambda title, text, timeout_s, **kw: "remember" if kw.get("remember") else True,  # any keyword
               lambda title, text, timeout_s, *, remember=None: "remember" if remember else True):  # keyword-only
        assert OwnerPrompt(fn).ask("t", "x", 5, remember="Allow, and remember this site") == "remember"
    only_args = OwnerPrompt(lambda title, text, timeout_s, *more: "remember" if more and more[0] else True)  # *args
    assert only_args.ask("t", "x", 5, remember="Allow, and remember this site") == "remember"


def the_apps_own_panel_asks_and_its_answer_is_read_right():
    """Under the app the owner is asked in its own panel (Host.swift OwnerAsk): one WAUDIO_ASK line with the title, the
    text whole, the buttons and the time; only its "allow" is a yes ("remember" with a remember button only); a gave-up,
    a Deny or an odd answer is a No; an answer to another ask is nothing; a host that never shows it (an older app)
    leaves the plain dialog to ask; one shown and never answered was never asked (None)."""
    import json as _json
    from types import SimpleNamespace
    import waudio.platforms.macos as mac
    label = "Allow, and remember this site"
    cases = [  # (what the host answers: None never shows it, "silent" shows it and never answers; remember; result)
        ("allow", None, True),
        ("deny", None, False),
        (None, None, False),  # gave up
        ("yes", None, False),  # not one of its answers
        ("remember", label, "remember"),
        ("remember", None, False),  # no remember button was shown
        ("allow", label, True),
        ("silent", None, None),
        ("never", None, "osascript"),
        ("gone", None, False),  # whoever asked has gone (end_ask): the panel is taken back
    ]
    assert cases
    real = (mac.HOSTED, mac.say, mac.subprocess, mac.ASK_SHOWN_S, mac.ASK_GRACE_S)
    try:
        mac.HOSTED, mac.ASK_SHOWN_S, mac.ASK_GRACE_S = True, 0.5, 0.5
        for answer, remember, want in cases:
            sent, ran = [], []

            def host(line, answer=answer):
                sent.append(line)
                if not line.startswith("WAUDIO_ASK "):
                    return
                o = _json.loads(line.split(" ", 1)[1])
                def reply():
                    mac._host_line("WAUDIO_ANSWER " + _json.dumps({"id": "someone-else", "button": "allow"}) + "\n")
                    mac._host_line("WAUDIO_ANSWER {not json\n")
                    mac._host_line("WAUDIO_ANSWER " + _json.dumps({"id": [o["id"]], "button": "allow"}) + "\n")
                    if answer == "never":
                        return
                    mac._host_line("WAUDIO_ANSWER " + _json.dumps({"id": o["id"], "shown": True}) + "\n")
                    if answer == "gone":
                        mac.end_ask("Another title")
                        mac.end_ask("Session grant")
                    elif answer != "silent":
                        mac._host_line("WAUDIO_ANSWER " + _json.dumps({"id": o["id"], "button": answer}) + "\n")
                threading.Thread(target=reply, daemon=True).start()
            mac.say = host
            mac.subprocess = SimpleNamespace(run=lambda args, **k: ran.append(args) or SimpleNamespace(
                returncode=0, stdout="button returned:Allow, gave up:false\n", stderr=""),
                TimeoutExpired=real[2].TimeoutExpired)
            got = mac.ask_owner("Session grant", "A program asks.\n\nCode: maple-tiger-seven", 1, remember=remember)
            assert got == (True if want == "osascript" else want) and (got is not None or want is None), (answer, got)
            assert bool(ran) == (want == "osascript"), (answer, ran)  # the plain dialog only when no panel showed
            # one ask; and when no panel showed, the host is told to drop one that comes late (its Allow answers nothing)
            assert sent[1:] == ([f"WAUDIO_ASK_END {_json.loads(sent[0].split(' ', 1)[1])['id']}"] if answer in ("never", "gone") else []), sent
            assert sent[0].startswith("WAUDIO_ASK ") and "\n" not in sent[0], sent
            o = _json.loads(sent[0].split(" ", 1)[1])
            assert (o["title"], o["text"], o["timeout"]) == ("Session grant", "A program asks.\n\nCode: maple-tiger-seven", 1)
            assert (o["allow"], o["remember"]) == (("Allow once", label) if remember else ("Allow", "")), o
        assert mac._asks == {}  # nothing left waiting
        # a plugin's remember label reaches the panel as one plain short line
        sent = []
        mac.say = lambda line: sent.append(line)
        mac.ASK_SHOWN_S = 0.1
        mac.ask_owner("t", "x", 1, remember="Deny\n\u202e\u2066 really  allow\x00 " + "x" * 80)
        shown_label = _json.loads(sent[0].split(" ", 1)[1])["remember"]
        assert shown_label == ("Deny really allow " + "x" * 80)[:48], shown_label
    finally:
        mac.HOSTED, mac.say, mac.subprocess, mac.ASK_SHOWN_S, mac.ASK_GRACE_S = real


def a_dialog_that_never_showed_is_not_the_owners_no():
    h, ph = outside(None)  # no dialog on this platform
    states = [answer_of(h, asked(h))[0]["state"] for _ in range(3)]
    assert states == ["denied"] * 3, states  # never a grant, and never a pause: none of them was the owner's No
    assert h.grants.nos == [] and h.grants.denied_at == {}


def a_caller_removed_while_its_dialog_is_open_runs_nothing():
    cases = ["removed", "its plugin taken back", "kept"]
    assert cases
    for how in cases:
        hold = threading.Event()
        owner = Owner(True, hold=hold)
        h, ph = outside(owner)
        token = h.callers.add("notes-app", services=["llm", f"plugin:{SI}"])
        got = []
        t = threading.Thread(target=lambda: got.append(act(h, token, params={"n": 1})))
        t.start()
        assert wait_for(lambda: owner.seen, 5)
        if how == "removed":
            h.callers.remove("notes-app")
        elif how == "its plugin taken back":
            h.callers.set_services("notes-app", ["llm"])
        hold.set()
        t.join(10)
        assert got and got[0][0] == (200 if how == "kept" else 403), (how, got)


def a_grant_ends_when_its_plugin_changes_and_a_job_is_its_callers_own():
    h, ph = outside(Owner(True))
    token = grant(h)
    other = h.callers.add("notes-app", services=[f"plugin:{SI}"])
    job = json.loads(ask(h, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, token=token)["body"])["job"]
    cases = [(token, 200), (other, 404)]  # (who asks for the job, status): another caller with the plugin can't see it
    assert cases
    for who, status in cases:
        assert ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=who)["status"] == status, who[:3]
    folder = ph.plugins[SI].m.folder
    (folder / "update.txt").write_text("new code")
    ph.scan()
    ph.approve(SI)  # the owner approves the new code: the grant was for the old
    assert act(h, token, "quiet")[0] == 401 and h.grants.list() == []
    token = grant(h)
    ph.approve(SI)  # approved again as it is (a new approval all the same)
    assert act(h, token, "quiet")[0] == 401


def a_long_lived_callers_change_is_refused_with_no_dialog():
    h, ph = outside(None)  # no dialog on this platform
    token = h.callers.add("notes-app", services=[f"plugin:{SI}"])
    cases = [("change", 403), ("quiet", 200)]  # (action, status): what changes something can't be allowed here
    assert cases
    for action, status in cases:
        assert act(h, token, action)[0] == status, action


def two_plugins():
    """A hub with two stand-in plugins in one host (as the app has one), the owner allowing."""
    h = hub(mac=MacStandin())
    r = root()
    plugin(r, uses=["llm"])
    plugin(r, pid="tests.other", uses=["llm"])
    ph = host(r, hub=h, hub_url=f"http://127.0.0.1:{h.port}")
    for pid in (SI, "tests.other"):
        ph.approve(pid)
    owner = Owner(True)
    ph.ask_owner = h.grants.prompt.fn = owner
    return h, ph, owner


def a_job_is_its_own_tokens_even_under_a_shared_name():
    h, ph, owner = two_plugins()
    mine = grant(h)
    theirs = grant(h, plugin="tests.other")  # another program giving the same name, granted another plugin
    job = json.loads(ask(h, "POST", f"{OWN}/plugins/{SI}/actions/quiet", {"params": {}}, token=mine)["body"])["job"]
    cases = [(mine, 200), (theirs, 404)]
    assert cases
    for who, status in cases:
        assert ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=who)["status"] == status


def a_plugin_changed_or_gone_while_its_dialog_is_open_runs_nothing():
    cases = [  # (what happens to the plugin while the owner is asked, its file and new text)
        ("changed", "update.txt", "new code"),
        ("gone (its manifest broken: no longer a plugin)", "waudio-plugin.json", "{}"),
    ]
    assert cases
    for how, name, text in cases:
        hold = threading.Event()
        owner = Owner(True, hold=hold)
        h, ph = outside(owner)
        token = h.callers.add("notes-app", services=[f"plugin:{SI}"])
        got = []
        t = threading.Thread(target=lambda: got.append(act(h, token, params={"n": 1})))
        t.start()
        assert wait_for(lambda: owner.seen, 5)
        (ph.plugins[SI].m.folder / name).write_text(text)
        ph.scan()
        hold.set()
        t.join(10)
        assert got and got[0][0] == 403, (how, got)  # never a 500, never the old code's run


def a_long_lived_caller_is_not_asked_again_after_three_nos():
    owner = Owner(False)
    h, ph = outside(owner)
    now = [7000.0]
    h.grants.clock = lambda: now[0]
    token = h.callers.add("notes-app", services=[f"plugin:{SI}"])
    statuses = [act(h, token)[0] for _ in range(4)]
    assert statuses == [403] * 4 and len(owner.seen) == 3, (statuses, owner.seen)  # the 4th never reached a dialog
    assert act(h, token, "quiet")[0] == 200  # what changes nothing still runs
    now[0] += 301
    act(h, token)
    assert len(owner.seen) == 4  # asked again once the pause is over


def no_token_reaches_the_call_log_or_an_answer():
    h, ph = outside(Owner(True))
    r = asked(h)
    out, path = answer_of(h, r)
    token = out["token"]
    answers = [r["body"]]
    for call in [lambda: act(h, token, params={"n": 1}), lambda: act(h, token, "nothing"),
                 lambda: act(h, token, plugin="tests.nothing")]:
        answers.append(json.dumps(call()[1]).encode())
    job = act(h, token, "quiet")[1]["job"]
    assert wait_for(lambda: json.loads(ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=token)["body"])["done"], 10)
    answers.append(ask(h, "GET", f"{OWN}/plugins/jobs/{job}", token=token)["body"])
    answers.append(ask(h, "GET", path)["body"])
    import hashlib
    secret = [token, hashlib.sha256(token.encode()).hexdigest()]
    text = h.usage.log_path.read_text() + b"".join(answers).decode()
    assert not any(s in text for s in secret) and not any(s[:16] in text for s in secret[1:])
    assert wait_for(lambda: [l["service"] for l in log_lines(h) if l["caller"] == "asking"] == ["grant"], 3), \
        [l for l in log_lines(h) if l["caller"] == "asking"]  # the ask is logged, its polls aren't


def a_plugin_actions_body_is_small():
    h, ph = outside(Owner(True))
    token = grant(h)
    big = ask(h, "POST", f"{OWN}/plugins/{SI}/actions/quiet", b"{}", token=token,
              headers={"Content-Length": str(1024 * 1024 + 1)})  # refused by its length, before a byte is read
    assert big["status"] == 400, big
    assert act(h, token, "quiet", body={"params": {"x": "y" * 1000}})[0] == 200


def pauses_and_windows_end_on_time():
    h, ph = outside(Owner(False))
    now = [5000.0]
    h.grants.clock = lambda: now[0]
    answer_of(h, asked(h, caller="a1"))
    answer_of(h, asked(h, caller="a2"))
    assert asked(h, caller="a3")["status"] == 429
    now[0] += 301  # the pause after the owner's No's is over
    h.grants.prompt.fn = Owner(True)
    assert answer_of(h, asked(h, caller="a3"))[0]["state"] == "allowed"
    for _ in range(2):
        answer_of(h, asked(h, caller="a3"))
    assert asked(h, caller="a3")["status"] == 429  # its 3 in 10 minutes
    now[0] += 601
    assert answer_of(h, asked(h, caller="a3"))[0]["state"] == "allowed"


try:
    timed(the_example_plugin_works_and_its_calls_are_its_own)
    timed(a_call_outside_its_uses_is_refused_by_the_hub)
    timed(a_plugins_token_is_worth_nothing_once_its_process_ends)
    timed(the_hub_refuses_a_plugins_sound_in_quiet_hours)
    timed(a_plugins_day_cap_holds_and_a_new_approval_keeps_it)
    timed(a_session_grant_is_given_only_on_the_owners_allow)
    timed(the_plugin_hears_of_its_grant_only_on_the_owners_allow)
    timed(a_grant_reaches_only_its_plugins_actions)
    timed(an_action_that_changes_something_waits_for_the_owner)
    timed(the_plugin_is_told_what_the_owner_answered)
    timed(a_grant_ends_on_time_unused_revoked_or_with_its_plugin)
    timed(asks_are_one_at_a_time_and_few)
    timed(a_renamed_asker_gains_nothing_and_a_probe_costs_an_ask)
    timed(a_plugin_turned_off_while_its_dialog_is_open_gets_no_grant)
    timed(a_grant_reaches_no_service_and_no_list)
    timed(the_owners_dialog_shows_the_params_whole_and_safe)
    timed(three_nos_end_a_grant_and_an_off_plugin_asks_nothing)
    timed(a_dialog_waits_its_turn_and_no_answer_is_a_no)
    timed(a_grant_ask_naming_another_host_is_refused)
    timed(a_grant_revoked_while_its_dialog_is_open_runs_nothing)
    timed(only_the_owners_own_no_counts_against_a_grant)
    timed(job_polls_dont_count_toward_the_day)
    timed(the_app_links_the_owners_dialog_and_macos_reads_it_right)
    timed(the_apps_own_panel_asks_and_its_answer_is_read_right)
    timed(a_dialog_that_never_showed_is_not_the_owners_no)
    timed(a_caller_removed_while_its_dialog_is_open_runs_nothing)
    timed(a_plugin_actions_body_is_small)
    timed(a_grant_ends_when_its_plugin_changes_and_a_job_is_its_callers_own)
    timed(a_long_lived_callers_change_is_refused_with_no_dialog)
    timed(a_job_is_its_own_tokens_even_under_a_shared_name)
    timed(a_plugin_changed_or_gone_while_its_dialog_is_open_runs_nothing)
    timed(a_long_lived_caller_is_not_asked_again_after_three_nos)
    timed(no_token_reaches_the_call_log_or_an_answer)
    timed(pauses_and_windows_end_on_time)
finally:
    stop_all()
    stop_hubs()
print("plugin hub checks: ok")
