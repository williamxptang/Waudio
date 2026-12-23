#!/usr/bin/env python3
"""Settings server + API over real HTTP, on a temporary copy of config.example.toml (yours is untouched): where the
pill sits (above the text, under the pointer, a fixed spot) and placing mode. No menu-bar icon, no keyboard
listener, no model load. (Saving settings: test_api_settings.py; the rest of the API: test_api.py.)

  python3 backend/tests/test_api_pill.py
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

    # where it sits: above the text, under the pointer, or a fixed spot (a share of the screen across and down)
    for where in ("pointer", "fixed", "text"):
        assert setting("pill", "position", where)[1]["settings"]["pill"]["position"] == where
    assert setting("pill", "position", "corner")[0] == 400
    assert setting("pill", "spot", [0.5, 0])[1]["settings"]["pill"]["spot"] == [0.5, 0.0] and "spot = [0.5, 0.0]" in tmp.read_text()
    for bad in ([1.2, 0], [0.5, -0.1], [0.5], "top", [0.5, "x"], [0.5, 0.5, 0.5]):
        assert setting("pill", "spot", bad)[0] == 400, bad
    # the host reports where you dragged it (placing mode); something garbled changes nothing
    from waudio.platforms.macos import _host_line as host_line
    host_line("WAUDIO_DO pill_spot 0.25 0.75\n")()
    assert a.cfg["pill"]["spot"] == [0.25, 0.75] and "spot = [0.25, 0.75]" in tmp.read_text()
    for garbled in ("WAUDIO_DO pill_spot 1.5 0\n", "WAUDIO_DO pill_spot x y\n", "WAUDIO_DO pill_spot 0.1\n",
                    "WAUDIO_DO pill_spot nan 0\n", "WAUDIO_DO pill_spot 0.1 0.2 0.3\n"):
        host_line(garbled)()
        assert a.cfg["pill"]["spot"] == [0.25, 0.75], garbled
    # placing mode: the page shows it from the state, which the host keeps true (it ends it on its own after two minutes)
    placed = []
    A.osd.pill_place = placed.append
    setting("pill", "enabled", True); setting("pill", "position", "fixed")  # placing needs both
    placing = lambda: json.loads(call("GET", "/api/state")[1])["pill_placing"]
    assert placing() is False
    assert call("POST", "/api/pill/place", {"on": True})[0] == 200 and placing() is True
    assert call("POST", "/api/pill/place", {"on": False})[0] == 200 and placing() is False and placed == [True, False]
    call("POST", "/api/pill/place", {"on": True})
    host_line("WAUDIO_DO pill_placing 0\n")()
    assert placing() is False                                   # the host ended it
    call("POST", "/api/pill/place", {"on": True})
    setting("pill", "enabled", False)
    assert placing() is False and placed[-1] is False             # switching the pill off ends it
    setting("pill", "enabled", True)
    call("POST", "/api/pill/place", {"on": True})
    setting("pill", "position", "text")
    assert placing() is False and placed[-1] is False             # so does leaving Fixed spot
    print(f"api pill checks: ok ({tmp} used, real config untouched)")
    a.server.stop()


if __name__ == "__main__":
    main()
