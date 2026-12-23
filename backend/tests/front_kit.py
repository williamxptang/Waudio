"""Shared by the front door's checks (test_modelserver_front.py, test_modelserver_front_edges.py): door(), a running
model server with a front door and one stand-in LLM (its calls recorded); ask(), one HTTP call; records(), the
stand-in's calls; close_doors(), every server started here stopped."""
import http.client, json, threading, time
from modelserver_kit import SCRATCH, free_port, http_engine, made, setup, wait_for

doors = []  # (stop event, thread) of every server started here


def door(*flags, autostart=True, start_timeout_s=5, device="cpu", gpu_mib=0, gpu_free=8000, **server):
    """A running server with a front door and one LLM engine (the stand-in, its calls recorded)."""
    record = SCRATCH / f"calls-{time.time_ns()}.jsonl"
    record.write_text("")
    engine = http_engine("--record", str(record), *flags, device=device, gpu_mib=gpu_mib, autostart=autostart,
                         start_timeout_s=start_timeout_s, role="llm")
    port = free_port()
    log = SCRATCH / f"front-{time.time_ns()}.jsonl"
    cfg, sup, free, status = setup({"llm": engine}, gpu_free=gpu_free, listen=f"127.0.0.1:{port}", call_log=str(log),
                                   **server)
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,), daemon=True)
    t.start()
    doors.append((stop, t))
    assert wait_for(lambda: sup.front is not None, within=3), "the front door is up"
    if autostart:
        assert wait_for(lambda: sup.engines["llm"].state == "ready", within=start_timeout_s + 2), sup.engines["llm"].reason
    return {"sup": sup, "free": free, "port": port, "engine": engine["port"], "record": record, "log": log}


def ask(port, method, path, body=None, headers=None, timeout=20):
    """-> (status, headers dict, body bytes)."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    c.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
    r = c.getresponse()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
    c.close()
    return out


def records(d):
    return [json.loads(l) for l in d["record"].read_text().splitlines() if l.strip()]


def close_doors():
    for stop, t in doors:
        stop.set()
    for stop, t in doors:
        t.join(20)
    for s in made:
        s.stop_all()


def next_call_sent_early(sock_factory, port):
    """A caller that sends its next call (pipelined) while its first is still streaming: -> (the first answer's bytes,
    whether it ended properly)."""
    s = sock_factory(port)
    s.settimeout(15)  # a door that hangs fails here, plainly, never at the run's limit
    body = json.dumps({"messages": [{"role": "user", "content": "a long one"}], "stream": True}).encode()
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    first = s.recv(1)  # the answer has started
    s.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")  # its next call, early
    got, end = bytearray(first), time.monotonic() + 15
    while b"[DONE]" not in got and time.monotonic() < end:
        chunk = s.recv(65536)
        if not chunk:
            break
        got += chunk
    s.close()
    return bytes(got), b"[DONE]" in got


def calls_reached(d):
    """How many chat calls the engine behind this door has read (its own record of each)."""
    return len([r for r in records(d) if r.get("method") == "POST" and r.get("path") == "/v1/chat/completions"])
