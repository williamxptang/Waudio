#!/usr/bin/env python3
"""The hub when a backend misbehaves (backend/waudio/hub/; dictation, read-aloud and page reading between this Mac and
the model server): a backend that never answers is given up on at the hub's limit and the next one answers; one that says
"busy, come back in 7 s" is passed on to the caller as 503 with Retry-After when there is no other (honoured at most 10
minutes); one that answers garbage, or a 200 whose body (or sound) never comes, is the next one's turn; this Mac's own
model failing hands the call on (a missing voice is the caller's mistake); a caller who leaves never cools a backend nor
moves the call on, and is logged as 499; with fallback off a cooling backend is never replaced; streamed dictation
failing before its first word moves on; audio this Mac can't read goes to the next backend, and so does another
program's clip over 5 minutes; the model server with two addresses takes home again at once and a call is never sent
twice. (The LLM is Wbridge's alone: its failures are its own, passed on as it said them: test_hub_wbridge.py.)

  python3 backend/tests/test_hub_failures.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import base64, http.client, http.server, json, socket, threading, time
import numpy as np
from modelserver_kit import timed, wait_for
from hub_kit import MacStandin, Odd, ask, hub, log_lines, server, server_dictation_cut, png, stop_all, wav_clip
from waudio import NAME
from waudio.hub import router as router_module

OWN = f"/v1/{NAME.lower()}"
AUDIO = {"audio": base64.b64encode(wav_clip(0.5)).decode()}


def a_backend_that_never_answers_is_given_up_on_and_the_next_answers():
    silent = Odd("silent")
    h = hub({"asr": ["server", "mac"], "timeout_s": 1.0}, server_port=silent.port, mac=MacStandin())
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert got["status"] == 200 and b"hello from this mac" in got["body"] and got["s"] < 3, (got["status"], got["s"])
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["server", "mac"]


def busy_with_retry_after_is_passed_on_when_there_is_no_other():
    busy = Odd("busy")  # it says: busy, come back in 7 s
    h = hub({"asr": ["server"]}, server_port=busy.port)
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert got["status"] == 503 and got["headers"]["retry-after"] == "7", (got["status"], got["headers"])
    again = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert again["status"] == 503 and busy.posts == 1, "cooling down: not asked again within its 7 s"


def an_unusable_answer_is_the_next_backends_turn():
    cases = [  # (how the model server answers, path, body, the next backend's words)
        ("garbage", "/v1/audio/transcriptions", AUDIO, b"hello from this mac"),
        ("garbage", f"{OWN}/ocr", {"image": base64.b64encode(png()).decode()}, b"read on this mac"),
        ("bad-event", "/v1/audio/transcriptions", {**AUDIO, "stream": True}, b"hello from this mac"),  # before a word
    ]
    assert cases
    for how, path, body, words in cases:
        odd = Odd(how)
        h = hub({"asr": ["server", "mac"], "ocr": ["server", "mac"]}, server_port=odd.port, mac=MacStandin())
        token = h.callers.add("tester")
        got = ask(h, "POST", path, body, token)
        assert got["status"] == 200 and words in got["body"], (path, got["status"], got["body"][:200])


def this_macs_own_failure_hands_the_call_on():
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin(fail={"asr": RuntimeError("died")}))
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert got["status"] == 200 and b"hello from box two" in got["body"], (got["status"], got["body"][:200])


def a_missing_voice_on_this_mac_is_the_callers_to_sort_out():
    class VoiceMissing(Exception):
        pass

    p = server()
    h = hub({"tts": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin(fail={"tts": VoiceMissing("nobody")}))
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, token)
    assert got["status"] == 400 and b"no voice" in got["body"], (got["status"], got["body"][:200])
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["tried"] == ["mac"], "no other backend helps with the caller's mistake"


def a_reading_that_ends_before_its_first_sound_moves_on():
    """The model server's answer to a reading is a 200 whose sound never comes (the connection lost after its headers): nothing
    was handed on, so this Mac reads it. (the model server's own front door never answers 200 before the first piece: a bare
    server stands in for it here.)"""
    far = Odd("headers-only")
    h = hub({"tts": ["server", "mac"], "server_url": f"http://127.0.0.1:{far.port}"}, mac=MacStandin())
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, token)
    assert got["status"] == 200 and len(got["body"]) > 0, got["status"]
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["server", "mac"], log_lines(h)[-1:]


def a_backends_retry_after_is_honoured_at_most_ten_minutes():
    busy = Odd("busy", retry_after="86400")  # "come back tomorrow"
    h = hub({"asr": ["server"]}, server_port=busy.port)
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert got["status"] == 503
    left = json.loads(ask(h, "GET", f"{OWN}/status", token=token)["body"])["backends"]["server"]["cooling_s"]
    assert router_module.RETRY_MOST_S - 5 < left <= router_module.RETRY_MOST_S, left


class SlowVoice(MacStandin):
    """This Mac reading a long sentence: a piece every 0.05 s for 3 s, written on even after the caller has gone (the
    write to the gone caller is what fails)."""

    def speak(self, text, voice, persona, mood, on_chunk, gone, on_rate):
        on_rate(24000)
        for _ in range(60):
            on_chunk(np.full(4800, 0.1, np.float32))
            time.sleep(0.05)


def a_caller_who_left_this_macs_reading_cools_nothing():
    p = server()
    h = hub({"tts": ["mac", "server"]}, server_port=p["relay"].port, mac=SlowVoice())
    token = h.callers.add("tester")
    body = json.dumps({"input": "A long sentence.", "voice": "rose"}).encode()
    s = socket.create_connection(("127.0.0.1", h.port))
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer %s\r\n"
              b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (h.port, token.encode(), len(body)) + body)
    assert s.recv(4096), "the reading began"
    s.close()
    assert wait_for(lambda: log_lines(h), within=4)
    assert log_lines(h)[-1]["tried"] == ["mac"] and log_lines(h)[-1]["status"] == 499, log_lines(h)[-1]
    assert h.router.status()["mac"]["cooling_s"] == 0, "this Mac wasn't at fault"


def read_aloud_raw(h, token, text="Hi."):
    """A reading's HTTP answer as it comes: (status, body so far, whether the connection ended cleanly)."""
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=20)
    c.request("POST", "/v1/audio/speech", json.dumps({"input": text, "voice": "rose"}),
              {"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    r = c.getresponse()
    body, clean = b"", True
    try:
        while chunk := r.read1(65536):
            body += chunk
    except (http.client.HTTPException, OSError):
        clean = False
    c.close()
    return r.status, body, clean


def a_backend_that_breaks_off_mid_answer_rests_and_the_next_call_goes_past_it():
    p = server(tts_flags=("--speech-cut",))  # two pieces, then the engine dies
    mac = MacStandin()
    h = hub({"tts": ["server", "mac"]}, server_port=p["relay"].port, mac=mac)
    token = h.callers.add("tester")
    status, body, _ = read_aloud_raw(h, token)
    assert status == 200 and body, (status, len(body))
    assert wait_for(lambda: log_lines(h), within=3) and log_lines(h)[-1]["tried"] == ["server"], log_lines(h)[-1:]  # never spliced
    assert h.router.status()["server"]["cooling_s"] > 0, "the next call isn't sent straight back to it"
    got = ask(h, "POST", "/v1/audio/speech", {"input": "Again.", "voice": "rose"}, token)
    assert got["status"] == 200 and wait_for(lambda: log_lines(h)[-1]["tried"] == ["mac"], within=3), log_lines(h)[-1:]


def a_caller_who_left_a_reading_on_the_server_cools_nothing_and_moves_nothing_on():
    p = server(tts_flags=("--speech-chunks", "60", "--speech-gap", "0.1"))  # six seconds of sound
    mac = MacStandin()
    h = hub({"tts": ["server", "mac"]}, server_port=p["relay"].port, mac=mac)
    token = h.callers.add("tester")
    body = json.dumps({"input": "A long sentence.", "voice": "rose"}).encode()
    s = socket.create_connection(("127.0.0.1", h.port))
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer %s\r\n"
              b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (h.port, token.encode(), len(body)) + body)
    assert s.recv(4096), "the reading began"
    s.close()
    assert wait_for(lambda: log_lines(h), within=5)
    assert log_lines(h)[-1]["tried"] == ["server"] and log_lines(h)[-1]["status"] == 499, log_lines(h)[-1]
    assert h.router.status()["server"]["cooling_s"] == 0, "the model server wasn't at fault"
    assert not mac.calls, "this Mac was asked for nobody"


def streamed_dictation_failing_after_its_first_partial_ends_with_a_typed_error_and_is_never_spliced():
    p = server(asr_flags=("--asr-cut", "2"))  # two words, then the engine hangs up without its last event
    h = hub({"asr": ["server", "mac"]}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", {**AUDIO, "stream": True}, token)
    events = [json.loads(l[6:]) for l in got["body"].decode().splitlines() if l.startswith("data: {")]
    assert got["status"] == 200 and any(e.get("type") == "transcript.text.delta" for e in events), events
    assert events[-1].get("type") == "error" and events[-1]["error"]["type"] == "broken", events[-1:]
    assert b"hello from this mac" not in got["body"], "this Mac's answer was spliced into the server's"
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["server"], log_lines(h)[-1:]
    assert h.router.status()["server"]["cooling_s"] > 0


def a_backend_silent_past_the_time_limit_after_its_answer_began_ends_it_there():
    p = server(tts_flags=("--speech-gap", "4"))  # a first piece, then four seconds to the next
    h = hub({"tts": ["server", "mac"], "timeout_s": 1.0}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    t = time.monotonic()
    status, body, _ = read_aloud_raw(h, token)
    assert status == 200 and body and time.monotonic() - t < 4, (status, len(body), time.monotonic() - t)  # given up on, not waited out
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["tried"] == ["server"], log_lines(h)[-1:]
    assert h.router.status()["server"]["cooling_s"] > 0


def audio_this_mac_cant_read_goes_to_the_next_backend():
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    mp3ish = {"audio": base64.b64encode(b"ID3\x04\x00" + bytes(2000)).decode()}  # not WAV: the model server's decoder takes it
    got = ask(h, "POST", "/v1/audio/transcriptions", mp3ish, token)
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["tried"] == ["mac", "server"], (got["status"], got["body"][:200])
    assert h.router.status()["mac"]["cooling_s"] == 0, "this Mac isn't cooled for audio it can't read"


def another_programs_long_clip_goes_past_this_macs_dictation():
    from waudio.hub import backends
    p = server()
    h = hub({"asr": ["mac", "server"]}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    long_clip = {"audio": base64.b64encode(wav_clip(backends.MAC_AUDIO_MOST_S + 1, rate=8000)).decode()}
    got = ask(h, "POST", "/v1/audio/transcriptions", long_clip, token)
    assert wait_for(lambda: log_lines(h), within=2)
    assert log_lines(h)[-1]["tried"] == ["mac", "server"], (got["status"], got["body"][:200])
    assert h.router.status()["mac"]["cooling_s"] == 0, "this Mac rests for nothing"


def a_backend_that_isnt_there_is_named_plainly_never_its_address():
    silent = Odd("silent")
    cases = [  # (the model server's port, what the caller reads)
        (9, "Model server refused the connection"),  # nothing listens there
        (silent.port, "Model server didn't answer"),  # it takes the call and says nothing, as a pulled cable would
    ]
    assert cases
    for port, words in cases:
        h = hub({"asr": ["server"], "server_url": f"http://127.0.0.1:{port}", "timeout_s": 1.0})
        token = h.callers.add("tester")
        got = ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
        msg = json.loads(got["body"])["error"]["message"]
        assert got["status"] == 502 and msg.startswith(words), (port, msg)
        assert "127.0.0.1" not in msg and str(port) not in msg, msg


def with_fallback_off_a_cooling_backend_is_never_replaced():
    mac = MacStandin()
    h = hub({"asr": ["server", "mac"], "fallback": False, "server_url": "http://127.0.0.1:9"}, mac=mac)
    token = h.callers.add("tester")
    ask_ = lambda: ask(h, "POST", "/v1/audio/transcriptions", AUDIO, token)
    assert ask_()["status"] == 502  # the model server fails: the caller hears it
    again = ask_()
    assert again["status"] == 503 and int(again["headers"]["retry-after"]) > 0, again["status"]  # the model server cools down
    assert mac.calls == [], "never this Mac instead"


def streamed_dictation_failing_before_its_first_word_moves_on():
    p = server_dictation_cut()
    h = hub({"asr": ["server", "mac"]}, server_port=p["relay"].port, mac=MacStandin())
    token = h.callers.add("tester")
    got = ask(h, "POST", "/v1/audio/transcriptions", {**AUDIO, "stream": True}, token)
    events = [json.loads(l[6:]) for l in got["body"].decode().splitlines() if l.startswith("data: ")]
    assert events and events[-1]["type"] == "transcript.text.done" and events[-1]["text"] == "hello from this mac", events


LLAMA_TOO_LONG = {"code": 400, "type": "exceed_context_size_error", "n_prompt_tokens": 120000, "n_ctx": 98304,
                  "message": "request (120000 tokens) exceeds the available context size (98304 tokens), try increasing it"}
ASK = {"messages": [{"role": "user", "content": "x"}]}


def home_again_is_taken_at_once_and_a_call_is_never_sent_twice():
    """The model server with two addresses ([hub] server_away): home can't be reached -> away; home back -> its next
    health check takes home again; a call that reached home and broke there is never sent away too."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from waudio.hub.backends import ModelServer
    from waudio.hub.errors import HubError
    from modelserver_kit import free_port

    def place(port, drop=False):
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append(("GET", self.path))
                body = json.dumps({"server": {"version": "1", "host": "lab-02"}, "engines": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                seen.append(("POST", self.path))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if drop:  # took the call, then broke off without a word
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, seen

    home_port = free_port()
    away, away_seen = place(free_port())
    b = ModelServer(f"http://127.0.0.1:{home_port}", also=[f"http://localhost:{away.server_address[1]}"])
    assert b.probe()[0] and b.http.where() == "away", "home off: away"
    conn, r = b.http.open("POST", "/v1/x", b"{}", {"Content-Length": "2"})
    r.read(); conn.close()
    assert away_seen[-1] == ("POST", "/v1/x") and b.http.where() == "away"
    home, home_seen = place(home_port)
    conn, r = b.http.open("POST", "/v1/y", b"{}")  # a call keeps the address that worked, until a check says home is back
    r.read(); conn.close()
    assert away_seen[-1] == ("POST", "/v1/y") and not home_seen
    assert b.probe()[0] and b.http.where() == "home" and home_seen == [("GET", "/status")], "home back: taken at once"
    conn, r = b.http.open("POST", "/v1/z", b"{}")
    r.read(); conn.close()
    assert home_seen[-1] == ("POST", "/v1/z") and away_seen[-1] == ("POST", "/v1/y")
    home.shutdown(); home.server_close()
    conn, r = b.http.open("POST", "/v1/w", b"{}")  # home gone between checks: the call itself goes away at once
    r.read(); conn.close()
    assert away_seen[-1] == ("POST", "/v1/w") and b.http.where() == "away"
    dropping, dropped = place(home_port, drop=True)
    assert b.probe()[0] and b.http.where() == "home"
    posts = len([x for x in away_seen if x[0] == "POST"])
    try:
        b.http.open("POST", "/v1/once", b"{}", timeout=5)
        raise AssertionError("a call that broke off at home answered")
    except HubError as e:
        assert e.kind == "down", e
    assert [x for x in dropped if x[0] == "POST"] == [("POST", "/v1/once")] and len([x for x in away_seen if x[0] == "POST"]) == posts, \
        "a call that reached home is never sent away too"
    for s_ in (away, dropping):
        s_.shutdown(); s_.server_close()

def a_model_server_slow_to_answer_is_not_called_off():
    """Over a slow link an answer can take 5 s and more though the server is well."""
    from waudio.hub import backends as B
    from waudio.server import hub_api
    class Slow(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(6.3)
            out = json.dumps({"server": {"version": "1"}, "engines": {}}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        def log_message(self, *a): pass
    slow = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=slow.serve_forever, daemon=True).start()
    url, got = f"http://127.0.0.1:{slow.server_port}", {}
    try:
        both = [threading.Thread(target=lambda: got.update(probe=B.ModelServer(url).probe())),
                threading.Thread(target=lambda: got.update(page=hub_api._server_call(url, "GET", "/status")[0]))]
        for t in both: t.start()
        for t in both: t.join(20)
        assert got == {"probe": (True, True, "server 1"), "page": 200}, got
    finally:
        slow.shutdown(); slow.server_close()


try:
    timed(a_model_server_slow_to_answer_is_not_called_off)
    timed(a_backend_that_never_answers_is_given_up_on_and_the_next_answers)
    timed(busy_with_retry_after_is_passed_on_when_there_is_no_other)
    timed(an_unusable_answer_is_the_next_backends_turn)
    timed(this_macs_own_failure_hands_the_call_on)
    timed(a_missing_voice_on_this_mac_is_the_callers_to_sort_out)
    timed(a_reading_that_ends_before_its_first_sound_moves_on)
    timed(a_backends_retry_after_is_honoured_at_most_ten_minutes)
    timed(with_fallback_off_a_cooling_backend_is_never_replaced)
    timed(a_backend_that_isnt_there_is_named_plainly_never_its_address)
    timed(a_caller_who_left_this_macs_reading_cools_nothing)
    timed(audio_this_mac_cant_read_goes_to_the_next_backend)
    timed(another_programs_long_clip_goes_past_this_macs_dictation)
    timed(streamed_dictation_failing_before_its_first_word_moves_on)
    timed(a_backend_that_breaks_off_mid_answer_rests_and_the_next_call_goes_past_it)
    timed(a_caller_who_left_a_reading_on_the_server_cools_nothing_and_moves_nothing_on)
    timed(streamed_dictation_failing_after_its_first_partial_ends_with_a_typed_error_and_is_never_spliced)
    timed(a_backend_silent_past_the_time_limit_after_its_answer_began_ends_it_there)
    timed(home_again_is_taken_at_once_and_a_call_is_never_sent_twice)
finally:
    stop_all()
print("hub failure checks: ok")
