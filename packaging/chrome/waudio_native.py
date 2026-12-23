#!/usr/bin/python3
"""Chrome native messaging helper: a browser extension's requests -> the Waudio API (docs/API.md).

Chrome starts this when an allowed extension (install.sh lists them) calls
chrome.runtime.sendNativeMessage("com.waudio.read", {...}) or connectNative — clients/js/waudio.js
does that. Each message is a 4-byte length + JSON on stdin; each answer goes back the same way on
stdout. Only the framing is here: the requests go through clients/python/waudio_client.py, beside
this file once installed (install.sh copies both), in the repo two folders up. Standard library
only (macOS's own python3), so it starts fast and needs nothing installed.

Waudio for Chrome also keeps one long-lived port (connectNative) for its plugin parts: a message with "ch" is an
envelope on its link to the app (docs/API.md, "The link"), and the app's envelopes come back on the same port, split
into pieces over Chrome's 1 MB."""
import json, os, socket, struct, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "clients", "python")]
from waudio_client import APP, Client  # noqa: E402

MAX = 48_000_000  # bytes per message from Chrome (the app's own limit: a picture or a PDF, base64)
ANSWER_MAX = 1024 * 1024  # bytes per answer: Chrome drops a bigger one from a native host (real ones are ~10 KB)
PIECE = 400_000  # characters of a link envelope per piece, when one is over ANSWER_MAX (escaped: still under 1 MB)
RELINK_S = 2.0  # the link to the app, tried again after it drops (the app quit, or isn't running yet)


class Out:
    """Chrome's end of the pipe: one message at a time (the link's thread writes too)."""

    def __init__(self, stream):
        self.stream, self.lock = stream, threading.Lock()

    def write(self, obj):
        body = json.dumps(obj).encode()  # (ASCII: its length in bytes is its length in characters)
        if len(body) > ANSWER_MAX and isinstance(obj, dict) and "ch" in obj:  # a link envelope: in pieces
            text = body.decode()
            n = -(-len(text) // PIECE)
            for i in range(n):
                self._frame(json.dumps({"ch": obj["ch"], "id": obj.get("id"), "part": i, "of": n,
                                        "chunk": text[i * PIECE:(i + 1) * PIECE]}).encode())
            return
        if len(body) > ANSWER_MAX:  # dropped by Chrome with no word to the extension: say so instead
            body = json.dumps({"ok": False, "error": "answer too large"}).encode()
        self._frame(body)

    def _frame(self, body):
        with self.lock:
            self.stream.write(struct.pack("=I", len(body)) + body)
            self.stream.flush()


class Link:
    """Waudio for Chrome's link (docs/API.md, "The link"): its envelopes to the app and back, over one connection to
    the app's socket that is made again after it drops, for as long as Chrome keeps this helper's port open."""

    def __init__(self, path, out):
        self.path, self.out = path, out
        self.sock, self.lock, self.hello = None, threading.Lock(), None
        self.thread = None

    def start(self, hello):
        self.hello = hello
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        else:
            self.send(hello)

    def send(self, env):
        with self.lock:
            if self.sock is None:
                return False
            try:
                self.sock.sendall(json.dumps(env).encode() + b"\n")
                return True
            except OSError:
                return False

    def _run(self):
        while True:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(self.path)
                s.sendall(b'{"cmd": "link"}\n')
                f = s.makefile("rb")
                first = json.loads(f.readline() or b"{}")
                if first.get("ok") is not True:
                    raise OSError(first.get("error") or "refused")
                with self.lock:
                    self.sock = s
                self.send(self.hello)
                self.out.write({"ch": "core", "body": {"linked": True}})
                for raw in f:
                    try:
                        env = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(env, dict) and isinstance(env.get("ch"), str):
                        self.out.write(env)
            except (OSError, ValueError):
                pass
            finally:
                with self.lock:
                    was, self.sock = self.sock, None
                s.close()
            if was is not None:
                self.out.write({"ch": "core", "body": {"linked": False}})
            time.sleep(RELINK_S)


def main():
    inp, out = sys.stdin.buffer, Out(sys.stdout.buffer)
    client = Client()
    link = Link(client.path, out)
    while True:
        head = inp.read(4)
        if len(head) < 4:
            return  # Chrome closed the pipe
        n = struct.unpack("=I", head)[0]
        body = inp.read(n)
        if len(body) < n:
            return
        if n > MAX:
            out.write({"ok": False, "error": "too much text"})
            continue
        try:
            req = json.loads(body)
        except ValueError:
            out.write({"ok": False, "error": "not a request"})
            continue
        if isinstance(req, dict) and isinstance(req.get("ch"), str):  # an envelope on Waudio for Chrome's link
            if req["ch"] == "core" and isinstance(req.get("body"), dict) and req["body"].get("cmd") == "hello":
                link.start(req)
            else:
                link.send(req)  # (no link now: dropped; the part hears nothing back, as from a stopped process)
            continue
        out.write(client.call(req) if isinstance(req, dict) else {"ok": False, "error": "not a request"})


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:  # Chrome closed its end while an answer was on its way: a normal end, not a crash
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, sys.stdout.fileno())  # (nothing left to flush into a closed pipe)
        os.close(null)
        sys.exit(0)
    except Exception:  # Chrome shows only "Native host has exited": keep the reason (never the text)
        import traceback
        log = os.path.expanduser(f"~/Library/Logs/{APP}/chrome-helper.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a") as f:
            f.write(traceback.format_exc(limit=3).splitlines()[-1][:300] + "\n")
        raise
