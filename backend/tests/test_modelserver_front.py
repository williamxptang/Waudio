#!/usr/bin/env python3
"""The model server's front door (backend/waudio/modelserver/front.py), with a stand-in LLM engine (standin_engine.py)
behind a running server: calls pass through unchanged (path, query, body, headers, answer); a streamed answer arrives
piece by piece as it is made; a caller that hangs up ends the engine's call; the model list and health answer at once
while the LLM is down (the model list from its last copy) and never start it; any other call starts a stopped LLM and
waits for it; a call that would wait longer than its limit gets 503 with Retry-After and the reason, and one to an
engine that can't start gets it at once; every call is one line in the call log with the engine's usage and timings;
the status page says what runs; the door adds under 5 ms; a door whose port is taken stops the server plainly; a
stream ends properly for a caller that asks to close and for an HTTP/1.0 caller; an answer the engine cuts short ends the
caller's connection; HEAD and headers come through as the engine made them; a stray path is 404 and never starts the
LLM; a request it can't take is refused plainly; a caller that leaves while the LLM starts never reaches it; an engine
that just died gets an honest 503; OPTIONS * is answered, never crashed on; a
stopping server starts nothing; a model-list call with a slash never starts the LLM; one connection carries call after call; the status
page escapes what it shows; a chunked upload passes through whole; the model list is copied without a client asking;
a path that can't be passed on is 400; wait counts the front door too.

  python3 backend/tests/test_modelserver_front.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import http.client, json, os, signal, socket, statistics, sys, threading, time
from modelserver_kit import SCRATCH, free_port, http_engine, made, setup, timed, wait_for
from front_kit import ask, close_doors, door, doors, records, next_call_sent_early, calls_reached
from waudio.modelserver.front import STATE_HEADER, WAIT_HEADER, FrontDoorError
from waudio.modelserver.supervisor import server_running
from waits import in_time

def calls_pass_through_unchanged():
    d = door()
    cases = [  # (method, path, body)
        ("POST", "/v1/chat/completions?trace=1", {"model": "x", "messages": [{"role": "user", "content": "hi there"}],
                                                   "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}),
        ("POST", "/tokenize", {"content": "one two three"}),
        ("POST", "/completion", {"prompt": [1, 2, 3], "id_slot": 1, "cache_prompt": True, "n_predict": 4}),
    ]  # (GET /props and the model list: named, never a path: the_model_list_and_props_name_the_model_never_its_path)
    assert cases
    for method, path, body in cases:
        direct = ask(d["engine"], method, path, body, {"X-Test": "direct"})
        through = ask(d["port"], method, path, body, {"X-Test": "through"})
        assert through[0] == direct[0] == 200, (path, direct[0], through[0], through[2][:200])
        assert through[2] == direct[2], (path, direct[2][:200], through[2][:200])
        assert through[1].get("content-type") == direct[1].get("content-type"), path
    written = lambda: [r for r in records(d) if "method" in r]
    seen = wait_for(lambda: len(written()) >= 2 * len(cases), within=3) and written()  # written just after each answer
    assert seen, records(d)
    pairs = [(seen[i], seen[i + 1]) for i in range(0, len(seen), 2)]
    assert len(pairs) == len(cases), seen
    for a, b in pairs:
        assert (a["method"], a["path"], a["body"]) == (b["method"], b["path"], b["body"]), (a, b)
        assert (a["x_test"], b["x_test"]) == ("direct", "through"), "the caller's own headers arrive"


def stream_bytes(port, body):
    """A streamed call: -> (the answer's bytes, seconds to its first piece, seconds to its end)."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    t = time.monotonic()
    c.request("POST", "/v1/chat/completions", body=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    r = c.getresponse()
    out, first = bytearray(), None
    while True:
        chunk = r.read1(65536)
        if not chunk:
            break
        if first is None:
            first = time.monotonic() - t
        out += chunk
    c.close()
    return bytes(out), first, time.monotonic() - t


def a_stream_arrives_as_it_is_made():
    d = door("--stream-n", "5", "--stream-gap", "0.3")
    body = {"messages": [{"role": "user", "content": "tell me five words now please"}], "stream": True}
    direct, _, _ = stream_bytes(d["engine"], body)
    through, first, total = stream_bytes(d["port"], body)
    assert through == direct, (through[-300:], direct[-300:])
    assert first < 0.3 and total >= 1.2, (first, total)  # the first piece long before the last (4 gaps of 0.3 s)
    last = [l for l in through.decode().splitlines() if l.startswith("data: {")][-1]
    assert "timings" in json.loads(last[6:]), "llama-server's timings come through"


def a_caller_that_hangs_up_ends_the_engines_call():
    d = door("--stream-n", "40", "--stream-gap", "0.1", "--answer-s", "5")
    cases = [  # (streamed, read this much first)
        (True, 1),
        (False, 0),
    ]
    assert cases
    for streamed, read_first in cases:
        before = len([r for r in records(d) if r.get("event") == "caller gone"])
        reached = calls_reached(d)
        s = socket.create_connection(("127.0.0.1", d["port"]))
        body = json.dumps({"messages": [{"role": "user", "content": "a long one"}], "stream": streamed}).encode()
        s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                  b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        if read_first:
            s.recv(1)
        assert wait_for(lambda: calls_reached(d) > reached, within=5), "the call reached the engine"
        s.close()  # the caller hangs up
        assert wait_for(lambda: len([r for r in records(d) if r.get("event") == "caller gone"]) > before, within=2), \
            (streamed, records(d)[-3:])


def the_model_list_and_health_answer_at_once_while_the_llm_is_down():
    d = door()
    st, h, models = ask(d["port"], "GET", "/v1/models")
    assert st == 200
    d["sup"].stop("llm")
    t = time.monotonic()
    st, h, again = ask(d["port"], "GET", "/v1/models")
    assert st == 200 and again == models and h.get(STATE_HEADER.lower()) == "stopped", (st, h, again)
    st, h, body = ask(d["port"], "GET", "/v1/health")
    assert st == 503 and "llm" in json.loads(body)["error"]["message"], (st, body)
    in_time(time.monotonic() - t, 0.5, "answered at once (under 0.5 s)")
    time.sleep(0.3)
    assert d["sup"].engines["llm"].state == "stopped", "these calls never start the LLM"


def a_call_starts_a_stopped_llm_and_waits_for_it():
    d = door("--start-s", "1", autostart=False)
    t = time.monotonic()
    st, h, body = ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "wake"}]},
                      {WAIT_HEADER: "6"})
    assert st == 200 and "stand-in answer to: wake" in body.decode(), (st, body[:200])
    assert time.monotonic() - t > 0.9  # it waited for the start
    in_time(time.monotonic() - t, 4, "a stopped LLM started and answered within 4 s")
    assert d["sup"].engines["llm"].state == "ready"


