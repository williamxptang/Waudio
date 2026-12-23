#!/usr/bin/env python3
"""Speech through the model server's front door (backend/waudio/modelserver/speech.py, front.py), with stand-in engines
(standin_engine.py) shaped like llama-server for dictation and breeze-server for read-aloud: dictation sends the Mac's
prompt (context, forced language, prefix), a token budget from the audio's length, greedy without a prompt cache, and a
grammar for strict English; it answers the cleaned text, the language and the raw answer; a repeating answer is cut
and trimmed; a capped one says so; partial text streams; Waudio's JSON with base64 audio works too, and a call without
audio is refused. Read-aloud bakes a persona once (guidance 4, seed 1234, the voice's accent first; a Chinese piece in
Mandarin) and reads the baked voice at guidance 1 with the Mac's sampling; a mood line tells the reading pass too; a
voice without a persona is saved plain; the sound streams as 16-bit 24 kHz (or WAV); an unknown voice is 404 with the
list; read-aloud refused for memory is 503 with the reason at once; a caller that hangs up ends the engine's call, reading or
dictating (even without streaming, where nothing is written until the end).

  python3 backend/tests/test_modelserver_speech.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import base64, http.client, json, os, socket, threading, time
from modelserver_kit import made, timed, wait_for
from speech_kit import ask, calls, dictate, server, servers, speak, wav_clip
from waudio.engine import breeze
from waudio.engine.asr_text import parse, prompt
from waudio.engine.safeguards import find_loop, token_budget
from waudio.modelserver import speech

def dictation_sends_the_macs_prompt_and_rules():
    d = server()
    cases = [  # (form fields, prompt it must send, grammar or not)
        ({}, prompt("", None, ""), False),
        ({"language": "en", "prompt": "Rosewood, the model server"}, prompt("Rosewood, the model server", "English", ""), False),
        ({"language": "English", "prefix": "hello", "strict": "true"}, prompt("", "English", "hello"), True),
        ({"language": "zh", "strict": "true"}, prompt("", "Chinese", ""), False),  # no rule for Chinese
    ]
    assert cases
    for fields, want, grammar in cases:
        st, h, body = dictate(d["port"], wav_clip(2.0), **fields)
        assert st == 200, (fields, body)
        sent = json.loads(calls(d, "/completion")[-1]["body"])
        assert sent["prompt"]["prompt_string"] == want, (fields, sent["prompt"]["prompt_string"])
        assert sent["n_predict"] == token_budget(2.0) and sent["temperature"] == 0 and sent["cache_prompt"] is False
        assert sent["stream"] is True and len(sent["prompt"]["multimodal_data"]) == 1
        assert ("grammar" in sent) == grammar, sent.get("grammar")
        if grammar:  # any character but the Chinese and full-width ones
            assert sent["grammar"].startswith("root ::= [^") and "\\u3400-\\u9fff" in sent["grammar"], sent["grammar"]
    forced = json.loads(calls(d, "/completion")[-3]["body"])["prompt"]["prompt_string"]  # the "en" case, spelled out
    assert forced == ("<|im_start|>system\nRosewood, the model server<|im_end|>\n<|im_start|>user\n<__media__><|im_end|>\n"
                      "<|im_start|>assistant\nlanguage English<asr_text>"), forced
    out = json.loads(dictate(d["port"], wav_clip(1.0))[2])
    assert out["text"] == "hello there" and out["language"] == "English" and out["raw"].startswith("language English")


def a_repeating_answer_is_cut_and_trimmed():
    d = server("language English<asr_text>" + "no " * 120 + "end", flags=("--asr-gap", "0.005"))
    st, h, body = dictate(d["port"], wav_clip(20.0))
    out = json.loads(body)
    assert st == 200 and out["looped"] and not out["capped"], out
    assert out["tokens"] < 60, out  # stopped early
    said = parse(out["raw"])[1]  # the answer as written, and the repeat cut as the Mac's engine cuts it
    assert find_loop(said) is not None and out["text"] == said[:find_loop(said)], out
    assert wait_for(lambda: [c for c in calls(d) if c.get("event") == "caller gone"], within=2), "the engine stopped too"


def a_capped_answer_says_so():
    d = server("language English<asr_text>one two three four five six seven")
    out = json.loads(dictate(d["port"], wav_clip(1.0), max_tokens="3")[2])
    assert out["capped"] and not out["looped"] and out["tokens"] == 3, out


def partial_text_streams_as_it_comes():
    d = server("language English<asr_text>" + " ".join(f"w{i}" for i in range(30)), flags=("--asr-gap", "0.02"))
    body, ctype = speech.multipart({"stream": "true"}, [("file", "clip.wav", wav_clip(3.0), "audio/wav")])
    c = http.client.HTTPConnection("127.0.0.1", d["port"], timeout=20)
    c.request("POST", "/v1/audio/transcriptions", body=body, headers={"Content-Type": ctype})
    r = c.getresponse()
    events = [json.loads(l[6:]) for l in r.read().decode().splitlines() if l.startswith("data: ")]
    c.close()
    deltas = [e for e in events if e["type"] == "transcript.text.delta"]
    assert len(deltas) >= 3 and events[-1]["type"] == "transcript.text.done", events[:3]
    assert "".join(e["delta"] for e in deltas) in events[-1]["text"], (deltas, events[-1])


def waudios_json_works_and_a_call_without_audio_is_refused():
    d = server()
    cases = [  # (body, status)
        (json.dumps({"audio": base64.b64encode(wav_clip(1.0)).decode(), "language": "en"}), 200),
        (json.dumps({"language": "en"}), 400),
        (json.dumps({"audio": "not base64!"}), 400),
        ("not json", 400),
    ]
    assert cases
    for body, status in cases:
        st, h, answer = ask(d["port"], "/v1/audio/transcriptions", body.encode())
        assert st == status, (body[:40], st, answer)
    st, h, answer = ask(d["port"], "/v1/audio/transcriptions",
                        json.dumps({"audio": base64.b64encode(b"not a wav").decode()}).encode())
    assert st == 200, answer  # audio that isn't a WAV is taken (its budget: test_modelserver_speech_limits.py)


def read_aloud_bakes_a_persona_once_and_reads_it_as_the_mac():
    d = server()
    persona = "Speak calmly, warmly."
    st, h, sound = speak(d["port"], input="Good evening, everyone.", voice="rose", persona=persona)
    assert st == 200 and h["x-sample-rate"] == "24000" and len(sound) == 4 * 4800 * 2, (st, h, len(sound))
    bake, save, read = calls(d, "/v1/audio/speech")[0], calls(d, "/v1/voices")[0], calls(d, "/v1/audio/speech")[1]
    direction = "Speak with a standard British English accent. " + persona  # the voice's accent before the persona
    assert bake["fields"]["instruction"] == direction and bake["fields"]["cfg_scale"] == "4.0", bake
    assert bake["fields"]["seed"] == "1234" and bake["fields"]["text"] == "I am Rose, and these are my words."
    assert bake["files"]["ref_audio"] > 0 and save["fields"]["name"] == read["fields"]["voice_id"], (save, read)
    assert read["fields"]["cfg_scale"] == "1.0" and "instruction" not in read["fields"], read
    assert {k: read["fields"][k] for k in ("temperature", "top_k", "top_p", "seed")} == \
        {"temperature": "0.9", "top_k": "50", "top_p": "1.0", "seed": "1234"}, read
    assert speak(d["port"], input="Again.", voice="rose", persona=persona)[0] == 200
    assert len(calls(d, "/v1/voices")) == 1 and len(calls(d, "/v1/audio/speech")) == 3, "baked once, then reused"


def a_mood_a_language_and_no_persona_read_as_on_the_mac():
    d = server()
    persona = "Speak with a soft Old English lilt, gently."
    cases = [  # (body, instruction on the reading pass, guidance on it, a bake first)
        ({"input": "Hello.", "voice": "tom"}, None, "1.0", False),
        ({"input": "Hello.", "voice": "rose", "persona": persona, "mood": True},
         "Speak with a standard British English accent. " + persona, str(breeze.MOOD_CFG), True),
        ({"input": "你好，今天天气很好。", "voice": "rose", "persona": persona}, None, "1.0", True),
    ]
    assert cases
    for body, instruction, cfg, baked in cases:
        before = len(calls(d, "/v1/audio/speech"))
        st, h, sound = speak(d["port"], **body)
        assert st == 200, (body, sound)
        new = calls(d, "/v1/audio/speech")[before:]
        read = new[-1]
        assert read["fields"].get("instruction") == instruction and read["fields"]["cfg_scale"] == cfg, read
        assert (len(new) == 2) == baked, (body, new)
        if body["input"].startswith("你好"):  # a Chinese piece: Mandarin, the persona without its accent
            assert new[0]["fields"]["instruction"] == "Speak standard Mandarin Chinese. Speak gently.", new[0]


def sound_comes_as_pcm_or_wav():
    d = server()
    st, h, sound = speak(d["port"], input="Hi.", voice="tom", response_format="wav")
    assert st == 200 and h["content-type"] == "audio/wav" and sound[:4] == b"RIFF" and sound[36:40] == b"data", sound[:44]
    assert sound[4:8] == sound[40:44] == b"\xff\xff\xff\xff", sound[:44]  # sizes unknown while streaming
    assert speak(d["port"], input="Hi.", voice="tom", response_format="mp3")[0] == 400


def an_unknown_voice_is_404_with_the_list():
    d = server()
    st, h, body = speak(d["port"], input="Hi.", voice="nobody")
    assert st == 404 and "rose" in json.loads(body)["error"]["message"], body
    c = http.client.HTTPConnection("127.0.0.1", d["port"], timeout=5)
    c.request("GET", "/v1/audio/voices")
    assert json.loads(c.getresponse().read())["voices"] == ["rose", "tom"]
    c.close()


def read_aloud_refused_for_memory_says_why_at_once():
    d = server(gpu_free=2000)  # the LLM holds the GPU
    t = time.monotonic()
    st, h, body = speak(d["port"], input="Hi.", voice="tom")
    message = json.loads(body)["error"]["message"]
    assert st == 503 and "GPU" in message and int(h["retry-after"]) >= 1, (st, message)
    assert time.monotonic() - t < 2


def a_caller_that_hangs_up_ends_the_reading():
    d = server(speech_flags=("--speech-chunks", "20", "--speech-gap", "0.1"))
    speak(d["port"], input="Warm up.", voice="tom")  # the voice is saved: the next call goes straight to reading
    s = socket.create_connection(("127.0.0.1", d["port"]))
    body = json.dumps({"input": "A long reading.", "voice": "tom"}).encode()
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    s.recv(1)
    time.sleep(0.3)
    s.close()
    assert wait_for(lambda: [c for c in calls(d) if c.get("event") == "caller gone"], within=2), calls(d)[-2:]


def a_caller_that_hangs_up_ends_the_dictation():
    """Without streaming nothing is written until the answer is whole: the hang-up still reaches the engine at once."""
    d = server("language English<asr_text>" + " ".join(f"w{i}" for i in range(300)), flags=("--asr-gap", "0.05"))
    body, ctype = speech.multipart({}, [("file", "clip.wav", wav_clip(30.0), "audio/wav")])
    s = socket.create_connection(("127.0.0.1", d["port"]))
    s.sendall(b"POST /v1/audio/transcriptions HTTP/1.1\r\nHost: x\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n"
              % (ctype.encode(), len(body)) + body)
    time.sleep(0.5)  # the engine is writing its answer (15 s of it)
    left = time.time()
    s.close()
    assert wait_for(lambda: [c for c in calls(d) if c.get("event") == "caller gone"], within=3), calls(d)[-2:]
    gone = [c for c in calls(d) if c.get("event") == "caller gone"][-1]["at"]
    assert gone - left < 1.0, gone - left


def an_earlier_answer_is_fed_back_as_the_mac_feeds_it():
    """The Mac's live dictation passes its last raw answer as prefix: with the language now forced the prompt has one
    tag (the prefix's own is dropped); with auto-detect an untagged prefix is dropped (the model writes its own tag)."""
    d = server()
    cases = [  # (form fields, the prompt's answer part)
        ({"language": "en", "prefix": "language English<asr_text>Hello"}, "<|im_start|>assistant\nlanguage English<asr_text>Hello"),
        ({"prefix": "Hello"}, "<|im_start|>assistant\n"),
        ({"prefix": "language English<asr_text>Hello"}, "<|im_start|>assistant\nlanguage English<asr_text>Hello"),
    ]
    assert cases
    for fields, ending in cases:
        st, h, body = dictate(d["port"], wav_clip(1.0), **fields)
        assert st == 200, body
        sent = json.loads(calls(d, "/completion")[-1]["body"])["prompt"]["prompt_string"]
        assert sent.endswith(ending) and sent.count("<asr_text>") == ending.count("<asr_text>"), (fields, sent)


def a_bad_value_is_refused_plainly_before_any_engine_starts():
    d = server()
    cases = [  # (path, body)
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "max_tokens": "abc"}),
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "max_tokens": -1}),
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "max_tokens": 99999}),
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "language": 5}),
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "strict": "maybe"}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": "tom", "seed": "x"}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": "tom", "mood": "sometimes"}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": "tom", "persona": "p" * 1001}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": 5}),
        ("/v1/audio/speech", {"input": "Hi.", "voice": "tom", "seed": 1e999}),  # JSON's infinity
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "max_tokens": 3.7}),
        ("/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(1.0)).decode(), "language": "xx"}),
        ("/v1/audio/speech", {"input": "x" * 601, "voice": "tom"}),  # a piece too long (the rule: _speech_limits.py)
    ]
    assert cases
    for path, body in cases:
        st, h, answer = ask(d["port"], path, json.dumps(body).encode())
        assert st == 400 and json.loads(answer)["error"]["message"], (body, st, answer[:200])
    form, form_type = speech.multipart({"language": "en"}, [("file", "clip.wav", wav_clip(1.0), "audio/wav")])
    odd_charset = form.replace(b'name="language"', b'name="language"\r\nContent-Type: text/plain; charset=bogus')
    unreadable = [  # (body, content type, what the refusal names): requests that can't even be read
        (b"[" * 200000, "application/json", "can't be read"),
        (odd_charset, form_type, "'language'"),  # the field it couldn't read
    ]
    for body, ctype, named in unreadable:
        st, h, answer = ask(d["port"], "/v1/audio/transcriptions", body, ctype)
        assert st == 400 and named in json.loads(answer)["error"]["message"], (body[:60], st, answer[:200])
    st, h, answer = speak(d["port"], input="Hi.", voice="nobody")
    assert st == 404
    assert d["sup"].engines["read-aloud"].state == "stopped", "read-aloud never started for a call it refused"


