"""Watches a caller's connection while its call is away with a backend: the hub's copy of the model server's own watcher
(modelserver/front.py _Caller, here Watch), so the hub runs without the server's code (server split phase 2).
"""
import select, socket, ssl, threading, time


class Watch:
    """Watches a caller's connection while its call is away (waiting for the engine to start, or with the engine): if
    the caller hangs up, `gone` is set and the engine's connection (once there is one) is closed, so the engine ends
    that call as it would for a caller of its own. Once the answer is complete (its last piece seen), a hang-up is the
    caller's own business and nothing is closed."""

    def __init__(self, sock):
        self.sock = sock
        self.gone = threading.Event()
        self.done = threading.Event()
        self.complete = False  # the engine's answer has all arrived: a hang-up now cuts nothing
        self.conn = None
        self.upstream = None  # the engine's socket, once connected
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._watch, daemon=True, name="caller")
        self.thread.start()

    def attach(self, conn):
        with self.lock:
            self.conn = conn
            if self.gone.is_set():
                self._cut()

    def finish(self):
        self.done.set()

    def _cut(self):
        if self.complete or self.conn is None:
            return
        sock = self.conn.sock or self.upstream  # taken once: the call may close it at the same moment (an answer
        # that ends with the connection: http.client hands its socket to the response, and conn.sock is None)
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _readable(self):
        try:
            p = select.poll()
            p.register(self.sock, select.POLLIN | select.POLLHUP | select.POLLERR)
            return bool(p.poll(100))
        except (AttributeError, OSError, ValueError):  # no poll here: select (sockets under 1024 only)
            try:
                return bool(select.select([self.sock], [], [], 0.1)[0])
            except (OSError, ValueError):
                return False

    def _peek(self):
        """One byte the caller sent, left unread (b"": it hung up). Over https the bytes are TLS's own: peeked on a
        copy of the plain socket (TLS can't peek), where a hang-up reads the same."""
        if not isinstance(self.sock, ssl.SSLSocket):
            return self.sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        with socket.fromfd(self.sock.fileno(), self.sock.family, self.sock.type) as raw:
            return raw.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)

    def _watch(self):
        while not self.done.is_set():
            if not self._readable() or self.done.is_set():
                continue
            try:
                data = self._peek()
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                data = b""
            if data:  # the caller sent more (its next call, a stray byte): peeking can't see past it, so from here
                self._watch_for_close()  # only the end of its stream counts
                return
            with self.lock:
                self.gone.set()
                self._cut()
            return

    def _watch_for_close(self):
        while not self.done.is_set():
            if self._closed_by_caller():
                with self.lock:
                    self.gone.set()
                    self._cut()
                return

    def _closed_by_caller(self):
        """Whether the caller's end of the stream arrived, whatever unread bytes come before it (0.1 s at most)."""
        try:
            if hasattr(select, "POLLRDHUP"):  # Linux
                p = select.poll()
                p.register(self.sock, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
                return bool(p.poll(100))
            if hasattr(select, "kqueue"):  # macOS, BSD: a read event carries EV_EOF once the caller closed
                kq = select.kqueue()
                try:
                    ev = kq.control([select.kevent(self.sock.fileno(), select.KQ_FILTER_READ, select.KQ_EV_ADD)], 1, 0.1)
                finally:
                    kq.close()
                if any(e.flags & select.KQ_EV_EOF for e in ev):
                    return True
        except (OSError, ValueError):
            return False
        time.sleep(0.1)  # unread bytes wake a read event at once: never a busy loop
        return False