def a_call_that_would_wait_too_long_gets_503_and_the_reason():
    cases = [  # (door settings, wait header, words in the reason, at most this many seconds)
        ({"flags": ("--start-s", "3"), "autostart": False}, "0.5", "starting", 1.5),
        ({"flags": (), "autostart": False, "device": "gpu", "gpu_mib": 4300, "gpu_free": 1000}, "10", "GPU", 1.5),
    ]
    assert cases
    for settings, wait, words, most in cases:
        d = door(*settings["flags"], **{k: v for k, v in settings.items() if k != "flags"})
        t = time.monotonic()
        st, h, body = ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]},
                          {WAIT_HEADER: wait})
        took = time.monotonic() - t
        message = json.loads(body)["error"]["message"]
        assert st == 503 and words in message and int(h["retry-after"]) >= 1, (st, h, message)
        in_time(took, most, f"{words} within its limit")


def every_call_is_one_line_in_the_call_log():
    d = door("--stream-n", "3", "--stream-gap", "0.05")
    ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "plain"}]})
    stream_bytes(d["port"], {"messages": [{"role": "user", "content": "streamed"}], "stream": True})
    d["sup"].stop("llm")
    ask(d["port"], "GET", "/health")
    assert wait_for(lambda: len(d["log"].read_text().splitlines()) >= 3, within=2)
    lines = [json.loads(l) for l in d["log"].read_text().splitlines()]
    plain, streamed, health = lines[-3:]
    for line in (plain, streamed):
        assert line["status"] == 200 and line["engine"] == "llm" and line["client"] == "127.0.0.1", line
        assert line["timings"]["predicted_per_second"] > 0 and line["usage"]["completion_tokens"] > 0, line
    assert health["status"] == 503 and health["path"] == "/health", health


