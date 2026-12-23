"""Waudio for Chrome's native link (plan 8; docs/API.md, "link"): the extension keeps one long-lived port to Waudio's
helper (packaging/chrome/waudio_native.py), and the helper keeps one connection to the app's socket for it, the link.
Envelopes go both ways, one JSON object per line: {"ch": "plugin:<id>" | "core", "id", "body"}.

- From the extension: "core" says hello (which assembly it runs); "plugin:<id>" goes to that plugin's process (its
  part sent it; core stamped the channel from the sending part, never the part itself).
- To the extension: a plugin's process sends to its own part; the app sends "core" {"cmd": "reload"} after a new
  assembly. Every live link gets it (one per browser running Waudio for Chrome); the sender hears how many did.

Only programs of the owner's own user reach the socket (0600 in a 0700 folder), as with every other command."""
import json, logging, queue, threading

log = logging.getLogger("waudio")
MOST_LINE = 48_000_000  # bytes of one envelope from the extension (the socket's own limit for a request)
MOST_LINKS = 8  # browsers at once
MOST_WAITING = 2048  # envelopes waiting, each way: to one channel's receiver, or to one link's helper
MOST_WAITING_BYTES = 256_000_000  # and their size, to one link's helper (a burst of big ones drops the link sooner)
MOST_CHANNELS = 128  # channels with a receiver of their own, per link


def _browser(conn):
    """The browser a link's helper runs in ("Google Chrome.app"), or None (another OS, or it can't be told)."""
    try:
        from ..browser_os import browser_of, peer_pid
    except ImportError:
        return None
    pid = peer_pid(conn)
    return browser_of(pid) if pid else None


class Links:
    def __init__(self, on_envelope=None):
        """on_envelope(env, link): an envelope from an extension (a plugin's, or core's)."""
        self.on_envelope = on_envelope or (lambda env, link: None)
        self.lock = threading.Lock()
        self.links = []
        self.seq = 0

    def attach(self, conn, rest=b""):
        """A helper asked for the link (cmd "link"): this connection is now one, until either side closes it. rest:
        what came after the request's line. Runs on the socket's own thread for this connection (returns when it
        ends)."""
        with self.lock:
            if len(self.links) >= MOST_LINKS:
                self._line(conn, threading.Lock(), {"ok": False, "error": "too many links"})
                return
            link = {"conn": conn, "lock": threading.Lock(), "assembly": None, "parts": [], "app": None,
                    "out": queue.Queue(MOST_WAITING), "inbound": {}, "alive": True, "waiting": 0}
            link["out"].put_nowait(({"ok": True}, 0))  # first on the line, before anything sent to it
            self.links.append(link)
        conn.settimeout(None)
        link["app"] = _browser(conn)  # which browser it is in: its helper's parent (Settings → Browsers says "on")
        threading.Thread(target=self._sender, args=(link,), daemon=True, name="link-out").start()
        try:
            buf = bytearray(rest)
            while True:
                while (i := buf.find(b"\n")) >= 0:
                    raw, buf = bytes(buf[:i]), buf[i + 1:]
                    self._got(raw, link)
                if len(buf) > MOST_LINE:
                    log.warning("link: an envelope over the limit; the link is closed")
                    return
                part = conn.recv(1 << 20)
                if not part:
                    return
                buf += part
        except OSError:
            return
        finally:
            self._drop(link)

    def _drop(self, link):
        with self.lock:
            if link in self.links:
                self.links.remove(link)
            link["alive"] = False
            queues = [link["out"], *list(link["inbound"].values())]
        for q in queues:
            while True:  # its worker ends: the None always goes in (a full queue gives up its oldest)
                try:
                    q.put_nowait(None)
                    break
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
        try:
            link["conn"].shutdown(2)
        except OSError:
            pass
        try:
            link["conn"].close()
        except OSError:
            pass

    def _sender(self, link):
        """One link's writer: a helper that stops reading holds up only its own queue, never the app (send() puts and
        returns; a full queue drops the link)."""
        while (item := link["out"].get()) is not None:
            obj, size = item
            with self.lock:
                link["waiting"] -= size
            try:
                self._line(link["conn"], link["lock"], obj)
            except OSError:
                self._drop(link)
                return

    def _receiver(self, q, link):
        while (env := q.get()) is not None:
            try:
                self.on_envelope(env, link)
            except Exception as e:  # a plugin's trouble is never the link's end
                log.warning(f"link: an envelope for {env['ch'][:60]} failed ({type(e).__name__}: {e})")

    def _got(self, raw, link):
        try:
            env = json.loads(raw)
        except ValueError:
            return
        if not isinstance(env, dict) or not isinstance(env.get("ch"), str):
            return
        if env["ch"] == "core" and isinstance(env.get("body"), dict) and env["body"].get("cmd") == "hello":
            link["assembly"] = env["body"].get("assembly")
            link["parts"] = [p for p in env["body"].get("parts", []) if isinstance(p, str)][:100]
            return
        # each channel's own receiver: a plugin that doesn't take its messages holds up only its own channel
        with self.lock:
            q = link["inbound"].get(env["ch"])
            if q is None:
                if not link["alive"] or len(link["inbound"]) >= MOST_CHANNELS:
                    return
                q = link["inbound"][env["ch"]] = queue.Queue(MOST_WAITING)
                threading.Thread(target=self._receiver, args=(q, link), daemon=True, name="link-in").start()
        try:
            q.put_nowait(env)
        except queue.Full:
            log.warning(f"link: {env['ch'][:60]} isn't taking its messages; one was dropped")

    @staticmethod
    def _line(conn, lock, obj):
        with lock:
            conn.sendall(json.dumps(obj, ensure_ascii=False).encode() + b"\n")

    def send(self, ch, body):
        """body to every live link on channel ch (queued: never waits on a helper). -> how many links took it."""
        with self.lock:
            self.seq += 1
            env = {"ch": ch, "id": f"w{self.seq}", "body": body}
            links = list(self.links)
        size = len(json.dumps(env, ensure_ascii=False))
        n = 0
        for link in links:
            with self.lock:
                full = link["waiting"] + size > MOST_WAITING_BYTES
                if not full:
                    link["waiting"] += size
            try:
                if full:
                    raise queue.Full
                link["out"].put_nowait((env, size))
                n += 1
            except queue.Full:  # its helper stopped reading: the link goes (the helper links again)
                log.warning("link: a helper isn't reading; its link is closed")
                self._drop(link)
        return n

    def status(self):
        with self.lock:
            return [{"assembly": l["assembly"], "parts": list(l["parts"]), "app": l["app"]} for l in self.links]

    def close(self):
        with self.lock:
            links = list(self.links)
        for link in links:
            self._drop(link)