def a_mood_said_as_false_is_no_mood():
    d = server()
    speak(d["port"], input="Hello.", voice="rose", persona="Speak gently.", mood="false")
    assert "instruction" not in calls(d, "/v1/audio/speech")[-1]["fields"]


def an_engine_error_is_said_plainly_even_when_streaming():
    cases = [  # (stand-in flag, form fields, what the caller gets)
        (("--asr-fail",), {"stream": "true"}, "plain 400"),
        (("--asr-cut", "4"), {"stream": "true"}, "an error event"),
        (("--asr-cut", "4"), {}, "plain 502"),
    ]
    assert cases
    for flags, fields, want in cases:
        d = server("language English<asr_text>" + " ".join(f"w{i}" for i in range(20)), flags=flags, tts=False)
        body, ctype = speech.multipart(fields, [("file", "clip.wav", wav_clip(2.0), "audio/wav")])
        st, h, answer = ask(d["port"], "/v1/audio/transcriptions", body, ctype)
        if want == "plain 400":
            assert st == 400 and "too long" in json.loads(answer)["error"]["message"], (st, answer)
        elif want == "plain 502":
            assert st == 502 and "without finishing" in json.loads(answer)["error"]["message"], (st, answer)
        else:
            events = [json.loads(l[6:]) for l in answer.decode().splitlines() if l.startswith("data: ")]
            assert st == 200 and events[-1]["type"] == "error", events[-2:]