def the_status_page_says_what_runs():
    d = door()
    st, h, body = ask(d["port"], "GET", "/status")
    s = json.loads(body)
    assert st == 200 and s["engines"]["llm"]["state"] == "ready" and s["front"]["llm"] == "llm", s
    st, h, page = ask(d["port"], "GET", "/")
    assert st == 200 and "text/html" in h["content-type"] and b"llm" in page and b"ready" in page, page[:300]


def the_door_adds_under_5_ms():
    d = door()
    body = json.dumps({"content": "a b c"}).encode()

    def times(port, n=60):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        out = []
        for _ in range(n):
            t = time.perf_counter()
            c.request("POST", "/tokenize", body=body, headers={"Content-Type": "application/json"})
            c.getresponse().read()
            out.append(time.perf_counter() - t)
        c.close()
        return min(out[10:])  # the fastest: what the door costs, not how busy this machine is (the first few warm up)

    direct, through = times(d["engine"]), times(d["port"])
    in_time(through - direct, 0.005, "the front door adds under 5 ms")


def a_door_whose_port_is_taken_stops_the_server_plainly():
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    port = taken.getsockname()[1]
    cfg, sup, free, status = setup({"llm": http_engine(role="llm")}, listen=f"127.0.0.1:{port}")
    try:
        sup.run(threading.Event())
        raise AssertionError("the server ran with its door's port taken")
    except FrontDoorError as e:
        assert str(port) in str(e), e
    finally:
        taken.close()
    assert sup.engines["llm"].state == "stopped" and not server_running(cfg), "nothing started, the lock let go"


def raw(port, request, read_until_close=True, within=5):
    """Send request bytes as they are; -> (what came back, whether the connection closed within `within` s)."""
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(within)
    s.sendall(request)
    out, closed = b"", False
    try:
        while True:
            chunk = s.recv(65536)
            if not chunk:
                closed = True
                break
            out += chunk
    except socket.timeout:
        pass
    s.close()
    return out, closed


