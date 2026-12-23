#!/usr/bin/env python3
"""The GPU queue's other side (backend/waudio/modelserver/gpuqueue.py; stand-ins from gpuqueue_kit.py): the owner's pin
keeps an engine on the card and a call that needs it gone is refused; the controls answer only their addresses and
a call to this machine's address or name, in JSON (never what a web page can send), a pin only an engine on the card,
and "free now" never cuts a call; a pin set while a switch saves the LLM's slots still keeps it; free now and pin
refuse plainly (being freed, switching, nothing to free, pinned); a call during free now counts what is left of it. (Slots and sleep: test_modelserver_gpuqueue_memory.py;
going home: _home.py; the status: _status.py.)

  python3 backend/tests/test_modelserver_gpuqueue_controls.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from waits import SLOW, in_time
import json, threading, time
from modelserver_kit import timed, wait_for
from waudio.modelserver.front import control_allowed, own_host
from gpuqueue_kit import ASLEEP_MIB, CARD_MIB, call, calls, chat, read, server, stop_all


def a_pin_keeps_its_engine_and_a_call_that_needs_it_gone_is_told_at_once():
    d = server(held=True)
    p, q = d["port"], d["sup"].queue
    assert call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200
    running = threading.Thread(target=lambda: chat(p, "a pinned LLM's call"), daemon=True)
    running.start()
    assert wait_for(lambda: q.snapshot()["0"]["running"].get("llm"), within=5)
    refused = read(p, "Pinned away.")  # told at once, not after the LLM's call
    assert refused["status"] == 503 and "pinned" in json.loads(refused["body"])["error"]["message"], refused["body"]
    assert running.is_alive(), "told while the LLM's call still ran"
    in_time(refused["s"], 0.5, "a call a pin keeps out is told at once")
    d["let_go"]()
    running.join(10)
    assert d["sup"].engines["llm"].state == "ready"
    assert call(p, "POST", "/gpu", {"pin": None})["status"] == 200
    assert read(p, "Unpinned.")["status"] == 200


# own test: the owner's "free now" refused while a call runs, not a call refused by a pin
def free_now_never_cuts_a_call():
    d = server(held=True)
    p, q = d["port"], d["sup"].queue
    running = threading.Thread(target=lambda: chat(p, "running"), daemon=True)
    running.start()
    assert wait_for(lambda: q.snapshot()["0"]["running"].get("llm"), within=5)
    busy = call(p, "POST", "/gpu", {"free": "llm"})
    assert busy["status"] == 409 and "never cut" in json.loads(busy["body"])["error"]["message"], busy["body"]
    d["let_go"]()
    running.join(10)
    assert call(p, "POST", "/gpu", {"free": "llm"})["status"] == 200
    assert d["sup"].engines["llm"].state == "stopped"


def a_wrong_control_is_refused_plainly():
    d = server()
    p = d["port"]
    bad = [{"pin": "dictation"}, {"free": "nope"}, {"pin": "llm", "free": "llm"}, {}, [], {"pin": ["llm"]},
           {"free": {"x": 1}}, {"pin": 5}]
    assert bad
    for body in bad:
        assert call(p, "POST", "/gpu", body)["status"] == 400, body
    off_card = call(p, "POST", "/gpu", {"pin": "read-aloud"})  # a pin keeps an engine on the card, never loads one
    assert off_card["status"] == 409 and "isn't on the card" in json.loads(off_card["body"])["error"]["message"]


def the_controls_refuse_what_a_web_page_can_send():
    d = server()
    p = d["port"]
    cases = [  # (headers, status): what a page in the Mac's browser could send to the controls
        ({"Content-Type": "text/plain"}, 415),  # a plain-text POST needs no preflight
        ({"Host": "evil.example"}, 403),  # a page rebound to this address (DNS rebinding) names its own host
    ]
    assert cases
    for headers, status in cases:
        got = call(p, "POST", "/gpu", json.dumps({"pin": "llm"}).encode(), headers)
        assert got["status"] == status, (headers, got["status"], got["body"][:200])
    assert d["sup"].queue.snapshot()["0"]["pinned"] is None


def the_controls_answer_only_their_addresses():
    d = server(control_from=["10.9.8.7"])
    got = call(d["port"], "POST", "/gpu", {"pin": "llm"})
    assert got["status"] == 403 and "10.9.8.7" in json.loads(got["body"])["error"]["message"], got["body"]
    assert d["sup"].queue.snapshot()["0"]["pinned"] is None
    assert call(d["port"], "GET", "/gpu")["status"] == 200  # the queue itself may be seen


def the_controls_host_rule():
    import socket
    me = socket.gethostname().lower()
    cases = [  # (the request's Host, a call to this machine?)
        ("10.0.0.5:8080", True),
        ("127.0.0.1", True),
        ("[::1]:8080", True),
        ("[fe80::1%en0]:8080", True),
        (f"{me}:8080", True),
        (f"{me.split('.')[0]}.local:8080", True),
        ("localhost:8080", True),
        ("localhost.:8080", True),  # the same name, fully spelled with its dot
        ("localhost:abc", False),  # not a port
        ("localhost:", False),
        ("evil.example:8080", False),  # a page rebound to this address names its own host
        (f"{me}.evil.example", False),
        ("", False),
    ]
    assert cases
    for host, own in cases:
        assert own_host(host) == own, (host, own)


def the_control_address_rule():
    cases = [  # (the caller's address as the socket gives it, control_from, allowed)
        ("127.0.0.1", ["127.0.0.1"], True),
        ("::ffff:10.0.0.1", ["10.0.0.0/24"], True),  # an IPv4 caller on an IPv6 socket
        ("10.0.0.1", ["::ffff:10.0.0.1"], True),  # written the IPv6 way in the settings
        ("fe80::1%en0", ["fe80::/64"], True),  # a link-local address with its scope
        ("fe80::1%en1", ["fe80::1%en0"], False),  # the same address on another interface
        ("10.0.0.9", ["10.0.0.1"], False),
        ("10.0.0.1", ["127.0.0.1", "::1"], False),
        ("not an address", ["127.0.0.1"], False),
    ]
    assert cases
    for address, allowed, want in cases:
        assert control_allowed(address, allowed) == want, (address, allowed)


def a_pin_set_while_slots_are_saved_stops_the_switch():
    """A switch away from the LLM saves its prompt slots first (a moment on the model server); the owner's pin landing then still
    keeps it: the switch is refused, the LLM stays."""
    d = server(("--slot-files",), llm={"keep_slots": True})
    p, q = d["port"], d["sup"].queue
    assert chat(p, "a prompt to keep")["status"] == 200
    real, saving, saved = q._save_slots, threading.Event(), threading.Event()

    def slow_save(name):
        saving.set()
        saved.wait(20)
        return real(name)
    q._save_slots = slow_save
    got = {}
    t = threading.Thread(target=lambda: got.update(r=read(p, "A switch.")))
    t.start()
    assert saving.wait(5 * SLOW)
    assert call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200  # lands while the slots are saved
    saved.set()
    t.join(10)
    assert got["r"]["status"] == 503 and "pinned" in json.loads(got["r"]["body"])["error"]["message"], got["r"]["body"]
    assert d["sup"].engines["llm"].state == "ready"


def a_call_during_free_now_counts_what_is_left_of_it():
    """While the owner's "free now" runs (its slots saved slowly here), a call for read-aloud with a 1 s limit is told
    at once that it would wait longer: the freeing still to come counts in its wait, beside read-aloud's start."""
    from waudio.modelserver.gpuqueue import Busy
    d = server()
    p, q = d["port"], d["sup"].queue
    real, saving, saved = q._save_slots, threading.Event(), threading.Event()

    def slow_save(name):
        saving.set()
        saved.wait(20)
        return real(name)
    q._save_slots = slow_save
    q.free_s["llm"] = 15.0  # as learned on the model server: freeing it takes this long
    freeing = threading.Thread(target=lambda: call(p, "POST", "/gpu", {"free": "llm"}))
    freeing.start()
    assert saving.wait(5 * SLOW)
    t0 = time.monotonic()
    try:
        q.leave(q.enter("read-aloud", 1.0), learn=False)
        told = None
    except Busy as e:
        told = str(e)
    took = time.monotonic() - t0
    saved.set()
    freeing.join(10)
    assert told and "would wait about" in told, told  # not "still queued": told before its limit
    in_time(took, 0.5, "a call during free now is told at once")


