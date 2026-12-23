#!/usr/bin/env python3
"""The GPU queue's classes (backend/waudio/modelserver/gpuqueue.py, front.py; stand-ins from gpuqueue_kit.py): a live
call goes before waiting background calls (a running call is never cut); a class said by a caller off the owner's
control addresses isn't trusted (the server's default instead); a call that has waited long moves up a class. (The
owner's reservation: test_modelserver_gpuqueue_reserve.py.)

  python3 backend/tests/test_modelserver_gpuqueue_priority.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json
from modelserver_kit import timed, wait_for
from gpuqueue_kit import calls, chat, in_order, server, stop_all, waiting
from waudio.modelserver import gpuqueue
from waudio.modelserver.front import PRIORITY_HEADER


def served(d):
    return [json.loads(c["body"])["messages"][0]["content"] for c in calls(d, "/v1/chat/completions")]


def send(d, sends, gaps=()):
    """sends: (text, class or None), each once the one before is in the queue (gaps: seconds more after each); the
    first one's answer is held until all the others wait behind it. -> their results."""
    def all_wait(threads):
        assert wait_for(lambda: waiting(d) == len(sends) - 1, within=5), waiting(d)
    makers = [lambda t=text, h={PRIORITY_HEADER: cls} if cls else {}: chat(d["port"], t, headers=h) for text, cls in sends]
    return in_order(d, makers, meanwhile=all_wait, gaps=gaps)


def one_at_a_time(**srv):
    return server(llm={"slots": 1}, held=True, **srv)


def a_live_call_goes_before_waiting_background_calls():
    d = one_at_a_time()
    out = send(d, [("running", "normal"), ("batch 1", "background"), ("batch 2", "background"), ("someone waits", "live")])
    assert [o["status"] for o in out] == [200] * 4, [o["status"] for o in out]
    assert served(d) == ["running", "someone waits", "batch 1", "batch 2"], served(d)


def a_class_from_off_the_control_list_is_not_trusted():
    d = one_at_a_time(control_from=["10.9.9.9"])  # this test's calls come from 127.0.0.1: not the hub's address
    out = send(d, [("running", None), ("batch 1", "background"), ("says live", "live")])
    assert [o["status"] for o in out] == [200] * 3
    assert served(d) == ["running", "batch 1", "says live"], served(d)  # both the server's default: arrival order


def a_call_that_waited_long_moves_up_a_class():
    kept, gpuqueue.AGE_S = gpuqueue.AGE_S, 0.5
    try:
        d = one_at_a_time()
        # the batch call waits 0.7 s (more than AGE_S) before the normal one comes: it has moved up to normal by then,
        # and came first
        out = send(d, [("running", "normal"), ("old batch", "background"), ("newer", "normal")], gaps=[0, 0.7, 0])
    finally:
        gpuqueue.AGE_S = kept
    assert [o["status"] for o in out] == [200] * 3
    assert served(d) == ["running", "old batch", "newer"], served(d)


try:
    timed(a_live_call_goes_before_waiting_background_calls)
    timed(a_class_from_off_the_control_list_is_not_trusted)
    timed(a_call_that_waited_long_moves_up_a_class)
finally:
    stop_all()
print("model server GPU queue priority checks: ok")
