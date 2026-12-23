#!/usr/bin/env python3
"""The Waudio API's pdf command (docs/API.md), on PDFs made by pdf_kit.py: a PDF's paragraphs from a page on, a scanned
page read through the app's own hub (as the ocr command reads a picture), going on from `next`, what it refuses, and
the clients' longer wait for it.

  python3 backend/tests/test_waudio_api_pdf.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import base64, json, socket, sys, tempfile, threading, time
from pathlib import Path
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "clients" / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pdf_kit
from hub_kit import MacStandin, hub, stop_all
from waudio.server.waudio_api import MAX_PDF, ApiSocket
from waudio_client import Client


def api_for(h):
    folder = Path(tempfile.mkdtemp()) / "g"  # short: a Unix socket path is at most 104 bytes
    api = ApiSocket(SimpleNamespace(cfg={"read": {"voices_dir": "", "voice": ""}}, hub=h, hub_problem=None), folder)
    api.start()
    return api, Client(str(folder / "waudio.sock"))


PDF = pdf_kit.make([pdf_kit.text_page(["A page of words, one paragraph.", "", ""]), pdf_kit.scan_page(),
                    pdf_kit.text_page(["The last page."])])


def a_pdf_is_read_with_its_scan_through_the_hub():
    mac = MacStandin()
    api, client = api_for(hub(mac=mac))
    try:
        out = client.pdf(PDF)
        assert out["ok"] and out["pages"] == 3 and out["next"] is None and out["ocr"] == [2], out
        assert out["parts"] == [{"page": 1, "text": "A page of words, one paragraph."}, {"page": 2, "text": "read on this mac"},
                                {"page": 3, "text": "The last page."}], out["parts"]
        assert [c[0] for c in mac.calls] == ["ocr"], mac.calls  # the scan only
        later = client.pdf(PDF, first=3)
        assert later["first"] == 3 and later["parts"] == [{"page": 3, "text": "The last page."}], later
    finally:
        api.close()


def what_isnt_a_pdf_is_refused():
    api, client = api_for(hub(mac=MacStandin()))
    try:
        cases = [({"cmd": "pdf"}, "no PDF"), ({"cmd": "pdf", "data": "%%%"}, "no PDF"),
                 ({"cmd": "pdf", "data": base64.b64encode(b"hello").decode()}, "not a PDF"),
                 ({"cmd": "pdf", "data": base64.b64encode(PDF).decode(), "first": 0}, "not a request"),
                 ({"cmd": "pdf", "data": base64.b64encode(PDF).decode(), "first": "2"}, "not a request"),
                 ({"cmd": "pdf", "data": "A" * (MAX_PDF * 4 // 3 + 8)}, "PDF too large")]
        assert cases
        for req, error in cases:
            assert client.call(req) == {"ok": False, "error": error}, (error, client.call(req))
    finally:
        api.close()


def a_scan_the_hub_cant_read_is_left_unread():
    api, client = api_for(hub(mac=MacStandin(fail={"ocr": RuntimeError("no model")}), table={"fallback": False}))
    try:
        out = client.pdf(PDF)
        assert out["ok"] and out["unread"] == [2] and out["ocr"] == [] and [p["page"] for p in out["parts"]] == [1, 3], out
        assert out["ocr_error"].startswith("couldn't read the picture: "), out  # the reason, for the reader to say
    finally:
        api.close()


def the_client_waits_longer_for_a_pdf():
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
                    data += conn.recv(1 << 20)
                time.sleep(2)
                try:
                    conn.sendall(json.dumps({"ok": True}).encode() + b"\n")
                except OSError:
                    pass  # the client gave up waiting
    threading.Thread(target=serve, daemon=True).start()
    try:
        quick = Client(path, timeout=1)
        assert quick.status()["ok"] is False and quick.pdf(PDF) == {"ok": True}
    finally:
        srv.close()


try:
    a_pdf_is_read_with_its_scan_through_the_hub()
    what_isnt_a_pdf_is_refused()
    a_scan_the_hub_cant_read_is_left_unread()
    the_client_waits_longer_for_a_pdf()
finally:
    stop_all()
print("waudio api pdf checks: ok")
