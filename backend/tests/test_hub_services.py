#!/usr/bin/env python3
"""The hub's API (backend/waudio/hub/server.py) reaches every backend a service allows, with stand-ins of the real
shapes (hub_kit.py): dictation on this Mac and on the model server (whole, or streamed as partial text), read-aloud on both
(16-bit 24 kHz, or WAV), a page read on both (a bad one refused plainly), the LLM on the model server and on the owner's providers (Claude, DeepSeek, a server on this Mac with no key) (whole,
or streamed piece by piece as it is made), reading aloud on this Mac's speakers; the catalog lists the profiles and
each service's backends (for the model server, its engine and state for each service); each call is logged with the backend that answered.

  python3 backend/tests/test_hub_services.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import base64, http.client, json, time
from modelserver_kit import timed, wait_for
from hub_kit import MacStandin, ask, hub, log_lines, server, png, stop_all, wav_clip
from wbridge_kit import Standin
from waudio import NAME

OWN = f"/v1/{NAME.lower()}"


def every_service_reaches_each_backend_it_allows():
    p = server()
    h = hub(server_port=p["relay"].port, mac=MacStandin(), llm=True)
    token = h.callers.add("tester")
    audio = base64.b64encode(wav_clip(1.0)).decode()
    cases = [  # (settings changed, path, body, the backend that must answer, words its answer must hold)
        ({"asr": ["mac"]}, "/v1/audio/transcriptions", {"audio": audio}, "mac", "hello from this mac"),
        ({"asr": ["server"]}, "/v1/audio/transcriptions", {"audio": audio}, "server", "hello from box two"),
        ({"tts": ["mac"]}, "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, "mac", None),
        ({"tts": ["server"]}, "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, "server", None),
        ({"ocr": ["mac"]}, f"{OWN}/ocr", {"image": base64.b64encode(png()).decode()}, "mac", "read on this mac"),
        ({"ocr": ["server"]}, f"{OWN}/ocr", {"image": base64.b64encode(png()).decode()}, "server", "a page 8 x 4"),
        ({}, "/v1/chat/completions", {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}, "wbridge:claude",
         "from wbridge"),  # the LLM: Wbridge's, whatever the other settings say
    ]
    assert cases
    done = 0
    for change, path, body, backend, words in cases:
        for k, v in change.items():
            setattr(h.settings, k, v)
        got = ask(h, "POST", path, body, token)
        assert got["status"] == 200, (path, backend, got["status"], got["body"][:300])
        if words:
            assert words in got["body"].decode(), (path, backend, got["body"][:300])
        else:
            assert got["headers"]["content-type"] == "audio/pcm" and len(got["body"]) >= 2, (path, backend)
        assert wait_for(lambda: len(log_lines(h)) == done + 1, within=2), "the call was logged"
        done += 1
        assert log_lines(h)[-1]["backend"] == backend, (path, log_lines(h)[-1])


def a_bad_page_is_refused_plainly_by_either_backend():
    p = server()
    h = hub(server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    cases = ["mac", "server"]
    assert cases
    for backend in cases:
        h.settings.ocr = [backend]
        got = ask(h, "POST", f"{OWN}/ocr", {"image": base64.b64encode(b"not a picture").decode()}, token)
        assert got["status"] == 400 and "image" in json.loads(got["body"])["error"]["message"], (backend, got["body"])


def an_llm_answer_streams_piece_by_piece():
    h = hub(llm=True)
    token = h.callers.add("tester")
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=20)
    c.request("POST", "/v1/chat/completions", json.dumps({"model": "pings", "stream": True, "messages": [{"role": "user", "content": "go"}]}),
              {"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    r = c.getresponse()
    arrivals = []
    while True:
        chunk = r.read1(65536)
        if not chunk:
            break
        arrivals.append(time.monotonic())
    c.close()
    assert r.status == 200 and len(arrivals) >= 4, len(arrivals)  # the stand-in Wbridge sends 8 pieces 0.15 s apart
    assert arrivals[-1] - arrivals[0] >= 0.3, "pieces arrived as they were made, not all at once"


def dictation_streams_partial_text_from_either_backend():
    p = server()
    h = hub(server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    cases = [("mac", "hello from this mac"), ("server", "hello from box two")]
    assert cases
    for backend, said in cases:
        h.settings.asr = [backend]
        got = ask(h, "POST", "/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(),
                                                          "stream": True}, token)
        events = [json.loads(l[6:]) for l in got["body"].decode().splitlines() if l.startswith("data: ")]
        deltas = [e["delta"] for e in events if e["type"] == "transcript.text.delta"]
        assert len(deltas) >= 2 and "".join(deltas).strip() == said, (backend, deltas)
        assert events[-1]["type"] == "transcript.text.done" and events[-1]["text"] == said, events[-1]


def read_aloud_as_wav_streams_its_header_first():
    h = hub(mac=MacStandin())
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/speech", {"input": "Hello.", "voice": "rose", "response_format": "wav"}, token)
    assert got["status"] == 200 and got["body"][:4] == b"RIFF" and got["headers"]["content-type"] == "audio/wav"
    assert (len(got["body"]) - 44) == 4 * 4800 * 2, len(got["body"])  # the stand-in's 4 pieces of 4800 samples, 16-bit


def speak_reads_aloud_on_this_macs_speakers():
    played = []
    h = hub(mac=MacStandin(), played=played)
    token = h.callers.add("tester", services=["speak"])  # granted by name
    cases = [  # (the call, what this Mac reads: (text, voice, persona); None is the owner's chosen one)
        ({"input": "Out loud.", "voice": "tom", "persona": "Gently."}, ("Out loud.", "tom", "Gently.")),
        ({"input": "In my own voice."}, ("In my own voice.", None, None)),
    ]
    assert cases
    for body, heard in cases:
        got = ask(h, "POST", f"{OWN}/speak", body, token)
        assert got["status"] == 200 and played[-1] == heard, (got["body"], played)
    assert ask(h, "POST", f"{OWN}/speak", {"voice": "tom"}, token)["status"] == 400, "no text to read"


def the_catalog_lists_wbridges_profiles_and_the_other_backends():
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin(), llm=True)
    token = h.callers.add("tester")
    h.router.check("server")  # its status read: which engine answers each service there
    got = json.loads(ask(h, "GET", "/v1/models", token=token)["body"])
    assert [m["id"] for m in got["data"]] == ["fast", "opus"], got["data"]  # Wbridge's own list
    there = [b for b in got[NAME.lower()]["asr"] if b["name"] == "server"][0]["models"]
    assert {"asr", "llm"} <= set(there) and all(m.get("engine") and m.get("state") for m in there.values()), there
    cat = got[NAME.lower()]
    assert [b["name"] for b in cat["asr"]] == ["mac", "server"], cat["asr"]
    assert cat["tts"][0]["voices"] == ["rose", "tom"], cat["tts"]
    assert [r["backend"] for r in cat["llm"]["default"]] == ["wbridge"], cat["llm"]
    assert all({"streaming", "languages", "version", "state"} <= set(b) for b in cat["asr"]), cat["asr"]
    assert "English" in cat["asr"][0]["languages"] and "url" not in json.dumps(cat), "no addresses in the catalog"


def what_callers_see_never_names_an_address():
    h = hub({"asr": ["server", "mac"], "server_url": "http://127.0.0.1:9"}, mac=MacStandin())  # the model server down
    token = h.callers.add("tester")
    h.router.check("server")
    paths = ("/v1/models", f"{OWN}/status")
    assert paths
    for path in paths:
        body = ask(h, "GET", path, token=token)["body"].decode()
        assert "127.0.0.1" not in body and "offline" in body, (path, body[:300])


def callers_see_which_problems_there_are_never_their_text():
    w = Standin()
    w.start()
    h = hub({"wbridge_url": w.route}, keys={"wbridge": "not-its-key"})  # Wbridge refuses the hub's key
    token = h.callers.add("tester")
    ask(h, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, token)
    h.router.check("wbridge")  # its health check says it too
    items = json.loads(ask(h, "GET", f"{OWN}/status", token=token)["body"])["attention"]
    assert all(set(i) == {"key", "since"} for i in items), items  # its text (an address, a key's piece): the owner's


try:
    timed(every_service_reaches_each_backend_it_allows)
    timed(a_bad_page_is_refused_plainly_by_either_backend)
    timed(an_llm_answer_streams_piece_by_piece)
    timed(dictation_streams_partial_text_from_either_backend)
    timed(read_aloud_as_wav_streams_its_header_first)
    timed(speak_reads_aloud_on_this_macs_speakers)
    timed(the_catalog_lists_wbridges_profiles_and_the_other_backends)
    timed(what_callers_see_never_names_an_address)
    timed(callers_see_which_problems_there_are_never_their_text)
finally:
    stop_all()
print("hub service checks: ok")
