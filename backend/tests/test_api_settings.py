#!/usr/bin/env python3
"""Settings server + API over real HTTP, on a temporary copy of config.example.toml (yours is untouched): saving
settings (valid ones to the file, invalid ones refused with why), the speech gate, the pill's settings and text clean-up
(where the pill sits and placing mode: test_api_pill.py). No menu-bar icon, no keyboard listener, no model load. (The rest of the API: test_api.py.)

  python3 backend/tests/test_api_settings.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import re, json, shutil, sys, tempfile, threading, urllib.error, urllib.request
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

    # settings: valid ones save to the file, invalid ones explain why
    assert setting("shortcut", "keys", "cmd+shift+space")[1]["settings"]["shortcut"]["keys"] == "shift+cmd+space"
    assert 'keys = "shift+cmd+space"' in tmp.read_text()
    code, r = setting("shortcut", "keys", "d")
    assert code == 400 and "modifier" in r["error"]
    assert setting("engine", "script", "s2hk")[0] == 200
    assert setting("engine", "language", "Klingon")[0] == 400
    assert setting("engine", "hotwords", "Qwen, MLX，旺角")[1]["settings"]["engine"]["hotwords"] == ["Qwen", "MLX", "旺角"]
    assert setting("engine", "backend", "x")[0] == 400
    breeze_dir = Path(tempfile.mkdtemp()); (breeze_dir / "config.json").write_text('{"model_type": "breeze_tts"}')
    other_dir = Path(tempfile.mkdtemp()); (other_dir / "config.json").write_text('{"model_type": "whisper"}')
    before = a.cfg["read"]["model"]
    assert setting("read", "model", str(breeze_dir))[0] == 200 and a.cfg["read"]["model"] == str(breeze_dir)
    assert setting("read", "model", str(other_dir))[0] == 400 and a.cfg["read"]["model"] == str(breeze_dir)
    a.cfg["read"]["model"] = before
    for section, key in (("engine", "follow_keyboard"), ("engine", "mix_languages"), ("read", "same_take"),
                         ("dictation", "trim_pauses"), ("dictation", "pause_by_speech"),
                         ("ui", "hide_unusable")):  # switches: anything truthy is stored as a real bool
        assert setting(section, key, 1)[1]["settings"][section][key] is True
        assert setting(section, key, 0)[1]["settings"][section][key] is False

    # memory for models: a whole number of per cent in range; the old idle timers are no settings any more
    for good in (10, 75, 45.0):
        code, r = setting("memory", "limit_percent", good)
        assert code == 200 and r["settings"]["memory"]["limit_percent"] == int(good), (good, r)
    assert "limit_percent = 45" in tmp.read_text() and r["memory"]["limit"] == round(r["memory"]["total"] * 0.45), r["memory"]
    assert set(r["memory"]) == {"total", "limit", "used", "free"}, r["memory"]
    for bad in (9, 76, 50.5, True, False, "60", None):
        assert setting("memory", "limit_percent", bad)[0] == 400, bad
    assert setting("memory", "load_at_start", 0)[1]["settings"]["memory"]["load_at_start"] is False
    old = {"engine": "load_at_start = false\nunload_after_minutes = 15\n", "read": "unload_after_minutes = 5\n"}
    text = tmp.read_text()  # an older config still has them: refused all the same
    for section, lines in old.items():
        text, n = re.subn(rf"(?m)^(\[{section}\].*\n)", lambda m: m[1] + lines, text)
        assert n == 1, section
    tmp.write_text(text)
    for section, key in (("engine", "load_at_start"), ("engine", "unload_after_minutes"), ("read", "unload_after_minutes")):
        assert setting(section, key, 1)[0] == 400, (section, key)

    # the speech gate (Developer): quietest speech and least speech, in range only
    assert setting("audio", "speech_floor_db", -45)[1]["settings"]["audio"]["speech_floor_db"] == -45 and a.speech_gate() == (-45, 0.25)
    assert setting("audio", "speech_floor_db", -20)[0] == 400 and setting("audio", "speech_floor_db", -80)[0] == 400
    assert setting("audio", "min_speech_s", 0.5)[0] == 200 and a.speech_gate() == (-45, 0.5)
    assert setting("audio", "min_speech_s", 0)[0] == 400 and setting("audio", "min_speech_s", 2)[0] == 400
    assert setting("audio", "vad", False)[1]["settings"]["audio"]["vad"] is False
    assert setting("audio", "vad", True)[1]["settings"]["audio"]["vad"] is True
    # pill, text clean-up
    assert setting("pill", "opacity", 0.8)[1]["settings"]["pill"]["opacity"] == 0.8 and "opacity = 0.8" in tmp.read_text()
    for edge in (0.1, 1.0):  # transparency from none to 90 %
        assert setting("pill", "opacity", edge)[0] == 200, edge
    for bad in (0.05, 1.1):
        assert setting("pill", "opacity", bad)[0] == 400, bad
    assert setting("pill", "scale", 1.35)[1]["settings"]["pill"]["scale"] == 1.35 and "scale = 1.35" in tmp.read_text()
    for edge in (0.8, 1.8):
        assert setting("pill", "scale", edge)[0] == 200, edge
    for bad in (0.79, 1.81, True, "large"):
        assert setting("pill", "scale", bad)[0] == 400, bad
    assert setting("pill", "enabled", False)[1]["settings"]["pill"]["enabled"] is False
    print(f"api settings checks: ok ({tmp} used, real config untouched)")
    a.server.stop()


if __name__ == "__main__":
    main()
