#!/usr/bin/env python3
"""The Waudio API's ocr command (docs/API.md): a picture's text, read through the app's own hub (its OCR route and
fallback, as the app's own Live call), with stand-ins for this Mac's page reader; what it refuses; no hub; the hub
switched off (this Mac only); and the clients wait longer for it than for other commands.

  python3 backend/tests/test_waudio_api_ocr.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import base64, json, socket, sys, tempfile, threading, time
from pathlib import Path
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "clients" / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from hub_kit import MacStandin, hub, log_lines, png, stop_all
import waudio
from waudio.hub.callers import CALL_CLASS
from waudio.server.waudio_api import ApiSocket
from waudio_client import Client


class Recording(MacStandin):
    """This Mac's page reader, noting the class each call came in at."""
    def ocr(self, image):
        self.classes = getattr(self, "classes", []) + [CALL_CLASS.get()]
        return super().ocr(image)


def api_for(h, problem=None):
    """The app's API socket over an app whose hub is h (None: no hub, for this reason)."""
    folder = Path(tempfile.mkdtemp()) / "g"  # short: a Unix socket path is at most 104 bytes
    app = SimpleNamespace(cfg={"read": {"voices_dir": "", "voice": ""}}, hub=h, hub_problem=problem)
    api = ApiSocket(app, folder)
    api.start()
    return api, Client(str(folder / "waudio.sock"))


PICTURE = png()


def a_picture_is_read_through_the_hub_as_the_apps_own_live_call():
    mac = Recording()
    h = hub(mac=mac)
    api, client = api_for(h)
    try:
        out = client.ocr(PICTURE)
        assert out == {"ok": True, "text": "read on this mac", "backend": "mac"}, out
        assert [c[0] for c in mac.calls] == ["ocr"] and mac.classes == ["live"], (mac.calls, getattr(mac, "classes", None))
        line = log_lines(h)[-1]
        assert line["caller"] == waudio.NAME.lower() and line["service"] == "ocr" and line["backend"] == "mac" \
            and line["status"] == 200, line
        assert "read on this mac" not in json.dumps(log_lines(h)), "the picture's text was logged"
    finally:
        api.close()


def what_isnt_a_picture_is_refused_before_the_hub():
    mac = Recording()
    api, client = api_for(hub(mac=mac))
    try:
        cases = [({"cmd": "ocr"}, "no picture"), ({"cmd": "ocr", "image": "not base64!"}, "no picture"),
                 ({"cmd": "ocr", "image": base64.b64encode(b"GIF89a....").decode()}, "not a PNG or JPEG"),
                 ({"cmd": "ocr", "image": "A" * 16_000_100}, "picture too large")]
        assert cases
        for req, error in cases:
            assert client.call(req) == {"ok": False, "error": error}, (req.get("image", "")[:20], client.call(req))
        assert mac.calls == [], mac.calls
    finally:
        api.close()


def a_failing_reader_says_why():
    api, client = api_for(hub(mac=MacStandin(fail={"ocr": RuntimeError("no model")}), table={"fallback": False}))
    try:
        out = client.ocr(PICTURE)
        assert out["ok"] is False and out["error"].startswith("couldn't read the picture: "), out
    finally:
        api.close()


def no_hub_no_reading():
    api, client = api_for(None, problem="The hub's settings have a mistake: port")
    try:
        assert client.ocr(PICTURE) == {"ok": False, "error": "The hub's settings have a mistake: port"}
    finally:
        api.close()


def the_hub_switched_off_reads_on_this_mac_only():
    mac = Recording()
    h = hub(mac=mac, table={"on": False, "ocr": ["server", "mac"], "server_url": "http://127.0.0.1:9"})
    api, client = api_for(h)
    try:
        out = client.ocr(PICTURE)
        assert out == {"ok": True, "text": "read on this mac", "backend": "mac"}, out
        line = log_lines(h)[-1]
        assert "server" not in line["tried"] and line["backend"] == "mac", line  # never tried the route's first backend
    finally:
        api.close()


def the_clients_wait_longer_for_a_picture():
    """An app that takes 2 s to answer: the Python client (1 s for other commands) still has the ocr answer."""
    folder = Path(tempfile.mkdtemp())
    path = str(folder / "slow.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(4)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    data += conn.recv(65536)
                time.sleep(2)
                try:
                    conn.sendall(json.dumps({"ok": True, "cmd": json.loads(data)["cmd"]}).encode() + b"\n")
                except OSError:
                    pass  # the client gave up waiting
    threading.Thread(target=serve, daemon=True).start()
    try:
        quick = Client(path, timeout=1)
        assert quick.hello()["ok"] is False  # 1 s is too short for this app: the wait is real
        assert quick.ocr(PICTURE) == {"ok": True, "cmd": "ocr"}
    finally:
        srv.close()


try:
    a_picture_is_read_through_the_hub_as_the_apps_own_live_call()
    what_isnt_a_picture_is_refused_before_the_hub()
    a_failing_reader_says_why()
    no_hub_no_reading()
    the_hub_switched_off_reads_on_this_mac_only()
    the_clients_wait_longer_for_a_picture()
finally:
    stop_all()
print("waudio api ocr checks: ok")
