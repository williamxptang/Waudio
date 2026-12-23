#!/usr/bin/env python3
"""The model server's GPU queue (backend/waudio/modelserver/gpuqueue.py), through the front door, on stand-ins
(gpuqueue_kit.py): calls are served strictly in arrival order whatever their model (LLM, LLM, read-aloud, LLM: the
LLM calls ahead run side by side, read-aloud only once they finished, the last LLM call only after read-aloud), a
running call is never cut, the card never holds more than it has; a read-aloud asked for during a long streamed answer
waits for its end; two calls at once share the LLM's slots; a caller that hangs up leaves the queue and never reaches its engine;
OPTIONS and HEAD never switch the card; dictation (CPU) never queues.

  python3 backend/tests/test_modelserver_gpuqueue.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import http.client, json, socket, threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import CARD_MIB, call, calls, chat, in_order, read, server, stop_all


def calls_are_served_in_arrival_order_whatever_their_model():
    d = server(("--answer-s", "1.0"))
    p = d["port"]
    out = in_order(d, [lambda: chat(p, "first"), lambda: chat(p, "second"), lambda: read(p, "third."),
                       lambda: chat(p, "fourth")])
    assert [o["status"] for o in out] == [200] * 4, [(o["status"], o["body"][:200]) for o in out]
    got = calls(d)
    llm = [c for c in got if c["path"] == "/v1/chat/completions"]
    tts = [c for c in got if c["path"] == "/v1/audio/speech"]
    assert [json.loads(c["body"])["messages"][0]["content"] for c in llm] == ["first", "second", "fourth"]
    assert len(tts) == 1
    # the first two ran side by side (2 slots); read-aloud started after both had answered (never cut); the fourth,
    # though the LLM's, waited for read-aloud (it came after it)
    first, second, fourth = llm
    assert second["at"] - first["at"] < 0.5, (first["at"], second["at"])
    assert tts[0]["at"] >= first["at"] + 1.0 and tts[0]["at"] >= second["at"] + 1.0, (first["at"], second["at"], tts[0]["at"])
    assert fourth["at"] > tts[0]["at"], (tts[0]["at"], fourth["at"])
    assert d["peak"]["mib"] <= CARD_MIB, d["peak"]
    # the switch to read-aloud stopped the LLM; the fourth call started it again
    assert out[3]["s"] > 1.0, "the last LLM call waited for read-aloud and the LLM's start"


def a_long_streamed_answer_is_never_cut_for_read_aloud():
    d = server(("--stream-n", "20", "--stream-gap", "0.1"))
    p = d["port"]
    pieces = []

    def stream():
        c = http.client.HTTPConnection("127.0.0.1", p, timeout=30)
        c.request("POST", "/v1/chat/completions", json.dumps({"stream": True, "messages": [{"role": "user", "content": "a long one"}]}),
                  {"Content-Type": "application/json"})
        r = c.getresponse()
        for line in r.read().decode().splitlines():
            if line.startswith("data: "):
                pieces.append(line[6:])
        c.close()
        return {"status": r.status, "ended": time.monotonic()}

    out = in_order(d, [stream, lambda: dict(read(p, "Wait for me."), ended=time.monotonic())])
    assert out[0]["status"] == 200 and pieces and pieces[-1] == "[DONE]" and len(pieces) == 21, pieces[-3:]
    assert out[1]["status"] == 200 and out[1]["ended"] > out[0]["ended"], out[1]["status"]
    assert d["peak"]["mib"] <= CARD_MIB


def two_calls_at_once_share_the_llms_slots():
    cases = [  # (slots, does the second of two 1 s answers sent 0.1 s apart start before the first has answered)
        (2, True),
        (1, False),
    ]
    assert cases
    for slots, together in cases:
        d = server(("--answer-s", "1.0"), llm={"slots": slots})
        p = d["port"]
        out = in_order(d, [lambda: chat(p, "a"), lambda: chat(p, "b")])
        assert [o["status"] for o in out] == [200, 200]
        a, b = [c["at"] for c in calls(d, "/v1/chat/completions")]
        assert (b - a < 1.0) == together, (slots, a, b)  # the first answers 1 s after it starts


def a_caller_that_hangs_up_leaves_the_queue():
    d = server(("--answer-s", "1.5"))
    p = d["port"]
    first = threading.Thread(target=lambda: chat(p, "holding"), daemon=True)
    first.start()
    time.sleep(0.2)
    s = socket.create_connection(("127.0.0.1", p))
    body = json.dumps({"input": "never mind.", "voice": "tom"}).encode()
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n"
              % len(body) + body)
    assert wait_for(lambda: d["sup"].queue.snapshot()["0"]["waiting"], within=2)
    s.close()
    assert wait_for(lambda: not d["sup"].queue.snapshot()["0"]["waiting"], within=2), d["sup"].queue.snapshot()
    after = chat(p, "next")
    first.join(10)
    assert after["status"] == 200 and not calls(d, "/v1/audio/speech")
    assert d["sup"].engines["read-aloud"].state == "stopped", "nothing was started for a caller who left"


def options_and_head_never_switch_the_card():
    d = server()
    p = d["port"]
    assert read(p, "Holding the card.")["status"] == 200  # the LLM stopped for read-aloud
    cases = ["OPTIONS", "HEAD"]
    assert cases
    for method in cases:
        got = call(p, method, "/v1/chat/completions")
        assert got["status"] == 503, (method, got["status"])
    assert d["sup"].engines["llm"].state == "stopped" and d["sup"].engines["read-aloud"].state == "ready"


def dictation_never_queues_for_the_gpu():
    d = server(("--answer-s", "2.0"))
    p = d["port"]
    holding = threading.Thread(target=lambda: chat(p, "holding"), daemon=True)
    holding.start()
    time.sleep(0.2)
    waiting = threading.Thread(target=lambda: read(p, "Waiting."), daemon=True)
    waiting.start()
    time.sleep(0.2)
    from speech_kit import wav_clip
    from waudio.modelserver import speech
    body, ctype = speech.multipart({}, [("file", "clip.wav", wav_clip(1.0), "audio/wav")])
    got = call(p, "POST", "/v1/audio/transcriptions", body, {"Content-Type": ctype})
    assert got["status"] == 200 and got["s"] < 1.0, (got["status"], got["s"])
    holding.join(10)
    waiting.join(10)


try:
    timed(calls_are_served_in_arrival_order_whatever_their_model)
    timed(a_long_streamed_answer_is_never_cut_for_read_aloud)
    timed(two_calls_at_once_share_the_llms_slots)
    timed(a_caller_that_hangs_up_leaves_the_queue)
    timed(options_and_head_never_switch_the_card)
    timed(dictation_never_queues_for_the_gpu)
finally:
    stop_all()
print("model server GPU queue checks: ok")
