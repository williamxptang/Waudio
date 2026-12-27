#!/usr/bin/env python3
"""The hub's routing (backend/waudio/hub/router.py) of dictation, read-aloud and page reading between "mac" and "server" (the LLM is
Wbridge's alone and is not routed), with pretend backends and a clock the checks move: a backend that
fails before its answer's first byte hands the call to the next one, a failure after the first byte ends the answer
(never spliced); a request error never moves on nor cools a backend down; a failed backend is skipped for its
Retry-After or the cool-down, then tried again; at most max_hops more backends are tried; with fallback off a failure
is the caller's; every backend cooling down is told with when to come back; a refused key or login goes on the
owner's list and comes off once the backend works; a backend down for two minutes goes on the list until it answers.

  python3 backend/tests/test_hub_routing.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.budget import NoRoom, refusal
from waudio.hub import router as router_module
from waudio.hub.backends import Backend, Mac
from waudio.hub.errors import HubError
from waudio.hub.router import Router
from waudio.hub.settings import parse


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Sink:
    def __init__(self):
        self.started, self.data = False, b""

    def start(self, status, ctype):
        self.started = True

    def write(self, data):
        self.data += data


class Pretend(Backend):
    """Answers any of the three services per its script: a list of what each call does ("ok", "ok-then-fail", a HubError
    kind, a HubError or another exception to raise, or a function run once its answer has begun, then "ok")."""

    def __init__(self, name, script=None, probe=(True, True, "")):
        self.name, self.services, self.script, self.calls, self._probe = name, {"asr", "tts", "ocr"}, list(script or []), 0, probe

    def work(self, sink):
        self.calls += 1
        what = self.script.pop(0) if self.script else "ok"
        if isinstance(what, BaseException):
            raise what
        if callable(what):
            sink.start(200, "text/plain")
            what()
            what = "ok"
        if what == "ok":
            sink.start(200, "text/plain")
            sink.write(self.name.encode())
            return {"seconds": 1}
        if what == "ok-then-fail":
            sink.start(200, "text/plain")
            sink.write(b"half ")
            raise HubError("down", f"{self.name} broke off")
        raise HubError(what, f"{self.name} says {what}", 4 if what == "busy" else None)

    def probe(self):
        return self._probe


SERVICE = ["asr"]  # the service the checks route (the first ones run again over each of the three)


def router(names, scripts=None, **settings):
    s = parse({SERVICE[0]: list(names), "server_url": "https://x:1", "cooldown_s": 30.0, **settings})
    backends = {n: Pretend(n, (scripts or {}).get(n)) for n in names}
    clock = Clock()
    return Router(s, backends, clock=clock), backends, clock


def run(r, sink=None):
    sink = sink or Sink()
    trip = {}
    try:
        r.call(SERVICE[0], lambda b, m: b.work(sink), sink, trip)
        return "answered by " + trip["backend"], trip["tried"], sink
    except HubError as e:
        return e.kind, trip.get("tried"), sink


def a_failure_before_the_first_byte_moves_on():
    cases = [  # (what server does, who answers)
        ("busy", "mac"),
        ("down", "mac"),
        ("refused", "mac"),
        ("fatal", "mac"),
    ]
    assert cases
    for what, who in cases:
        r, b, _ = router(["server", "mac"], {"server": [what]})
        out, tried, _ = run(r)
        assert out == f"answered by {who}" and tried == ["server", "mac"], (what, out, tried)


def a_failure_after_the_first_byte_ends_the_answer():
    r, b, _ = router(["server", "mac"], {"server": ["ok-then-fail"]})
    out, tried, sink = run(r)
    assert out == "broken" and tried == ["server"] and sink.data == b"half ", (out, tried, sink.data)
    assert b["mac"].calls == 0, "never spliced with another backend's answer"


def a_request_error_never_moves_on_nor_cools_down():
    cases = ["user", "missing", "denied"]
    assert cases
    for what in cases:
        r, b, _ = router(["server", "mac"], {"server": [what]})
        out, tried, _ = run(r)
        assert out == what and tried == ["server"] and b["mac"].calls == 0, (what, out, tried)
        assert run(r)[0] == "answered by server", "not cooled down"


def a_failed_backend_cools_down_then_is_tried_again():
    cases = [  # (what server does, how long it is skipped)
        ("busy", 4),  # its Retry-After
        ("down", 30),  # the cool-down
    ]
    assert cases
    for what, skipped in cases:
        r, b, clock = router(["server", "mac"], {"server": [what]})
        run(r)
        clock.t += skipped - 0.5
        assert run(r)[0] == "answered by mac" and b["server"].calls == 1, what
        clock.t += 1
        assert run(r)[0] == "answered by server", what


def at_most_max_hops_more_backends_are_tried():
    r, b, _ = router(["server", "mac"], {"server": ["down"]}, max_hops=0)
    out, tried, _ = run(r)
    assert out == "down" and tried == ["server"] and b["mac"].calls == 0, (out, tried)
    r, b, _ = router(["server", "mac"], {"server": ["down"]}, max_hops=1)  # one more is allowed: this Mac answers
    assert run(r)[0] == "answered by mac"


def with_fallback_off_a_failure_is_the_callers():
    r, b, _ = router(["server", "mac"], {"server": ["busy"]}, fallback=False)
    out, tried, _ = run(r)
    assert out == "busy" and tried == ["server"] and b["mac"].calls == 0


def every_backend_cooling_is_told_when_to_come_back():
    r, b, clock = router(["server", "mac"], {"server": ["down"], "mac": ["busy"]})
    assert run(r)[0] == "busy"
    clock.t += 1
    try:
        r.call(SERVICE[0], lambda be, m: be.work(Sink()), Sink(), {})
        raise AssertionError("answered while every backend cools down")
    except HubError as e:
        assert e.kind == "busy" and e.retry_after == 3, (e.kind, e.retry_after)  # mac's Retry-After 4, 1 s gone


def a_refused_key_goes_on_the_owners_list_until_it_works():
    r, b, clock = router(["server", "mac"], {"server": ["refused"]})
    run(r)
    assert [i["key"] for i in r.attention.list()] == ["server-refused"] and r.attention.list()[0]["fix"]
    clock.t += 60
    assert run(r)[0] == "answered by server"
    assert r.attention.list() == []


def a_backend_down_for_two_minutes_is_listed_until_it_answers():
    r, b, clock = router(["server"])
    b["server"]._probe = (False, False, "no answer")
    r.check("server")
    assert r.attention.list() == [], "not after one failed probe"
    clock.t += router_module.DOWN_FOR_ATTENTION_S
    r.check("server")
    assert [i["key"] for i in r.attention.list()] == ["server-down"]
    b["server"]._probe = (True, True, "")
    r.check("server")
    assert r.attention.list() == []


def a_backend_failing_again_cools_down_longer():
    r, b, clock = router(["server", "mac"], {"server": ["down", "down"]})
    run(r)
    first = r.status()["server"]["cooling_s"]
    clock.t += first + 1
    run(r)
    assert r.status()["server"]["cooling_s"] == 2 * first, (first, r.status()["server"]["cooling_s"])


def server_failed(r):
    r.backends["server"].script.append("down")
    run(r)


def the_preview_names_the_backend_a_call_reaches_and_why_the_others_are_passed_over():
    cases = [  # (settings, the state before, first attempt, skipped as (backend, reason))
        ({}, None, "server", []),
        ({}, server_failed, "mac", [("server", "cooling")]),
        ({"max_hops": 0}, None, "server", [("mac", "max_hops")]),
        ({"fallback": False}, None, "server", [("mac", "fallback_off")]),
    ]
    assert cases
    for settings, before, first, skipped in cases:
        r, b, clock = router(["server", "mac"], **settings)
        if before:
            before(r)
        way = r.route(SERVICE[0])
        assert way["attempts"][0][0] == first and [(x["backend"], x["reason"]) for x in way["skipped"]] == skipped, \
            (settings, way)
        assert r.route(SERVICE[0]) == way, "the preview changed what it previewed"
        assert run(r)[1][0] == first, (settings, "the call went elsewhere than the preview said")


def after_its_rest_a_backend_is_tried_again_by_one_call_while_the_others_go_on():
    r, b, clock = router(["server", "mac"])
    b["server"].script = ["down"]
    run(r)
    clock.t += 31
    seen = {}
    held = r._claim("server")  # a call trying it again, its answer not begun yet
    assert held and run(r)[:2] == ("answered by mac", ["mac"]), "a second call waits for the first's answer"
    r._let_go("server")
    b["server"].script = [lambda: seen.update(meanwhile=run(r)[:2])]  # a second call once the first's answer began
    assert run(r)[0] == "answered by server"
    assert seen["meanwhile"] == ("answered by server", ["server"]), ("held back for a whole long answer", seen)
    assert run(r)[0] == "answered by server", "once it answered, every call goes to it again"


def a_surprise_from_a_backend_tried_again_doesnt_hold_it():
    r, b, clock = router(["server", "mac"])
    b["server"].script = ["down", RuntimeError("a surprise")]
    run(r)
    clock.t += 31
    try:
        run(r)
        raise AssertionError("a surprise vanished")
    except RuntimeError:
        pass
    assert r.route(SERVICE[0])["attempts"][0][0] == "server", "it is held for a call that is over"


def a_route_with_nothing_for_the_service_says_so():
    r = Router(parse({"asr": ["server"], "server_url": "https://x:1"}), {}, clock=Clock())  # no backend built for it
    try:
        r.plan("asr")
        raise AssertionError("a route with no backend was planned")
    except HubError as e:
        assert e.kind == "missing" and "asr" in str(e), e


CHECKS = (a_failure_before_the_first_byte_moves_on, a_failure_after_the_first_byte_ends_the_answer,
          a_request_error_never_moves_on_nor_cools_down, a_failed_backend_cools_down_then_is_tried_again,
          at_most_max_hops_more_backends_are_tried, with_fallback_off_a_failure_is_the_callers,
          every_backend_cooling_is_told_when_to_come_back, a_refused_key_goes_on_the_owners_list_until_it_works,
          a_backend_down_for_two_minutes_is_listed_until_it_answers, a_backend_failing_again_cools_down_longer,
          the_preview_names_the_backend_a_call_reaches_and_why_the_others_are_passed_over,
          after_its_rest_a_backend_is_tried_again_by_one_call_while_the_others_go_on,
          a_surprise_from_a_backend_tried_again_doesnt_hold_it)
def no_room_on_this_mac_is_no_failure_of_it():
    """The memory budget refusing a load rests nothing; the next backend may answer, and if none does the owner hears why."""
    FULL = NoRoom("the voice", "it needs about 6 GB", "Quit other apps.", "free")

    def refused():
        try:
            Mac(None)._typed(lambda: (_ for _ in ()).throw(FULL), "dictation")
        except HubError as e:
            return e

    def why(r):
        try:
            r.call(SERVICE[0], lambda b, m: b.work(Sink()), Sink(), {})
        except HubError as e:
            return refusal(e)

    r, b, clock = router(["mac", "server"], {"mac": [refused()]})
    assert run(r)[0] == "answered by server" and run(r)[0] == "answered by mac", (b["mac"].calls, r.cool)
    assert not r.cool and not r.fails
    for names, scripts, more in ((["mac"], {"mac": [refused()]}, {}), (["mac", "server"], {"mac": [refused()], "server": ["down"]}, {}),
                                 (["server", "mac"], {"mac": [refused()], "server": ["down"]}, {}),
                                 (["mac", "server"], {"mac": [refused()]}, {"fallback": False})):
        r, b, clock = router(names, scripts, **more)
        assert why(r) == str(FULL), (names, more)
        assert "mac" not in r.cool and "mac" not in r.fails, (names, more, r.cool)


CHECKS += (no_room_on_this_mac_is_no_failure_of_it,)
for service in ("asr", "tts", "ocr"):  # every service is routed the same way
    SERVICE[0] = service
    for check in CHECKS:
        check()
SERVICE[0] = "asr"
a_route_with_nothing_for_the_service_says_so()
print("hub routing checks: ok")
