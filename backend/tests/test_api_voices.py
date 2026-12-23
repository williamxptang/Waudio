#!/usr/bin/env python3
"""Settings server + API over real HTTP, on a temporary copy of config.example.toml (yours is untouched): read
aloud's settings, voices, personas, moods and built-in voices. No menu-bar icon, no keyboard listener, no model load.
(The rest of the API: test_api.py.)

  python3 backend/tests/test_api_voices.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, shutil, sys, tempfile, threading, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio import config
from waudio.engine import ocr

tmp = Path(tempfile.mkdtemp()) / "config.toml"
shutil.copy(config.EXAMPLE, tmp)
config.PATH = tmp
from waudio import app as A  # noqa: E402  (after PATH is redirected)
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)  # never your real history
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)  # nor your real logs


# the app's own server on 127.0.0.1, never through a proxy ($HTTP_PROXY would answer 503 for it)
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def main():
    a = A.App()
    threading.Thread(target=a.worker, daemon=True).start()
    base, token = f"http://127.0.0.1:{a.server.port}", a.server.token
    H = {"X-W-Token": token, "Content-Type": "application/json"}

    def call(method, path, body=None, headers=H):
        req = urllib.request.Request(base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with LOCAL(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def setting(section, key, value):
        code, body = call("POST", "/api/settings", {"section": section, "key": key, "value": value})
        return code, json.loads(body)

    # static files, and nothing outside frontend/
    code, page = call("GET", "/", headers={})
    assert code == 200 and f"<title>{A.NAME} Settings</title>".encode() in page and b"__NAME__" not in page, (code, page[:300])  # the name filled in
    assert call("GET", "/js/main.js", headers={})[0] == 200
    for p in ("/../config.toml", "/js/../../config.toml", "/%2e%2e/config.toml"):
        assert call("GET", p, headers={})[0] == 404, p

    # the API needs the token and the right Host
    assert call("GET", "/api/state", headers={})[0] == 403
    assert call("GET", "/api/state", headers={**H, "X-W-Token": "nope"})[0] == 403
    assert call("GET", "/api/state", headers={**H, "Host": "evil.example"})[0] == 403
    # a web page's request carries its Origin: only the settings page's own one is let in (a page
    # elsewhere, or a sandboxed one with Origin "null", can't use the API even with the token)
    own = f"http://127.0.0.1:{a.server.port}"
    for origin, code in (("http://evil.example", 403), ("null", 403), (f"http://localhost:{a.server.port}", 403),
                         (own, 200), (None, 200)):  # None: not a browser (the API's own clients)
        headers = {**H, **({"Origin": origin} if origin else {})}
        assert call("GET", "/api/state", headers=headers)[0] == code, origin
    # no page or answer sends the address (with its token) on as a Referer
    for path, headers in (("/", {}), ("/api/state", H)):
        with LOCAL(urllib.request.Request(base + path, headers=headers)) as r:
            assert r.headers.get("Referrer-Policy") == "no-referrer", (path, dict(r.headers))
    # the Speech filter gets each voice's tags as the app reads them (a default voice's "D·" included)
    vd = Path(tempfile.mkdtemp()); (vd / "voices.json").write_text(json.dumps({"en-gb-rose": "D·[F][British][Rose]", "x": "Plain"}))
    before_dir, a.cfg["read"]["voices_dir"] = a.cfg["read"].get("voices_dir", ""), str(vd)
    tags = json.loads(call("GET", "/api/state")[1])["read"]["voice_tags"]
    assert tags["en-gb-rose"]["sex"] == "F" and tags["en-gb-rose"]["default"] is True and tags["x"] == {}, tags
    a.cfg["read"]["voices_dir"] = before_dir
    # the dictation models: stand-in folders (a config and a weights header saying its format), an MLX
    # build and a PyTorch original, so the checks below don't depend on real models being downloaded
    asr = Path(tempfile.mkdtemp()) / "ASR"
    for name, fmt in (("Qwen3-ASR-0.6B-mlx-int8", "mlx"), ("Qwen3-ASR-0.6B-original", "pt")):
        md = asr / "Qwen3-ASR-0.6B" / name; md.mkdir(parents=True)
        (md / "config.json").write_text(json.dumps({"model_type": "qwen3_asr", "quantization": {"bits": 8},
                                                    "support_languages": ["English", "Chinese", "Cantonese"]}))
        header = json.dumps({"__metadata__": {"format": fmt}}).encode()
        scratch.sized(md / "model.safetensors", len(header).to_bytes(8, "little") + header, 8 + len(header) + 11_000_000)
    a.cfg["engine"]["models_dir"] = str(asr)
    a.cfg["engine"]["model"] = str(asr / "Qwen3-ASR-0.6B" / "Qwen3-ASR-0.6B-mlx-int8")
    code, body = call("GET", "/api/state")
    s = json.loads(body)
    assert code == 200 and s["shortcut_label"] and s["model"]["runner"] == "mlx_audio", s["model"]

    # read aloud: its own shortcut, never the dictation one (either way round)
    assert setting("read", "keys", "ctrl+alt+r")[1]["settings"]["read"]["keys"] == "ctrl+alt+r"
    assert setting("read", "keys", a.cfg["shortcut"]["keys"])[0] == 400
    assert setting("shortcut", "keys", "ctrl+alt+r")[0] == 400
    assert setting("read", "speed", 1.25)[0] == 200 and setting("read", "speed", 3)[0] == 400
    assert setting("read", "volume", 0.5)[0] == 200 and setting("read", "volume", 0)[0] == 400
    assert setting("read", "stream_chunk_s", 0.64)[1]["settings"]["read"]["stream_chunk_s"] == 0.64
    assert setting("read", "stream_chunk_s", 1.0)[1]["settings"]["read"]["stream_chunk_s"] == 0.96  # whole frames
    assert setting("read", "stream_chunk_s", 0.1)[0] == 400 and setting("read", "stream_chunk_s", 3)[0] == 400 \
        and setting("read", "stream_chunk_s", "fast")[0] == 400
    assert setting("read", "keep_output_s", 30)[1]["settings"]["read"]["keep_output_s"] == 30 \
        and setting("read", "keep_output_s", 0)[0] == 200  # the speaker kept on after a reading; 0: off
    assert setting("read", "keep_output_s", 601)[0] == 400 and setting("read", "keep_output_s", -1)[0] == 400 \
        and setting("read", "keep_output_s", True)[0] == 400 and setting("read", "keep_output_s", "long")[0] == 400
    assert setting("read", "language", "chinese")[0] == 200 and setting("read", "language", "klingon")[0] == 400
    assert setting("read", "voice", "no-such-voice")[0] == 400
    assert setting("read", "model", "/nowhere")[0] == 400
    # a model with only built-in voices can't read in a copied voice; a persona model can
    md = Path(tempfile.mkdtemp())
    for name, kind in (("cv", "custom_voice"), ("p", "custom_voice"), ("b", "base")):
        (md / name).mkdir(); (md / name / "config.json").write_text(json.dumps({"model_type": "qwen3_tts", "tts_model_type": kind}))
    (md / "p" / A.persona.MARKER).write_text("{}")
    code, r = setting("read", "model", str(md / "cv"))
    assert code == 400 and "built-in voices" in r["error"], r
    assert setting("read", "model", str(md / "p"))[0] == 200 and json.loads(call("GET", "/api/state")[1])["read"]["persona_ok"] is True
    assert setting("read", "model", str(md / "b"))[0] == 200 and json.loads(call("GET", "/api/state")[1])["read"]["persona_ok"] is False
    # a voice preset's persona: saved as one line beside it, shown in the state, "" removes it
    vd = Path(tempfile.mkdtemp())
    (vd / "eva.wav").write_bytes(b"RIFF"); (vd / "eva.txt").write_text("words")
    assert setting("read", "voices_dir", str(vd))[0] == 200 and setting("read", "voice", "eva")[0] == 200
    persona = lambda name, text: call("POST", "/api/read/voice-persona", {"name": name, "text": text})
    assert persona("eva", "  British,\n soft.  ")[0] == 200 and (vd / "eva.persona.txt").read_text() == "British, soft.\n"
    assert json.loads(call("GET", "/api/state")[1])["read"]["persona"] == "British, soft."
    assert [n for n, *_ in json.loads(call("GET", "/api/state")[1])["read"]["persona_presets"]][:2] == ["Calm & close", "Soft & breathy"]
    # Settings lists the voices in voices.json's order, not by name
    (vd / "anna.wav").write_bytes(b"RIFF"); (vd / "anna.txt").write_text("words")
    (vd / "voices.json").write_text('{"eva": "Eva", "anna": "Anna"}')
    assert json.loads(call("GET", "/api/state")[1])["read"]["voices"] == ["eva", "anna"]
    code, body = persona("eva", "x" * 501)
    assert code == 400 and "500" in json.loads(body)["error"]
    assert persona("nobody", "soft")[0] == 400 and persona("../eva", "soft")[0] == 400
    assert persona("eva", None)[0] == 400 and persona(["eva"], "soft")[0] == 400  # never saved as "None"
    assert not (vd / "nobody.persona.txt").exists()
    assert persona("eva", "")[0] == 200 and not (vd / "eva.persona.txt").exists()
    assert json.loads(call("GET", "/api/state")[1])["read"]["persona"] == ""
    assert "read" in json.loads(call("GET", "/api/state")[1]) and "voices" in json.loads(call("GET", "/api/state")[1])["read"]
    # a voice's persona speed: saved beside it (<name>.speed.txt) with Save persona, 1.0 or no persona: no file
    persona_at = lambda name, text, speed: call("POST", "/api/read/voice-persona", {"name": name, "text": text, "speed": speed})
    state_read = lambda: json.loads(call("GET", "/api/state")[1])["read"]
    assert persona_at("eva", "Soft.", 0.9)[0] == 200 and (vd / "eva.speed.txt").read_text() == "0.9\n" and state_read()["persona_speed"] == 0.9
    for bad in (0.49, 2.01, True, "fast"):
        assert persona_at("eva", "Soft.", bad)[0] == 400, bad
    assert (vd / "eva.speed.txt").read_text() == "0.9\n"  # a refused speed changes nothing
    assert persona_at("eva", "Soft.", 1.0)[0] == 200 and not (vd / "eva.speed.txt").exists() and state_read()["persona_speed"] == 1.0
    assert persona_at("eva", "Soft.", 1.2)[0] == 200 and persona("eva", "")[0] == 200 and not (vd / "eva.speed.txt").exists()
    # Personas: personas.json written in the list's order; a variant keeps its text and has a speed of its own
    save_list = lambda what, entries: call("POST", f"/api/read/{what}", {what: entries})
    variants = [{"name": "Narrator", "text": " Calm,\n clear. ", "speed": 1.0}, {"name": "Narrator · slow", "text": "Calm, clear.", "speed": 0.85}]
    assert save_list("personas", variants)[0] == 200
    assert json.loads((vd / "personas.json").read_text()) == {"Narrator": "Calm, clear.", "Narrator · slow": {"text": "Calm, clear.", "speed": 0.85}}
    assert state_read()["persona_presets"] == [["Narrator", "Calm, clear.", 1.0], ["Narrator · slow", "Calm, clear.", 0.85]]
    # a persona suits every age: an "ages" key given for one is not written, and persona_ages says every age for each
    aged = [{"name": "Lover", "text": "Close.", "speed": 1.0, "ages": ["Old", "Adult"]}, {"name": "Any", "text": "Calm.", "speed": 1.0}]
    assert save_list("personas", aged)[0] == 200
    assert json.loads((vd / "personas.json").read_text()) == {"Lover": "Close.", "Any": "Calm."}
    assert state_read()["persona_ages"] == {"Lover": list(A.tts.AGES), "Any": list(A.tts.AGES)} and state_read()["ages"] == list(A.tts.AGES)
    save_list("personas", variants)
    # a voice's age: <name>.age.txt beside it, Adult (the default) none; shown in its tags; names with brackets ("human[Agnes]") work
    (vd / "human[Agnes].wav").write_bytes(b"RIFF"); (vd / "human[Agnes].txt").write_text("words")
    (vd / "voices.json").write_text('{"eva": "Eva", "anna": "Anna", "human[Agnes]": "[F][Yorkshire][Agnes]"}')
    age = lambda name, value: call("POST", "/api/read/voice-age", {"name": name, "age": value})
    assert age("human[Agnes]", "Old")[0] == 200 and (vd / "human[Agnes].age.txt").read_text() == "Old\n"
    assert state_read()["voice_tags"]["human[Agnes]"]["age"] == "Old"
    assert age("human[Agnes]", "Adult")[0] == 200 and not (vd / "human[Agnes].age.txt").exists()
    assert state_read()["voice_tags"]["human[Agnes]"]["age"] == "Adult"
    for name, value in (("human[Agnes]", "old"), ("human[Agnes]", "Teen"), ("human[Agnes]", None), ("nobody", "Old"), ("../eva", "Old"), (["eva"], "Old")):
        assert age(name, value)[0] == 400, (name, value)
    assert not list(vd.glob("*.age.txt"))
    assert persona("human[Agnes]", "Wry.")[0] == 200 and (vd / "human[Agnes].persona.txt").read_text() == "Wry.\n"
    assert call("POST", "/api/read/voice-text", {"name": "human[Agnes]", "text": "new words"})[0] == 200
    persona("human[Agnes]", "")
    # Moods: moods.json the same way, shown in the state with their speeds
    angry = {"name": "Angry", "text": "Angry now.", "speed": 1.08}
    assert save_list("moods", [angry, {"name": "Sad", "text": "Sad now.", "speed": 0.9}])[0] == 200
    assert list(json.loads((vd / "moods.json").read_text())) == ["Angry", "Sad"] and state_read()["moods"] == [["Angry", "Angry now.", 1.08], ["Sad", "Sad now.", 0.9]]
    # a mood's ages: kept in moods.json only when it suits fewer than every age, shown in the state; a bad list refuses
    aged = [{**angry, "ages": ["Old", "Adult"]}, {"name": "Sad", "text": "Sad now.", "speed": 0.9, "ages": list(A.tts.AGES)}, {"name": "Calm", "text": "Calm.", "speed": 1.0}]
    assert save_list("moods", aged)[0] == 200
    assert json.loads((vd / "moods.json").read_text()) == {"Angry": {"text": "Angry now.", "speed": 1.08, "ages": ["Adult", "Old"]},
                                                           "Sad": {"text": "Sad now.", "speed": 0.9}, "Calm": {"text": "Calm.", "speed": 1.0}}
    assert state_read()["mood_ages"] == {"Angry": ["Adult", "Old"], "Sad": list(A.tts.AGES), "Calm": list(A.tts.AGES)}
    for bad in ([], ["Teen"], "Adult", [1]):
        assert save_list("moods", [{**aged[0], "ages": bad}])[0] == 400, bad
    assert json.loads((vd / "moods.json").read_text())["Angry"]["ages"] == ["Adult", "Old"]  # a refused list changes nothing
    # a bad entry refuses the whole list and writes nothing
    for what, longest in (("moods", A.tts.MOOD_MAX), ("personas", A.tts.PERSONA_MAX)):
        before_file = (vd / f"{what}.json").read_text()
        for bad in ([angry, {**angry, "name": " angry "}], [{**angry, "name": ""}], [{**angry, "text": " "}],
                    [{**angry, "text": "y" * (longest + 1)}], [{**angry, "speed": 2.01}], [{**angry, "speed": 0.49}],
                    [{**angry, "speed": True}], ["Angry"], "Angry"):
            code, body = save_list(what, bad)
            assert code == 400 and json.loads(body)["error"], (what, bad)
        assert (vd / f"{what}.json").read_text() == before_file, what
        assert save_list(what, [{**angry, "text": "y" * longest, "speed": 2.0}])[0] == 200  # both ends allowed
    assert save_list("personas", [])[0] == 200 and state_read()["persona_presets"][0][0] == "Calm & close"  # none: the built-in ones
    save_list("moods", [angry, {"name": "Sad", "text": "Sad now.", "speed": 0.9}])
    # the fixed mood speed: a switch and a number in PART_SPEED
    assert setting("read", "mood_speed_fixed", 1)[1]["settings"]["read"]["mood_speed_fixed"] is True
    assert setting("read", "mood_speed", 1.234)[1]["settings"]["read"]["mood_speed"] == 1.23 and "mood_speed = 1.23" in tmp.read_text()
    for bad in (0.49, 2.01, True, "fast"):
        assert setting("read", "mood_speed", bad)[0] == 400, bad
    # ▶ Preview with a mood: the sample in the voice's persona with the mood first, at the speed a line with
    # that mood reads at (here the fixed mood speed × the persona's own); without one, the sample as before
    heard = []
    real_parts, real_read = a.reader.read_parts, a.reader.read
    a.reader.read_parts, a.reader.read = heard.append, (lambda text: heard.append(text))
    persona_at("eva", "Soft.", 1.2)
    assert call("POST", "/api/read/preview", {"mood": "Angry"})[0] == 200
    (sample, voice, how, pace), = heard[-1]
    assert (sample, voice, how) == (A.App.PREVIEW[a.cfg["read"]["language"]], None, f"Angry now. {A.tts.MOOD_LEAD} Soft.") and abs(pace - 1.2 * 1.23) < 1e-9, heard[-1]
    setting("read", "mood_speed_fixed", False)
    assert call("POST", "/api/read/preview", {"mood": "Sad"})[0] == 200 and abs(heard[-1][0][3] - 1.2 * 0.9) < 1e-9
    assert call("POST", "/api/read/preview", {})[0] == 200 and isinstance(heard[-1], str)
    assert call("POST", "/api/read/preview", {"mood": "Calm"})[0] == 400
    # a mood that doesn't suit the chosen voice's age is refused; one that does is read
    save_list("moods", [{**angry, "ages": ["Adult", "Old"]}, {"name": "Sad", "text": "Sad now.", "speed": 0.9}])
    (vd / "eva.age.txt").write_text("Young"); chosen_before, a.cfg["read"]["voice"] = a.cfg["read"].get("voice"), "eva"
    n_heard = len(heard)
    code, body = call("POST", "/api/read/preview", {"mood": "Angry"})
    assert code == 400 and "age" in json.loads(body)["error"] and len(heard) == n_heard
    assert call("POST", "/api/read/preview", {"mood": "Sad"})[0] == 200 and len(heard) == n_heard + 1
    (vd / "eva.age.txt").unlink(); a.cfg["read"]["voice"] = chosen_before
    a.reader.read_parts, a.reader.read = real_parts, real_read
    persona("eva", "")
    # built-in voices: offered by a persona model that keeps CustomVoice's parts, chosen like a preset, a persona each
    (md / "p" / "config.json").write_text(json.dumps({"model_type": "qwen3_tts", "tts_model_type": "custom_voice",
                                                      "talker_config": {"spk_id": {"ryan": 1, "serena": 2}}}))
    assert setting("read", "model", str(md / "p"))[0] == 200
    assert json.loads(call("GET", "/api/state")[1])["read"]["builtin_voices"] == []  # no CustomVoice parts in it yet
    (md / "p" / A.persona.CUSTOMVOICE).parent.mkdir(); (md / "p" / A.persona.CUSTOMVOICE).write_bytes(b"x")
    st = json.loads(call("GET", "/api/state")[1])["read"]
    assert [v for v, _ in st["builtin_voices"]] == ["builtin:serena", "builtin:ryan"] and st["voice_builtin"] is False, st
    assert setting("read", "voice", "builtin:serena")[0] == 200 and setting("read", "voice", "builtin:nobody")[0] == 400
    st = json.loads(call("GET", "/api/state")[1])["read"]
    assert st["voice_builtin"] is True and st["voice_text"] is None and st["voice_blend"] is None, st
    assert persona("builtin:serena", "Very happy.")[0] == 200 and (vd / "builtin-serena.persona.txt").read_text() == "Very happy.\n"
    assert json.loads(call("GET", "/api/state")[1])["read"]["persona"] == "Very happy."
    assert persona("builtin:nobody", "x")[0] == 400 and persona("builtin:serena", "")[0] == 200
    assert not (vd / "builtin-serena.persona.txt").exists()
    assert setting("read", "model", str(md / "b"))[0] == 200 and setting("read", "voice", "builtin:serena")[0] == 400  # Base: none
    a.cfg["read"]["voice"] = "builtin:serena"  # left over in config.toml: shown as not a usable built-in voice
    assert json.loads(call("GET", "/api/state")[1])["read"]["voice_builtin"] is False
    assert setting("read", "voice", "eva")[0] == 200
    print(f"api voice checks: ok ({tmp} used, real config untouched)")
    a.server.stop()


if __name__ == "__main__":
    main()
