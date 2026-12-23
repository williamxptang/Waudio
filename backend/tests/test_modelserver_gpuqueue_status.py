#!/usr/bin/env python3
"""The GPU queue in the model server's status (backend/waudio/modelserver/gpuqueue.py, front.py; stand-ins from gpuqueue_kit.py):
its JSON says who holds the card, what runs and who waits; its page says the same in words. GET /gpu is open to any
caller, like /status (read-only, no secrets: decided in plan 6); only its POST controls check control_from.

  python3 backend/tests/test_modelserver_gpuqueue_status.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, threading, time
from modelserver_kit import timed, wait_for
from gpuqueue_kit import ASLEEP_MIB, CARD_MIB, call, calls, chat, read, server, stop_all


def busy_card():
    d = server(("--answer-s", "1.5"))
    p = d["port"]
    holding = threading.Thread(target=lambda: chat(p, "holding"), daemon=True)
    holding.start()
    time.sleep(0.2)
    waiting = threading.Thread(target=lambda: read(p, "Waiting."), daemon=True)
    waiting.start()
    assert wait_for(lambda: d["sup"].queue.snapshot()["0"]["waiting"], within=2)
    return d, holding, waiting


def the_status_says_who_holds_the_card_and_who_waits():
    d, holding, waiting = busy_card()
    st = json.loads(call(d["port"], "GET", "/status")["body"])["gpu_queue"]["0"]
    assert st["holding"] == ["llm"] and st["running"] == {"llm": 1}, st
    assert [w["engine"] for w in st["waiting"]] == ["read-aloud"], st
    holding.join(10)
    waiting.join(10)


def the_status_page_says_it_in_words():
    d, holding, waiting = busy_card()
    page = call(d["port"], "GET", "/")["body"].decode()
    assert "GPU 0: holding: llm · running: llm ×1 · waiting: read-aloud" in page, page[-600:]
    holding.join(10)
    waiting.join(10)


try:
    timed(the_status_says_who_holds_the_card_and_who_waits)
    timed(the_status_page_says_it_in_words)
finally:
    stop_all()
print("model server GPU queue status checks: ok")
