#!/usr/bin/env python3
"""The hub and the model server's GPU (backend/waudio/hub/; the stand-in model server from hub_kit.py): each caller's
class goes with its calls to the model server (the owner's choice, else live for the app's own and normal for other
programs), and a wrong class is refused plainly; while the owner keeps the model server's GPU free its GPU calls go to
the next backend at once, without resting the model server, whose CPU services (dictation) still answer there.

  python3 backend/tests/test_hub_gpu_class.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import base64, http.client, json
from modelserver_kit import timed, wait_for
from hub_kit import MacStandin, ask, hub, log_lines, server, stop_all, wav_clip
from waudio.hub.errors import HubError

SPEAK = {"input": "Hi.", "voice": "rose"}  # read-aloud: the stand-in server's GPU service
AUDIO = {"audio": base64.b64encode(wav_clip(0.5)).decode()}


def classes_seen(p):
    """Every GPU call's class as the model server's queue took it."""
    q, seen = p["sup"].queue, []
    real = q.enter

    def enter(name, limit, gone=None, priority="normal"):
        seen.append(priority)
        return real(name, limit, gone, priority)
    q.enter = enter
    return seen


def a_callers_class_goes_with_its_calls():
    p = server(tts_gpu=True)  # its read-aloud on the GPU
    seen = classes_seen(p)
    h = hub({"tts": ["server"]}, server_port=p["relay"].port)  # the relay calls from 127.0.0.1: an owner's address
    batch, notes = h.callers.add("batch-job"), h.callers.add("notes-app")
    assert h.callers.set_priority("batch-job", "background")
    assert ask(h, "POST", "/v1/audio/speech", SPEAK, batch)["status"] == 200
    assert ask(h, "POST", "/v1/audio/speech", SPEAK, notes)["status"] == 200
    assert seen == ["background", "normal"], seen
    for bad in ("urgent", None, 3):
        try:
            h.callers.set_priority("notes-app", bad)
        except HubError as e:
            assert e.kind == "user" and "live" in str(e), e
        else:
            raise AssertionError(f"accepted {bad!r}")
    assert h.callers.set_priority("nobody", "live") is False


def a_reserved_gpu_sends_its_calls_on_without_resting_the_server():
    p = server(tts_gpu=True)
    h = hub({"tts": ["server", "mac"], "asr": ["server"]}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    c = http.client.HTTPConnection("127.0.0.1", p["port"], timeout=10)
    c.request("POST", "/gpu", json.dumps({"reserve": 600}), {"Content-Type": "application/json"})
    assert c.getresponse().status == 200
    c.close()
    got = ask(h, "POST", "/v1/audio/speech", SPEAK, token)
    assert got["status"] == 200 and got["s"] < 3, (got["status"], got["s"])
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["server", "mac"]
    assert h.router.status()["server"]["cooling_s"] == 0, "the model server isn't rested for its reserved GPU"
    heard = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert heard["status"] == 200 and b"hello from box two" in heard["body"], heard["body"][:200]  # its CPU, still


def with_fallback_off_a_reserved_gpu_is_said_plainly():
    p = server(tts_gpu=True)
    h = hub({"tts": ["server", "mac"], "fallback": False}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    c = http.client.HTTPConnection("127.0.0.1", p["port"], timeout=10)
    c.request("POST", "/gpu", json.dumps({"reserve": True}), {"Content-Type": "application/json"})
    assert c.getresponse().status == 200
    c.close()
    got = ask(h, "POST", "/v1/audio/speech", SPEAK, token)
    assert got["status"] == 503 and b"keeps the GPU free" in got["body"], (got["status"], got["body"][:300])


try:
    timed(a_callers_class_goes_with_its_calls)
    timed(with_fallback_off_a_reserved_gpu_is_said_plainly)
    timed(a_reserved_gpu_sends_its_calls_on_without_resting_the_server)
finally:
    stop_all()
print("hub GPU class checks: ok")