def a_stream_ends_properly_whatever_the_caller_asked():
    """A caller that asks to close after the answer (curl, older Node) still gets the stream's last chunk; an HTTP/1.0
    caller gets a plain body that ends when the connection closes."""
    d = door("--stream-n", "3", "--stream-gap", "0.05")
    body = json.dumps({"messages": [{"role": "user", "content": "end me"}], "stream": True}).encode()
    cases = [  # (request line and headers, how the answer must end)
        (b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nConnection: close\r\n", b"data: [DONE]\n\n\r\n0\r\n\r\n"),
        (b"POST /v1/chat/completions HTTP/1.0\r\nHost: x\r\n", b"data: [DONE]\n\n"),
    ]
    assert cases
    for head, ending in cases:
        out, closed = raw(d["port"], head + b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                          % (len(body), body))
        assert closed and out.endswith(ending), (head, out[-120:])
        assert (b"Transfer-Encoding: chunked" in out) == head.endswith(b"close\r\n"), out[:300]


def an_answer_the_engine_cuts_short_ends_the_callers_connection():
    """The engine promised 1000 bytes, sent 100 and died: the caller's connection ends at once (it never waits for
    bytes that won't come)."""
    d = door("--cut-body")
    body = json.dumps({"messages": [{"role": "user", "content": "x"}]}).encode()
    t = time.monotonic()
    out, closed = raw(d["port"], b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                      b"Content-Length: %d\r\n\r\n%s" % (len(body), body), within=5)
    assert closed, out[-80:]
    in_time(time.monotonic() - t, 2, "the caller's connection closed within 2 s")
    assert wait_for(lambda: d["log"].exists() and '"bytes": 100' in d["log"].read_text(), within=2)


def head_and_headers_come_through_as_the_engine_made_them():
    d = door()
    c = http.client.HTTPConnection("127.0.0.1", d["port"], timeout=5)
    c.request("HEAD", "/props")
    r = c.getresponse()
    r.read()
    direct = http.client.HTTPConnection("127.0.0.1", d["engine"], timeout=5)
    direct.request("HEAD", "/props")
    rd = direct.getresponse()
    rd.read()
    assert r.status == 200 and r.getheader("Content-Length") == rd.getheader("Content-Length") != "0", \
        (r.getheader("Content-Length"), rd.getheader("Content-Length"))
    c.request("GET", "/props")
    r = c.getresponse()
    r.read()
    names = [k.lower() for k, v in r.getheaders()]
    assert names.count("server") == 1 and names.count("date") == 1, r.getheaders()
    c.close()
    direct.close()


def a_stray_call_is_404_and_never_starts_the_llm():
    d = door(autostart=False)
    for path in ("/favicon.ico", "/robots.txt", "/admin"):
        st, h, body = ask(d["port"], "GET", path)
        assert st == 404, (path, st)
    time.sleep(0.3)
    assert d["sup"].engines["llm"].state == "stopped"


def a_request_it_cant_take_is_refused_plainly():
    d = door()
    cases = [  # (Content-Length said, status)
        (b"twelve", 400),
        (b"-5", 400),
        (b"%d" % (65 * 1024 * 1024), 413),
        (b"\xb2", 400),  # "²" read as Latin-1: a digit to Python, not a length
    ]
    assert cases
    for said, status in cases:
        out, closed = raw(d["port"], b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: " + said +
                          b"\r\n\r\n")
        assert out.startswith(b"HTTP/1.1 %d" % status) and closed, (said, out[:200])


def a_caller_that_leaves_while_the_llm_starts_never_reaches_it():
    d = door("--start-s", "1.5", autostart=False)
    body = json.dumps({"messages": [{"role": "user", "content": "never mind"}]}).encode()
    s = socket.create_connection(("127.0.0.1", d["port"]))
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    time.sleep(0.3)
    s.close()
    assert wait_for(lambda: d["sup"].engines["llm"].state == "ready", within=5)
    time.sleep(0.5)
    assert not [r for r in records(d) if r.get("path") == "/v1/chat/completions"], records(d)
    assert wait_for(lambda: '"status": 499' in d["log"].read_text(), within=2)
    left = [json.loads(l) for l in d["log"].read_text().splitlines() if '"status": 499' in l][-1]
    in_time(left["wait_ms"] / 1000, 1, "let go when the caller left, not when the LLM was up")


def an_engine_that_just_died_gets_an_honest_503():
    """Between a crash and the watch seeing it (up to a round), a call gets 503 with Retry-After, not a bare error."""
    d = door(check_every_s=30.0)
    os.kill(d["sup"].engines["llm"].pid, signal.SIGKILL)
    assert wait_for(lambda: d["sup"].engines["llm"].proc.poll() is not None, within=2)
    st, h, body = ask(d["port"], "POST", "/tokenize", {"content": "x"})
    assert st == 503 and h.get("retry-after") and "isn't answering" in json.loads(body)["error"]["message"], (st, body)


def options_star_is_answered_not_crashed_on():
    d = door()
    out, closed = raw(d["port"], b"OPTIONS * HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 404") and closed, out[:120]


def a_stopping_server_starts_nothing():
    d = door(autostart=False)
    d["sup"].abort.set()  # the server is stopping
    st, h, body = ask(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]})
    assert st == 503 and "stopping" in json.loads(body)["error"]["message"], (st, body)
    time.sleep(0.5)
    assert d["sup"].engines["llm"].state == "stopped"


