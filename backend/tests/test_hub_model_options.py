#!/usr/bin/env python3
"""The owner's options per voice model through a real hub (backend/waudio/hub/server.py, options.py; stand-ins from
hub_kit.py): the model server's read-aloud model gets its sampling by the name its status gives it (or the one its engine
or route names), a program's own value wins, and this Mac's reader gets a program's own sampling. (The LLM has no
options kept here: Wbridge keeps its own; an older config's model_options.llm is ignored.)
# needs: macos

  python3 backend/tests/test_hub_model_options.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json
from modelserver_kit import timed, wait_for
from hub_kit import STANDIN_VOICE, MacStandin, ask, hub, server, stop_all


def the_model_servers_voice_model_gets_its_options_by_the_model_it_runs():
    """The model server's voice model gets the owner's options for the model it runs now (as its status names it),
    whatever the route says; a program's own sampling wins over the owner's."""
    opts = {"tts": {f"server:{STANDIN_VOICE}": {"temperature": 0.6, "top_k": 30}}}
    cases = [  # (the read-aloud call's own sampling, the temperature its reading must get)
        ({}, 0.6),
        ({"temperature": 0.3}, 0.3),
    ]
    assert cases
    for own, voice_temperature in cases:
        p = server()
        h = hub({"tts": ["server"], "model_options": opts}, server_port=p["relay"].port)
        token = h.callers.add("tester")
        catalog = lambda: json.loads(ask(h, "GET", "/v1/models", None, token)["body"])
        assert wait_for(lambda: STANDIN_VOICE in json.dumps(catalog()), within=5), "the hub knows the server's models by name"
        assert ask(h, "POST", "/v1/audio/speech", {"input": "Hello.", "voice": "rose", **own}, token)["status"] == 200
        said = [r["fields"] for r in records(p) if r.get("path") == "/v1/audio/speech" and "text" in r.get("fields", {})][-1]
        assert float(said["temperature"]) == voice_temperature and int(said["top_k"]) == 30, (own, said)


def the_model_servers_options_hold_before_its_first_status_and_without_a_model_name():
    """Before the hub has heard from the model server (no status yet), a reading gets the options kept under its engine's
    name (as its card shows it) when only one model has any; with two it is unsure and sends none."""
    from waudio.hub.backends import ModelServer
    opts = {"tts": {"server:read-aloud": {"temperature": 0.6}}}
    h = hub({"tts": ["server"], "model_options": opts, "server_url": "http://127.0.0.1:9"})
    fresh = ModelServer("http://127.0.0.1:9")  # nothing heard from it yet
    assert h.with_tts_options(fresh, {"input": "Hello."}, "read-aloud")["temperature"] == 0.6
    cases = [({"server:read-aloud": {"temperature": 0.6}}, 0.6), ({}, None),  # (the kept voice options, what is sent)
             ({"server:read-aloud": {"temperature": 0.6}, "server:old-voice": {"temperature": 0.9}}, None)]  # two: unsure
    assert cases
    for kept, sent in cases:  # its route as the voice page saves it (["server"], no model): the one with options, if one
        h.settings.model_options = {"tts": kept}
        assert h.with_tts_options(fresh, {"input": "Hello."}, None).get("temperature") == sent, (kept, sent)
    h.settings.model_options = opts
    p = server(named=False)
    h2 = hub({"tts": ["server"], "model_options": opts}, server_port=p["relay"].port)
    token = h2.callers.add("tester")
    assert wait_for(lambda: "read-aloud" in ask(h2, "GET", "/v1/models", None, token)["body"].decode(), within=5)
    assert ask(h2, "POST", "/v1/audio/speech", {"input": "Hello.", "voice": "rose"}, token)["status"] == 200
    said = [r["fields"] for r in records(p) if r.get("path") == "/v1/audio/speech" and "text" in r.get("fields", {})][-1]
    assert float(said["temperature"]) == 0.6, said


def a_programs_own_sampling_reaches_this_macs_reader():
    """A read-aloud call routed to this Mac carries the program's own sampling to the Mac's reader (over the owner's)."""
    mac = MacStandin()
    h = hub({"tts": ["mac"]}, mac=mac)
    token = h.callers.add("tester")
    assert ask(h, "POST", "/v1/audio/speech", {"input": "Hello.", "voice": "rose", "temperature": 0.3}, token)["status"] == 200
    assert mac.sampling == {"temperature": 0.3}, mac.sampling


def records(p):
    return [json.loads(l) for l in p["record"].read_text().splitlines() if l.strip()]


try:
    timed(the_model_servers_voice_model_gets_its_options_by_the_model_it_runs)
    timed(the_model_servers_options_hold_before_its_first_status_and_without_a_model_name)
    timed(a_programs_own_sampling_reaches_this_macs_reader)
finally:
    stop_all()
print("hub model option checks: ok")
