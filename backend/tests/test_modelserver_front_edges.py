#!/usr/bin/env python3
"""The front door at its edges (backend/waudio/modelserver/front.py; stand-ins from front_kit.py): a caller that sent
extra bytes and then hangs up still ends the engine's call; an answer that ends with its connection (no length, not
chunked) is cut by a hang-up too; a hang-up after a complete answer cuts nothing; a ready but wedged engine never holds
the model list for the long limit; a failed start is tried again only RETRY_AGAIN_S after it ended (not after it
began); a model list that can't be copied is said once, and a failed write of it leaves no temporary file; many
calls on a stopped LLM start it once; threads and sockets come back after many calls.

  python3 backend/tests/test_modelserver_front_edges.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, socket, threading, time
from modelserver_kit import timed, wait_for
from front_kit import ask, close_doors, door, records
import psutil
import waudio.modelserver.front as front_module

CHAT = b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"


def gone_count(d):
    return len([r for r in records(d) if r.get("event") == "caller gone"])


def a_hang_up_after_extra_bytes_still_ends_the_engines_call():
    d = door("--answer-s", "5")
    before = gone_count(d)
    body = json.dumps({"messages": [{"role": "user", "content": "a long one"}]}).encode()
    s = socket.create_connection(("127.0.0.1", d["port"]))
    s.sendall(CHAT % (len(body), body))
    time.sleep(0.3)  # the request has been read
    s.sendall(b"X")  # a stray byte after it, left unread on the connection
    time.sleep(0.3)
    s.close()
    assert wait_for(lambda: gone_count(d) > before, within=2), records(d)[-3:]


def a_hang_up_cuts_an_answer_that_ends_with_its_connection():
    d = door()
    before = gone_count(d)
    s = socket.create_connection(("127.0.0.1", d["port"]))
    s.sendall(b"POST /v1/slow-close HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
    s.recv(1)  # the answer has started
    time.sleep(0.3)
    s.close()
    assert wait_for(lambda: gone_count(d) > before, within=2), records(d)[-3:]


def a_hang_up_after_a_complete_answer_cuts_nothing():
    d = door()
    before = gone_count(d)
    body = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode()
    s = socket.create_connection(("127.0.0.1", d["port"]))
    s.sendall(CHAT % (len(body), body))
    got = b""
    while b"\r\n\r\n" not in got or not got.rstrip().endswith(b"}"):
        part = s.recv(65536)
        if not part:
            break
        got += part
    s.close()
    time.sleep(0.5)
    assert gone_count(d) == before, records(d)[-3:]
    line = [json.loads(l) for l in d["log"].read_text().splitlines() if l.strip()][-1]
    assert line["status"] == 200, line


def a_wedged_ready_engine_never_holds_the_model_list():
    d = door("--hang-models")
    t = time.monotonic()
    st, h, body = ask(d["port"], "GET", "/v1/models", timeout=30)
    took = time.monotonic() - t
    assert st == 503 and took < 8, (st, took, body[:200])


def a_model_list_that_cant_be_copied_is_said_once_not_every_second():
    import logging
    said = []
    class Catch(logging.Handler):
        def emit(self, record):
            if "copying the model list" in record.getMessage():
                said.append(record.getMessage())
    catch = Catch()
    logging.getLogger("waudio.modelserver").addHandler(catch)
    try:
        door("--drop-models")
        time.sleep(3.5)  # tried again every second
    finally:
        logging.getLogger("waudio.modelserver").removeHandler(catch)
    assert len(said) == 1, said


def a_model_list_write_that_fails_leaves_no_temporary_file(tmp=None):
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.mkdtemp())
    target = folder / "models.json"
    target.mkdir()  # a folder where the file should go: the swap fails
    front_module.keep_models(target, b'{"data": []}')
    assert [p.name for p in folder.iterdir()] == ["models.json"], list(folder.iterdir())


def a_failed_start_is_tried_again_only_after_its_gap_from_its_end():
    kept, front_module.RETRY_AGAIN_S = front_module.RETRY_AGAIN_S, 1.0
    try:
        d = door("--die-starting", "1.5", autostart=False)
        e = d["sup"].engines["llm"]
        st, h, body = ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]})
        assert st == 503 and e.state == "failed", (st, e.state, body[:200])
        since = e.since
        t = time.monotonic()  # 1.5 s after the attempt began, but just after it ended: not tried again yet
        st, h, body = ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]})
        assert st == 503 and e.since == since and time.monotonic() - t < 0.8, (st, e.since - since, time.monotonic() - t)
    finally:
        front_module.RETRY_AGAIN_S = kept


def many_calls_on_a_stopped_llm_start_it_once():
    d = door(autostart=False)
    e = d["sup"].engines["llm"]
    starts, real = [], e.start
    def counted(**kw):
        starts.append(1)
        return real(**kw)
    e.start = counted
    got = []
    calls = [threading.Thread(target=lambda: got.append(ask(d["port"], "POST", "/v1/chat/completions",
                                                            {"messages": [{"role": "user", "content": "x"}]})[0]))
             for _ in range(6)]
    for t in calls:
        t.start()
    for t in calls:
        t.join(30)
    assert got == [200] * 6 and len(starts) == 1, (got, len(starts))


def threads_and_sockets_come_back_after_many_calls():
    d = door()
    ask(d["port"], "GET", "/v1/models")
    time.sleep(0.5)
    threads, fds = threading.active_count(), psutil.Process().num_fds()
    for _ in range(40):
        assert ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]})[0] == 200
    assert wait_for(lambda: threading.active_count() <= threads + 2 and psutil.Process().num_fds() <= fds + 4, within=5), \
        (threading.active_count(), threads, psutil.Process().num_fds(), fds)


try:
    timed(a_hang_up_after_extra_bytes_still_ends_the_engines_call)
    timed(a_hang_up_cuts_an_answer_that_ends_with_its_connection)
    timed(a_hang_up_after_a_complete_answer_cuts_nothing)
    timed(a_wedged_ready_engine_never_holds_the_model_list)
    timed(a_failed_start_is_tried_again_only_after_its_gap_from_its_end)
    timed(a_model_list_that_cant_be_copied_is_said_once_not_every_second)
    timed(a_model_list_write_that_fails_leaves_no_temporary_file)
    timed(many_calls_on_a_stopped_llm_start_it_once)
    timed(threads_and_sockets_come_back_after_many_calls)
finally:
    close_doors()
print("model server front door edge checks: ok")
