"""A fake host for a plugin's own tests (docs/plugins.md, "Testing a plugin"): the plugin runs exactly as under the
app (the same manifest check, process, protocol, gates and leases), against a fake hub that answers the four services
with fixed answers (and checks the plugin's token and its uses, with the hub's own callers) and a fake of every device
kind (a mic that hums; a speaker, an AirPlay receiver, a Bluetooth speaker, a serial port and a board to lease). No
hardware, no running app.

    python -m waudio.plugins.fakehost <plugin folder> status
    python -m waudio.plugins.fakehost <plugin folder> check
    python -m waudio.plugins.fakehost <plugin folder> run <action> [--yes]

In a test: `with FakeHost(folder) as h: h.host.page(h.id)` (h.hub.calls: what the plugin asked the hub)."""
import argparse, base64, io, json, shutil, sys, tempfile, threading, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import NAME
from ..hub.callers import Callers
from . import devices as dev
from .host import Policy, PluginHost
from .manifest import load
from .process import PluginError


class Server(ThreadingHTTPServer):
    """The fake host's listener: its queue holds a burst of a plugin's calls (Python's 5 has the rest reset)."""
    request_queue_size = 128



class _Attention:
    def __init__(self):
        self.items = {}

    def set(self, key, what, fix):
        self.items[key] = {"what": what, "fix": fix}

    def clear(self, key):
        self.items.pop(key, None)


def _tone_wav(seconds=0.5, rate=24000):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x10" * int(seconds * rate))
    return out.getvalue()


class FakeHub:
    """The four services, fixed answers; a token and its uses checked as the real hub does."""
    SERVICES = {"/v1/chat/completions": "llm", "/v1/audio/transcriptions": "asr", "/v1/audio/speech": "tts",
                f"/v1/{NAME.lower()}/ocr": "ocr", f"/v1/{NAME.lower()}/speak": "speak"}

    VOICES = ["fake-voice"]

    def __init__(self, folder):
        self.callers = Callers(Path(folder) / "callers.json")
        self.attention = _Attention()
        self.quiet = None
        self.calls = []  # (caller, service, status)
        hub = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self._serve()

            do_POST = do_GET

            def _serve(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                token = (self.headers.get("Authorization") or "")[7:]
                who = hub.callers.who(token)
                if self.path == "/v1/models":
                    return self._json(200 if who else 401, {"object": "list", "data": [{"id": "default"}]})
                service = "tts" if self.path == "/v1/audio/voices" else hub.SERVICES.get(self.path)
                if who is None:
                    return self._json(401, {"error": {"message": "no such token"}})
                if service is None:
                    return self._json(404, {"error": {"message": "not a path the hub answers"}})
                if service not in who.services:
                    hub.calls.append((who.name, service, 403))
                    return self._json(403, {"error": {"message": f"{who.name} may not use {service}"}})
                if self.path == "/v1/audio/voices":
                    return self._json(200, {"voices": hub.VOICES, "backend": "fake"})
                if service == "speak" and hub.quiet is not None and hub.quiet():
                    hub.calls.append((who.name, service, 403))
                    return self._json(403, {"error": {"message": "it is the owner's quiet hours"}})
                hub.calls.append((who.name, service, 200))
                if service == "llm":
                    return self._json(200, {"choices": [{"message": {"role": "assistant", "content": "a fake answer"}}],
                                            "usage": {"prompt_tokens": 3, "completion_tokens": 3}})
                if service == "asr":
                    return self._json(200, {"text": "a fake dictation", "language": "English"})
                if service == "tts":
                    data = _tone_wav()[44:]
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/pcm")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return self.wfile.write(data)
                if service == "ocr":
                    return self._json(200, {"text": "a fake page", "blocks": [{"label": "text", "text": "a fake page"}]})
                return self._json(200, {"ok": True, "message": "read aloud (fake)"})

            def _json(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = Server(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeHost:
    """A plugin under a fake host, approved as it is (a test's own copy: never the owner's approvals)."""

    def __init__(self, folder, quiet_hours="00:00-00:00", local_time=None):
        self.folder = Path(folder)
        self.m = load(self.folder)
        self.id = self.m.id
        self.state = Path(tempfile.mkdtemp(prefix="fakehost-"))
        self.hub = FakeHub(self.state / "hub")
        devices = dev.Devices()
        for d, kind in (("mic", "mic"), ("speaker", "speaker"), ("airplay:fake", "airplay"),
                        ("bluetooth:fake", "bluetooth"), ("serial:fake", "serial"), ("board:fake", "board")):
            devices.add(d, kind, f"fake {kind}")
        only = self.state / "plugins"  # this plugin alone (never its neighbours in the same folder)
        only.mkdir()
        (only / self.folder.name).symlink_to(self.folder.resolve(), target_is_directory=True)
        self.host = PluginHost(Policy([str(only)], quiet_hours), self.state, hub=self.hub,
                               hub_url=self.hub.url, devices=devices, **({"local_time": local_time} if local_time else {}))
        self.host.streams["mic"] = dev.MicStream(dev.FakeMic())
        self.host.scan()
        if self.id not in self.host.plugins:
            raise SystemExit(f"{self.folder}: " + "; ".join(p["why"] for p in self.host.problems))
        self.host.approve(self.id)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        """The plugin stopped, the fake hub closed, and its scratch state removed (h.hub.calls stay: kept in memory)."""
        self.host.close()
        self.hub.close()
        shutil.rmtree(self.state, ignore_errors=True)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m waudio.plugins.fakehost")
    p.add_argument("folder")
    p.add_argument("what", choices=["status", "check", "run"])
    p.add_argument("action", nargs="?")
    p.add_argument("--yes", action="store_true", help="the owner's yes for an action that changes something")
    a = p.parse_args(argv)
    with FakeHost(a.folder) as h:
        try:
            if a.what == "status":
                out = h.host.page(h.id)
            elif a.what == "check":
                out = h.host.check(h.id)
            else:
                out = h.host.run(h.id, a.action, confirmed=a.yes)
                if "job" in out:
                    import time
                    while not h.host.job(out["job"])["done"]:
                        time.sleep(0.1)
                    out = h.host.job(out["job"])["result"]
        except PluginError as e:
            print(json.dumps({"error": {"kind": e.kind, "message": str(e)}}, indent=1))
            return 1
        print(json.dumps(out, indent=1, ensure_ascii=False))
        print(json.dumps({"hub_calls": h.hub.calls}), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
