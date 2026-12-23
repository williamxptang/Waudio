"""A TCP delay link for HTTP checks (plan 5's internet targets, over the front door): every byte crosses it late
(delay_ms each way, ± jitter_ms, from a seeded generator), in order, and every resend_every-th piece (1 % at 100, as
delay_link.py's --stall-every) waits resend_ms more, as a lost and resent TCP segment would: the same run every time. A new connection's first bytes wait one more round trip, as TCP's handshake makes them (so a
caller that must reconnect pays for it). A close crosses it like the bytes before it. In the checks' own process (threads):

    link = DelayLink(target_port, delay_ms=40, jitter_ms=20, resend_every=100)   # 80 ms round trip, ±20 ms
    ... connect to 127.0.0.1:link.port ...
    link.close()

delay_link.py is the same for the model worker's pipe (protocol 2); this one is for sockets.
"""
import random, socket, threading, time


class _Way:
    """One direction: bytes read from src reach dst late, in order."""

    def __init__(self, src, dst, link, rng, opening=False):
        self.src, self.dst, self.link, self.rng = src, dst, link, rng
        self.due = 0.0
        self.opening = opening  # the caller's way: its first bytes also wait for the handshake
        self.queue = []
        self.cond = threading.Condition()
        self.closed = False
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._send, daemon=True).start()

    def _late(self):
        lk = self.link
        late = lk.delay_s + self.rng.uniform(-lk.jitter_s, lk.jitter_s)
        with lk.count_lock:
            lk.pieces += 1
            lk.piece_at.append(time.monotonic())
            resent = lk.resend_every and lk.pieces % lk.resend_every == 0
            if resent:
                lk.resent_at.append(time.monotonic())
        return late + (lk.resend_s if resent else 0.0)

    def _read(self):
        while True:
            try:
                data = self.src.recv(65536)
            except OSError:
                data = b""
            with self.cond:
                late = self._late()
                if self.opening:  # SYN, SYN-ACK: a round trip before the first byte can go
                    late += 2 * self.link.delay_s
                    self.opening = False
                self.due = max(self.due, time.monotonic() + late)  # never before what went first
                self.queue.append((self.due, data))
                self.cond.notify()
            if not data:
                return

    def _send(self):
        while True:
            with self.cond:
                while not self.queue:
                    self.cond.wait()
                due, data = self.queue.pop(0)
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                if data:
                    self.dst.sendall(data)
                else:
                    self.dst.shutdown(socket.SHUT_WR)  # the close, after everything before it
                    return
            except OSError:
                return


class DelayLink:
    def __init__(self, target_port, delay_ms=40, jitter_ms=20, resend_every=100, resend_ms=200, seed=1):
        self.target = ("127.0.0.1", target_port)
        self.delay_s, self.jitter_s = delay_ms / 1000, jitter_ms / 1000
        self.resend_every, self.resend_s = resend_every, resend_ms / 1000
        self.pieces, self.count_lock = 0, threading.Lock()
        self.resent_at = []  # when each resend was held back (time.monotonic()): a check can see where one fell
        self.piece_at = []  # when each piece was read (time.monotonic()), both ways
        self.rng = random.Random(seed)
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(16)
        self.port = self.listener.getsockname()[1]
        self.sockets = []
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def round_trip_s(self):
        return 2 * self.delay_s

    def _accept(self):
        while True:
            try:
                near, _ = self.listener.accept()
            except OSError:
                return
            far = socket.create_connection(self.target)
            for s in (near, far):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sockets += [near, far]
            _Way(near, far, self, random.Random(self.rng.random()), opening=True)
            _Way(far, near, self, random.Random(self.rng.random()))

    def close(self):
        self.listener.close()
        for s in self.sockets:
            try:
                s.close()
            except OSError:
                pass