def a_model_list_call_with_a_slash_never_starts_the_llm():
    """While the LLM is down, /v1/models/ is answered like /v1/models (from the copy) and starts nothing; while it
    runs, the path goes to llama-server as it came."""
    d = door()
    st, h, models = ask(d["port"], "GET", "/v1/models")
    d["sup"].stop("llm")
    st, h, again = ask(d["port"], "GET", "/v1/models/")
    assert st == 200 and again == models, (st, again)
    time.sleep(0.3)
    assert d["sup"].engines["llm"].state == "stopped", "it never starts the LLM"


def one_connection_carries_call_after_call():
    d = door("--stream-n", "2", "--stream-gap", "0.02")
    c = http.client.HTTPConnection("127.0.0.1", d["port"], timeout=10)
    for stream in (False, True, False):
        c.request("POST", "/v1/chat/completions", body=json.dumps({"messages": [{"role": "user", "content": "again"}],
                                                                   "stream": stream}),
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        body = r.read()
        assert r.status == 200 and b"stand-in answer" in body, (stream, body[:200])
    c.close()


def the_status_page_escapes_what_it_shows():
    d = door()
    d["sup"].engines["llm"].reason = "<script>alert(1)</script>"
    st, h, page = ask(d["port"], "GET", "/")
    assert b"<script>alert" not in page and b"&lt;script&gt;alert(1)&lt;/script&gt;" in page, page[-400:]


def a_chunked_upload_passes_through_whole():
    d = door()
    out, closed = raw(d["port"], b"POST /tokenize HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                      b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                      b"6\r\n{\"cont\r\n" b"e\r\nent\": \"a b c\"}\r\n" b"0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200"), out[:200]
    assert [r["body"] for r in records(d) if r.get("path") == "/tokenize"][-1] == '{"content": "a b c"}', records(d)
    for bad in (b"-5\r\nhello\r\n0\r\n\r\n", b"zz\r\nhello\r\n0\r\n\r\n"):  # a sign, junk: refused, not crashed on
        out, closed = raw(d["port"], b"POST /tokenize HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + bad)
        assert out.startswith(b"HTTP/1.1 400") and closed, (bad, out[:120])


def the_model_list_is_copied_without_a_client_asking():
    d = door()
    assert wait_for(lambda: d["sup"].front.models_file.exists(), within=4), "copied once the LLM was ready"
    d["sup"].stop("llm")
    st, h, body = ask(d["port"], "GET", "/v1/models")
    shown = d["sup"].engines["llm"].spec.model_name() or "llm"
    assert st == 200 and json.loads(body)["data"][0]["id"] == shown and b"/models/" not in body, (st, body)  # named, no path


def the_model_list_and_props_name_the_model_never_its_path():
    """GET /v1/models, /models and /props: the engine's answer with its model named as the server's settings name it
    (else its engine's name), wherever it names it (its path, or an alias it was started with), model_path left out:
    the server's folders never reach a caller; the rest as it was, with the engine's state."""
    cases = [("", (), "llm"), ("Stand-in 1B", (), "Stand-in 1B"), ("Stand-in 1B", ("--alias", "foo"), "Stand-in 1B")]
    assert cases  # (the name the settings give it, the engine's own flags, what callers see)
    for model, flags, shown in cases:
        d = door(*flags)
        d["sup"].engines["llm"].spec.model = model
        for path in ("/v1/models", "/models", "/props"):
            direct = json.loads(ask(d["engine"], "GET", path)[2])
            st, h, body = ask(d["port"], "GET", path)
            got = json.loads(body)
            assert st == 200 and b"/models/" not in body and "model_path" not in got, (path, body)
            assert h.get(STATE_HEADER.lower()) == "ready", (path, h)
            if path == "/props":
                assert got == {**{k: v for k, v in direct.items() if k != "model_path"}, "model_alias": shown}, (got, direct)
            else:
                assert got["data"] == [{**direct["data"][0], "id": shown}], (got, direct)


def a_path_that_cant_be_passed_on_is_400():
    d = door()
    out, closed = raw(d["port"], b"GET /v1/models\x01x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 400"), out[:200]


def wait_counts_the_front_door_too():
    """Every engine ready, but the front door not answering (it was never started): wait isn't ready."""
    import fcntl
    from modelserver_kit import cli, toml
    engines = {"llm": http_engine(role="llm")}
    port = free_port()
    cfg, sup, free, status = setup(engines, listen=f"127.0.0.1:{port}")
    settings = toml(engines, status)
    settings.write_text(settings.read_text().replace("[server]\n", f'[server]\nlisten = "127.0.0.1:{port}"\n', 1)
                        .replace('kind = "http"', 'kind = "http"\nrole = "llm"', 1))
    now = time.time()
    status.write_text(json.dumps({"server": {"pid": os.getpid(), "version": "x", "state": "running",
                                             "started_at": now, "written_at": now, "front": ""},
                                  "engines": {"llm": {"state": "ready", "reason": ""}}}))
    with open(status.with_suffix(".lock"), "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
        r = cli("--config", str(settings), "wait", "--timeout", "1.5")
        out, err = r.communicate(timeout=10)
    assert r.returncode == 1 and "front door" in err, (r.returncode, out, err)



def a_caller_that_sends_its_next_call_early_is_not_taken_for_gone():
    """Its next call arriving while the first still streams is more from the caller, not a hang-up: the first answer
    streams to its end and the engine's call is never cut."""
    d = door("--stream-n", "10", "--stream-gap", "0.1")
    before = len([r for r in records(d) if r.get("event") == "caller gone"])
    got, ended = next_call_sent_early(lambda port: socket.create_connection(("127.0.0.1", port)), d["port"])
    assert ended, got[-200:]
    assert len([r for r in records(d) if r.get("event") == "caller gone"]) == before, "never taken for a hang-up"

try:
    timed(calls_pass_through_unchanged)
    timed(a_stream_arrives_as_it_is_made)
    timed(a_caller_that_hangs_up_ends_the_engines_call)
    timed(a_caller_that_sends_its_next_call_early_is_not_taken_for_gone)
    timed(the_model_list_and_health_answer_at_once_while_the_llm_is_down)
    timed(a_call_starts_a_stopped_llm_and_waits_for_it)
    timed(a_call_that_would_wait_too_long_gets_503_and_the_reason)
    timed(every_call_is_one_line_in_the_call_log)
    timed(the_status_page_says_what_runs)
    timed(the_door_adds_under_5_ms)
    timed(a_door_whose_port_is_taken_stops_the_server_plainly)
    timed(a_stream_ends_properly_whatever_the_caller_asked)
    timed(an_answer_the_engine_cuts_short_ends_the_callers_connection)
    timed(head_and_headers_come_through_as_the_engine_made_them)
    timed(a_stray_call_is_404_and_never_starts_the_llm)
    timed(a_request_it_cant_take_is_refused_plainly)
    timed(a_caller_that_leaves_while_the_llm_starts_never_reaches_it)
    timed(an_engine_that_just_died_gets_an_honest_503)
    timed(options_star_is_answered_not_crashed_on)
    timed(a_stopping_server_starts_nothing)
    timed(a_model_list_call_with_a_slash_never_starts_the_llm)
    timed(one_connection_carries_call_after_call)
    timed(the_status_page_escapes_what_it_shows)
    timed(a_chunked_upload_passes_through_whole)
    timed(the_model_list_is_copied_without_a_client_asking)
    timed(the_model_list_and_props_name_the_model_never_its_path)
    timed(a_path_that_cant_be_passed_on_is_400)
    timed(wait_counts_the_front_door_too)
finally:
    close_doors()
print("model server front door checks: ok")