def a_bake_cut_short_by_a_hang_up_is_never_kept():
    d = server(speech_flags=("--bake-chunks", "30", "--speech-gap", "0.05", "--bake-close"))  # cut off, it looks whole
    before = set(p.name for p in d["voices"].glob("*.breeze"))
    s = socket.create_connection(("127.0.0.1", d["port"]))
    body = json.dumps({"input": "Hi.", "voice": "rose", "persona": "Speak gently."}).encode()
    s.sendall(b"POST /v1/audio/speech HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    time.sleep(0.6)  # the bake is under way (1.5 s of it)
    s.close()
    time.sleep(1.5)
    assert set(p.name for p in d["voices"].glob("*.breeze")) == before, "nothing was saved"
    speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")
    assert len(calls(d, "/v1/voices")) == 1, "the next call baked it whole"


def two_first_calls_for_one_voice_bake_it_once():
    d = server(speech_flags=("--bake-chunks", "10", "--speech-gap", "0.05"))
    results = []
    threads = [threading.Thread(target=lambda: results.append(speak(d["port"], input="Hi.", voice="rose",
                                                                    persona="Speak gently.")[0])) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert results == [200, 200] or sorted(results) == [200, 503], results  # Breeze takes one at a time
    bakes = [c for c in calls(d, "/v1/audio/speech") if c.get("files", {}).get("ref_audio")]
    assert len(bakes) == 1 and len(calls(d, "/v1/voices")) == 1, (len(bakes), calls(d, "/v1/voices"))


def sound_is_whole_samples_and_http10_gets_a_plain_body():
    d = server(speech_flags=("--odd-chunks",))
    speak(d["port"], input="Warm.", voice="tom")
    c = http.client.HTTPConnection("127.0.0.1", d["port"], timeout=10)
    c.request("POST", "/v1/audio/speech", body=json.dumps({"input": "Hi.", "voice": "tom"}).encode(),
              headers={"Content-Type": "application/json"})
    r = c.getresponse()
    sizes = []
    while True:
        chunk = r.read1(65536)
        if not chunk:
            break
        sizes.append(len(chunk))
    c.close()
    assert sizes and all(n % 2 == 0 for n in sizes), sizes
    s = socket.create_connection(("127.0.0.1", d["port"]))
    body = json.dumps({"input": "Hi.", "voice": "tom"}).encode()
    s.sendall(b"POST /v1/audio/speech HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
              % (len(body), body))
    out = b""
    while True:
        part = s.recv(65536)
        if not part:
            break
        out += part
    s.close()
    head, _, sound = out.partition(b"\r\n\r\n")
    assert b"chunked" not in head.lower() and len(sound) == sum(sizes), (head, len(sound), sum(sizes))  # all of it


def capped_is_said_as_the_mac_says_it():
    """An answer cut by its cap whose text also repeats: trimmed, and not called capped (the Mac's engine)."""
    d = server("language English<asr_text>" + "ab " * 40, flags=("--asr-gap", "0.001"))
    out = json.loads(dictate(d["port"], wav_clip(1.0), max_tokens="7")[2])
    assert out["cut"] and not out["capped"], out


def a_damaged_wav_is_still_transcribed():
    """A WAV whose header claims more than is there (wave raises a bare RuntimeError on it): transcribed with a budget
    from its length, never a dropped connection."""
    d = server()
    damaged = bytes.fromhex("52494646ec00000057415645666d74201000cd0001000100803e0000007d00000200100064617461c8000000")
    st, h, body = ask(d["port"], "/v1/audio/transcriptions",
                      json.dumps({"audio": base64.b64encode(damaged).decode()}).encode())
    assert st == 200, (st, body)  # transcribed (its budget's rule: test_modelserver_speech_limits.py)


def a_bake_that_ends_early_is_never_kept():
    d = server(speech_flags=("--bake-chunks", "1"))  # 0.2 s of sound for a 1 s clip, and no error said
    st, h, sound = speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")
    assert st == 200, sound
    saved = [c["fields"]["name"] for c in calls(d, "/v1/voices")]
    assert len(saved) == 1 and "-v" in saved[0], saved  # only the plain voice was saved, and it read
    assert calls(d, "/v1/audio/speech")[-1]["fields"]["voice_id"] == saved[0]


def a_busy_engine_is_503_with_retry_after_even_while_baking():
    d = server(speech_flags=("--bake-busy",))
    st, h, body = speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")
    assert st == 503 and int(h["retry-after"]) >= 1, (st, h, body)


def dictations_own_503_stays_a_503():
    d = server(flags=("--asr-fail", "--asr-fail-status", "503"), tts=False)
    st, h, body = dictate(d["port"], wav_clip(1.0))
    assert st == 503 and h.get("retry-after"), (st, h, body)


def a_saved_voice_the_engine_forgot_is_made_again():
    d = server(speech_flags=("--forget-saved",))
    persona = "Speak gently."
    assert speak(d["port"], input="Hi.", voice="rose", persona=persona)[0] == 200
    d["sup"].stop("read-aloud")  # a restart: its saved voices are forgotten, their files stay
    t = time.monotonic()
    st, h, sound = speak(d["port"], input="Again.", voice="rose", persona=persona)
    assert st == 200 and len(calls(d, "/v1/voices")) == 2, (st, calls(d, "/v1/voices"))
    assert time.monotonic() - t < 5, "a stopped engine is started at once (the retry gap is for failures)"


def a_lost_persona_whose_new_bake_fails_reads_in_the_plain_voice():
    d = server(speech_flags=("--forget-saved", "--short-bakes-from", "2"))  # the first bake is whole, the rest short
    assert speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")[0] == 200
    d["sup"].stop("read-aloud")  # forgets the persona's saved voice
    st, h, sound = speak(d["port"], input="Again.", voice="rose", persona="Speak gently.")
    saved = [c["fields"]["name"] for c in calls(d, "/v1/voices")]
    assert st == 200 and len(saved) == 2 and "-v" in saved[-1], (st, saved, sound[:200])
    assert calls(d, "/v1/audio/speech")[-1]["fields"]["voice_id"] == saved[-1], "read in the voice it got"


def a_changed_clip_or_persona_gets_a_new_saved_voice_and_spacing_doesnt():
    d = server()
    speak(d["port"], input="Hi.", voice="rose", persona="Speak gently.")
    speak(d["port"], input="Hi.", voice="rose", persona="  Speak   gently. ")  # the same persona, spaced
    assert len(calls(d, "/v1/voices")) == 1
    speak(d["port"], input="Hi.", voice="rose", persona="Speak brightly.")
    assert len(calls(d, "/v1/voices")) == 2
    clip = d["voices"] / "rose.wav"
    clip.write_bytes(speech.wav_bytes(b"\x00\x05" * 24000))  # re-recorded
    os.utime(clip, ns=(time.time_ns(), time.time_ns() + 10 ** 9))
    speak(d["port"], input="Hi.", voice="rose", persona="Speak brightly.")
    assert len(calls(d, "/v1/voices")) == 3


def a_stray_speech_path_is_404():
    d = server()
    for path in ("/v1/audio/translations", "/v1/audio/speech/"):
        st, h, body = ask(d["port"], path, b"{}")
        assert st == 404 and "/v1/audio/speech" in json.loads(body)["error"]["message"], (path, body)  # speech's own


try:
    timed(dictation_sends_the_macs_prompt_and_rules)
    timed(a_repeating_answer_is_cut_and_trimmed)
    timed(a_capped_answer_says_so)
    timed(partial_text_streams_as_it_comes)
    timed(waudios_json_works_and_a_call_without_audio_is_refused)
    timed(read_aloud_bakes_a_persona_once_and_reads_it_as_the_mac)
    timed(a_mood_a_language_and_no_persona_read_as_on_the_mac)
    timed(sound_comes_as_pcm_or_wav)
    timed(an_unknown_voice_is_404_with_the_list)
    timed(read_aloud_refused_for_memory_says_why_at_once)
    timed(a_caller_that_hangs_up_ends_the_reading)
    timed(a_caller_that_hangs_up_ends_the_dictation)
    timed(an_earlier_answer_is_fed_back_as_the_mac_feeds_it)
    timed(a_bad_value_is_refused_plainly_before_any_engine_starts)
    timed(a_mood_said_as_false_is_no_mood)
    timed(an_engine_error_is_said_plainly_even_when_streaming)
    timed(a_bake_cut_short_by_a_hang_up_is_never_kept)
    timed(two_first_calls_for_one_voice_bake_it_once)
    timed(sound_is_whole_samples_and_http10_gets_a_plain_body)
    timed(capped_is_said_as_the_mac_says_it)
    timed(a_damaged_wav_is_still_transcribed)
    timed(a_bake_that_ends_early_is_never_kept)
    timed(a_busy_engine_is_503_with_retry_after_even_while_baking)
    timed(dictations_own_503_stays_a_503)
    timed(a_saved_voice_the_engine_forgot_is_made_again)
    timed(a_lost_persona_whose_new_bake_fails_reads_in_the_plain_voice)
    timed(a_changed_clip_or_persona_gets_a_new_saved_voice_and_spacing_doesnt)
    timed(a_stray_speech_path_is_404)
finally:
    for stop, t in servers:
        stop.set()
    for stop, t in servers:
        t.join(20)
    for s in made:
        s.stop_all()
print("model server speech checks: ok")