def a_pin_is_refused_while_a_switch_stops_the_engine():
    """A switch away from the LLM is stopping it (a child that ignores SIGTERM keeps it stopping for 2 s): a pin then is
    refused as "being freed now", never accepted on an engine about to be gone."""
    d = server(("--child",))
    p = d["port"]
    t = threading.Thread(target=lambda: read(p, "A switch."))
    t.start()
    assert wait_for(lambda: d["sup"].engines["llm"].state == "stopping", within=5), d["sup"].engines["llm"].state
    got = call(p, "POST", "/gpu", {"pin": "llm"})
    t.join(15)
    assert got["status"] == 409 and "being freed now" in json.loads(got["body"])["error"]["message"], got["body"]


# own test: the owner's controls refused during a freeing, not a call's expected wait
def free_now_and_pin_refuse_plainly():
    d = server()
    p, q = d["port"], d["sup"].queue
    real, saving, saved = q._save_slots, threading.Event(), threading.Event()

    def slow_save(name):
        saving.set()
        saved.wait(20)
        return real(name)
    q._save_slots = slow_save
    t = threading.Thread(target=lambda: call(p, "POST", "/gpu", {"free": "llm"}))
    t.start()
    assert saving.wait(5 * SLOW)
    cases = [  # (control, words of its refusal): while the LLM is being freed
        ({"pin": "llm"}, "being freed now"),
        ({"free": "llm"}, "switching now"),
    ]
    assert cases
    for body, words in cases:
        got = call(p, "POST", "/gpu", body)
        assert got["status"] == 409 and words in json.loads(got["body"])["error"]["message"], (body, got["body"])
    saved.set()
    t.join(10)
    q._save_slots = real
    gone = call(p, "POST", "/gpu", {"free": "llm"})  # freed now: nothing to free
    assert gone["status"] == 409 and "isn't holding" in json.loads(gone["body"])["error"]["message"], gone["body"]
    assert chat(p, "back")["status"] == 200 and call(p, "POST", "/gpu", {"pin": "llm"})["status"] == 200
    pinned = call(p, "POST", "/gpu", {"free": "llm"})
    assert pinned["status"] == 409 and "unpin it first" in json.loads(pinned["body"])["error"]["message"], pinned["body"]


try:
    timed(a_pin_keeps_its_engine_and_a_call_that_needs_it_gone_is_told_at_once)
    timed(free_now_never_cuts_a_call)
    timed(a_wrong_control_is_refused_plainly)
    timed(the_controls_refuse_what_a_web_page_can_send)
    timed(the_controls_answer_only_their_addresses)
    timed(the_control_address_rule)
    timed(the_controls_host_rule)
    timed(a_pin_set_while_slots_are_saved_stops_the_switch)
    timed(free_now_and_pin_refuse_plainly)
    timed(a_pin_is_refused_while_a_switch_stops_the_engine)
    timed(a_call_during_free_now_counts_what_is_left_of_it)
finally:
    stop_all()
print("model server GPU queue control checks: ok")
