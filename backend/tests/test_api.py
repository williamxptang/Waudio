#!/usr/bin/env python3
"""Settings server + API over real HTTP, on a temporary copy of config.example.toml (yours is untouched).
No menu-bar icon, no keyboard listener, no model load. (Saving settings and the pill: test_api_settings.py; read aloud's voices: test_api_voices.py.)

  python3 backend/tests/test_api.py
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

    # history: list newest first + search, copy, delete, clear; settings validated
    a.store.add("first words"); a.store.add("second words")
    lst = json.loads(call("GET", "/api/history")[1])
    assert [e["text"] for e in lst["entries"]][:2] == ["second words", "first words"], lst
    assert json.loads(call("GET", "/api/history?q=first")[1])["total"] == 1
    first = [e for e in lst["entries"] if e["text"] == "first words"][0]["id"]
    assert all(e["again"] is False for e in lst["entries"])  # no recordings kept for these
    assert call("POST", "/api/history/again", {"id": first})[0] == 400
    import numpy as np
    a.history.append({"text": "first words", "at": "", "audio": np.zeros(16000, np.float32), "id": first})
    assert [e["again"] for e in json.loads(call("GET", "/api/history?q=first")[1])["entries"]] == [True]
    asked = []; a.again = asked.append
    assert call("POST", "/api/history/again", {"id": first})[0] == 200 and asked[0]["id"] == first
    assert call("POST", "/api/history/delete", {"id": first})[0] == 200
    assert call("POST", "/api/history/delete", {"id": first})[0] == 400
    assert json.loads(call("GET", "/api/state")[1])["history"]["count"] == a.store.count()
    assert json.loads(call("POST", "/api/history/clear", {})[1])["deleted"] >= 1 and a.store.count() == 0
    assert setting("history", "keep_days", 30)[0] == 200 and setting("history", "keep_days", 12)[0] == 400
    assert setting("history", "keep", False)[1]["settings"]["history"]["keep"] is False
    assert setting("history", "keep", "false")[0] == 400
    setting("history", "keep", True)
    # kept recordings: the setting, the .wav for Play, Transcribe again from disk, what I said
    assert setting("history", "keep_audio", True)[1]["settings"]["history"]["keep_audio"] is True
    assert "keep_audio = true" in tmp.read_text() and setting("history", "keep_audio", "yes")[0] == 400
    kept = a.store.add("kept words", None, None, 1.0, np.full(16000, 0.1, np.float32))["id"]
    assert [e["audio"] for e in json.loads(call("GET", "/api/history?q=kept")[1])["entries"]] == [True]
    with LOCAL(urllib.request.Request(f"{base}/api/history/audio?id={kept}", headers=H)) as r:
        assert r.headers["Content-Type"] == "audio/wav" and r.read()[:4] == b"RIFF"
    assert call("GET", "/api/history/audio?id=nope")[0] == 400
    assert call("GET", f"/api/history/audio?id={kept}", headers={})[0] == 403  # the token guards recordings too
    asked.clear()
    assert all(e.get("id") != kept for e in a.history)  # not in memory: read from disk
    assert call("POST", "/api/history/again", {"id": kept})[0] == 200 and len(asked[0]["audio"]) == 16000
    assert call("POST", "/api/history/said", {"id": kept, "text": "kept words, really"})[0] == 200
    assert a.store.get(kept)["said"] == "kept words, really"
    assert call("POST", "/api/history/said", {"id": "nope", "text": "x"})[0] == 400
    setting("history", "keep_audio", False)
    assert call("POST", "/api/pill/preview", {})[0] == 200
    # a Settings slider being dragged: the pill is shown at the size / transparency tried, nothing saved;
    # let go ({done}): it goes. Out of range, or anything else to try: refused
    shown, real_hud, real_style = [], A.osd.hud, A.osd.pill_style
    A.osd.hud = lambda state, detail="": shown.append(("hud", state))
    A.osd.pill_style = lambda pill, theme: shown.append(("style", dict(pill)))
    before, saved = dict(a.cfg["pill"]), tmp.read_text()
    for key, value in (("scale", 1.6), ("opacity", 0.4), ("opacity", 0.1)):
        shown.clear()
        assert call("POST", "/api/pill/preview", {key: value})[0] == 200
        assert [k for k, _ in shown] == ["style", "hud"] and shown[0][1][key] == value and shown[1][1] == "sizing", shown
        assert shown[0][1]["stop_key"] == a.shortcut_label(), shown
    assert a.cfg["pill"] == before and tmp.read_text() == saved, "a tried size was saved"
    # let go (saved or not, or where it started): the saved settings go back to the pill, then it hides
    shown.clear(); assert call("POST", "/api/pill/preview", {"done": True, "drag": "one"})[0] == 200
    assert [k for k, _ in shown] == ["style", "hud"] and shown[0][1]["scale"] == before["scale"] and shown[1][1] == "sizing_done", shown
    # a try of a drag already let go (requests cross) is dropped; the next drag shows at once, however it is numbered
    shown.clear(); assert call("POST", "/api/pill/preview", {"scale": 1.7, "drag": "one"})[0] == 200 and shown == [], shown
    assert call("POST", "/api/pill/preview", {"scale": 1.7, "drag": "two"})[0] == 200 and ("hud", "sizing") in shown, shown
    # not while the pill shows a dictation or a reading
    class Busy:
        active = True
    for part in ("recorder", "reader"):
        real = getattr(a, part); setattr(a, part, Busy())
        shown.clear(); assert call("POST", "/api/pill/preview", {"scale": 1.2, "drag": "three"})[0] == 200 and shown == [], (part, shown)
        setattr(a, part, real)
    for bad in ({"scale": 2.5}, {"scale": 0.5}, {"opacity": 0.05}, {"scale": True}, {"position": "fixed"}):
        assert call("POST", "/api/pill/preview", bad)[0] == 400, bad
    A.osd.hud, A.osd.pill_style = real_hud, real_style
    # Permissions → Browsers: Safari (from the host; not known without one) and each Chromium browser
    b = json.loads(call("GET", "/api/state")[1])["browsers"]
    assert b["safari"] is None and isinstance(b["chromium"], list), b
    assert all({"key", "name", "installed", "helper", "extension"} <= set(row) for row in b["chromium"]), b
    code, body = call("POST", "/api/browsers/setup", {"browser": "netscape"})
    assert code == 400 and b"netscape" in body, body
    code, body = call("POST", "/api/browsers/safari", {})
    assert code == 400 and b"only from the app" in body, body  # Safari answers only the app that contains it
    r = setting("text", "replace", [["chat gpt", "ChatGPT"], ["", "x"], ["阿里", "Ali"]])[1]
    assert r["settings"]["text"]["replace"] == [["chat gpt", "ChatGPT"], ["阿里", "Ali"]]
    assert 'replace = [["chat gpt", "ChatGPT"], ["阿里", "Ali"]]' in tmp.read_text()
    assert setting("text", "replace", ["oops"])[0] == 400
    assert setting("text", "numbers", True)[1]["settings"]["text"]["numbers"] is True
    assert a.engine.text_cfg["numbers"] is True  # the engine sees the change at once
    assert setting("audio", "others", "pause")[0] == 200 and a.others() == "pause"
    assert setting("audio", "others", "loud")[0] == 400
    code, r = setting("engine", "model", str(asr / "Qwen3-ASR-0.6B" / "Qwen3-ASR-0.6B-original"))
    assert code == 400 and "(pt)" in r["error"]
    assert setting("shortcut", "mode", "hold")[0] == 200
    assert setting("shortcut", "keys", "caps_lock")[0] == 400  # can't hold Caps Lock
    assert setting("shortcut", "mode", "toggle")[0] == 200
    code, r = setting("shortcut", "keys", "caps_lock")
    assert code == 200 and r["shortcut_warnings"] == ["Also used for Claude desktop's voice shortcut"]

    code, body = call("POST", "/api/shortcut/check", {"keys": "double:alt_r", "mode": "toggle"})
    assert json.loads(body)["label"] == "Right Option ×2"
    names = [m["name"] for m in json.loads(call("GET", "/api/models")[1])["models"]]
    assert "Qwen3-ASR-0.6B-mlx-int8" in names
    # the OCR models folder: a setting like the others; its scan lists what is in it
    ocr_dir = Path(tempfile.mkdtemp())
    (ocr_dir / "det").mkdir()
    (ocr_dir / "det" / "inference.yml").write_text("Global:\n  model_name: PP-OCRv5_mobile_det\n")
    (ocr_dir / "det" / "inference.onnx").write_bytes(b"\0" * 1000)
    assert setting("ocr", "models_dir", str(ocr_dir / "nowhere"))[0] == 400
    assert setting("ocr", "models_dir", str(ocr_dir))[0] == 200 and f'models_dir = "{ocr_dir}"' in tmp.read_text()
    r = json.loads(call("GET", "/api/ocr/models")[1])
    assert r["dir"] == str(ocr_dir) and [(m["name"], m["role"]) for m in r["models"]] == [("det", "text finder")], r
    assert r["found"] is True
    ocr_dir.rename(ocr_dir.with_name(ocr_dir.name + "-moved"))  # the folder goes (moved, a drive unplugged)
    r = json.loads(call("GET", "/api/ocr/models")[1])
    assert r["found"] is False and r["models"] == [], r  # said, not shown as an empty folder
    a.cfg["ocr"]["models_dir"] = ""  # emptied by hand in config.toml: the default folder, not the working folder
    assert json.loads(call("GET", "/api/ocr/models")[1])["dir"] == ocr.DEFAULT_DIR
    assert call("POST", "/api/nope", {})[0] == 404

    # sounds: any macOS system sound, volume 0.1–1.0
    assert "Tink" in s["sounds"] and "Pop" in s["sounds"]
    assert setting("audio", "start_sound", "Glass")[1]["settings"]["audio"]["start_sound"] == "Glass"
    assert setting("audio", "stop_sound", "NoSuchSound")[0] == 400
    assert setting("audio", "volume", 0.3)[0] == 200 and setting("audio", "volume", 5)[0] == 400
    assert setting("audio", "start_silence", 0.25)[1]["settings"]["audio"]["start_silence"] == 0.25
    assert setting("audio", "warn_s", 15)[1]["settings"]["audio"]["warn_s"] == 15
    assert setting("audio", "warn_s", 0)[1]["settings"]["audio"]["warn_s"] == 0          # off
    assert setting("audio", "warn_s", 61)[0] == 400 and setting("audio", "warn_s", -1)[0] == 400
    assert setting("audio", "start_silence", 0)[0] == 200 and setting("audio", "start_silence", 1.5)[0] == 400
    assert setting("audio", "start_silence", "x")[0] == 400 and setting("audio", "start_silence", 0.5)[0] == 200
    assert "start_silence = 0.5" in tmp.read_text()
    assert call("POST", "/api/sound/preview", {"name": "../../etc/passwd"})[0] == 400

    # developer log: only while developer mode is on; never returns host control lines
    assert setting("ui", "developer", True)[0] == 200
    code, body = call("GET", "/api/logs")
    r = json.loads(body)
    assert code == 200 and set(r["offsets"]) == {"backend", "app"} and r["summary"]["port"] == a.server.port
    assert not any(l["text"].startswith("WAUDIO_") for l in r["lines"])
    code, body = call("GET", "/api/logs?" + "&".join(f"{k}={v}" for k, v in r["offsets"].items()))
    assert code == 200
    assert setting("ui", "developer", False)[0] == 200
    assert call("GET", "/api/logs")[0] == 400
    print(f"api checks: ok ({tmp} used, real config untouched)")
    a.server.stop()


if __name__ == "__main__":
    main()
