#!/usr/bin/env python3
"""What the hub sends where (backend/waudio/hub/backends.py), seen on the wire: no secret ever reaches the model server (every byte
the hub sends it is searched for the caller's token and Wbridge's key, and no LLM call goes there); Wbridge gets its key,
and nothing else of the hub's; a key it refuses is passed on as Wbridge said it, without either key; a failed write to a caller marks it gone.

  python3 backend/tests/test_hub_wire.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import base64, json, os, socket, time
from modelserver_kit import timed
from hub_kit import ask, hub, server, png, stop_all, wav_clip
from wbridge_kit import KEY, Standin
from waudio import NAME


def no_secret_reaches_server():
    p, w = server(), Standin()
    w.start()
    h = hub({"asr": ["server"], "tts": ["server"], "ocr": ["server"], "wbridge_url": w.route}, server_port=p["relay"].port,
            keys={"wbridge": KEY})
    token = h.callers.add("tester")
    calls = [
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(0.5)).decode()}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": "rose"}),
        (f"/v1/{NAME.lower()}/ocr", {"image": base64.b64encode(png()).decode()}),
        ("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}),  # Wbridge's: never the model server's
    ]
    assert calls
    for path, body in calls:
        assert ask(h, "POST", path, body, token)["status"] == 200, path
    wire = bytes(p["relay"].sent)
    assert len(wire) > 1000, "the calls went through the relay"
    for secret in (token, KEY, token.split("_", 1)[1]):
        assert secret.encode() not in wire, "a secret reached the model server"
    assert b"Authorization" not in wire and b"authorization" not in wire
    assert b"chat/completions" not in wire, "the LLM call went to the model server"
    assert [x for x in w.seen if x[0] == "POST"], "the LLM call went to Wbridge"


def wbridge_gets_its_key_and_nothing_else_of_the_hubs():
    w = Standin()
    w.start()
    h = hub({"wbridge_url": w.route}, keys={"wbridge": KEY})
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "stream": True}, token)
    assert got["status"] == 200 and b"from wbridge" in got["body"]
    method, path, headers, body = w.seen[-1]
    assert path == "/route/v1/chat/completions" and headers["Authorization"] == f"Bearer {KEY}"
    assert token not in json.dumps(headers) and token.encode() not in body
    assert json.loads(body)["messages"] == [{"role": "user", "content": "hi"}]


def a_wbridge_that_refuses_the_key_is_passed_on_as_it_said_it_without_either_key():
    w = Standin()
    w.start()
    h = hub({"wbridge_url": w.route}, keys={"wbridge": "not-its-key"})
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, token)
    assert got["status"] == 401 and "wrong key" in got["body"].decode(), (got["status"], got["body"][:200])  # Wbridge's own
    assert "not-its-key" not in got["body"].decode() and token not in got["body"].decode()


def a_failed_write_to_the_caller_marks_it_gone():
    import threading
    from types import SimpleNamespace
    from waudio.hub.server import _Sink

    class Gone:  # the caller's side of the connection, already closed
        def write(self, data):
            raise BrokenPipeError("closed")

        def flush(self):
            pass

    handler = SimpleNamespace(request_version="HTTP/1.1", wfile=Gone(), send_response=lambda s: None,
                              send_header=lambda k, v: None, end_headers=lambda: None)
    gone = threading.Event()
    sink = _Sink(handler, gone)
    sink.start(200, "audio/pcm")
    try:
        sink.write(b"sound")
        raise AssertionError("wrote to a closed connection")
    except BrokenPipeError:
        pass
    assert gone.is_set(), "the router learns the caller left, whichever notices first"


try:
    timed(no_secret_reaches_server)
    timed(wbridge_gets_its_key_and_nothing_else_of_the_hubs)
    timed(a_wbridge_that_refuses_the_key_is_passed_on_as_it_said_it_without_either_key)
    timed(a_failed_write_to_the_caller_marks_it_gone)
finally:
    stop_all()
print("hub wire checks: ok")
