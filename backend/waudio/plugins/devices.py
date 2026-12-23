"""The devices the app owns, and who may use them now (docs/plugins.md, "Devices"): a plugin never opens a shared
device itself; it asks the host for a lease.

- A lease: one device, its holder, a priority, shared or exclusive, a time it ends; it also ends on the holder's
  release, cancel or exit. A request a lease can't meet now is refused with who holds the device; a higher-priority
  ask sends the holder a release request (it decides; the host never takes a device from a running call).
- The measurement lease: the mic, exclusive: no other reader, the app's own dictation waits.
- The mic stream: every reader gets the same frames, each a kind byte ("H" header, "C" chunk), a 4-byte big-endian
  length, then the body: a header is JSON (sample rate, channels, format, the clock's timebase, latencies in frames,
  buffer size, one host-time <-> wall-clock pair); a chunk is a 32-byte head (>QQdII: seq, sample index, host time in
  seconds of the stream's clock, frames, flags) then the 16-bit little-endian PCM. A slow reader never blocks the
  capture: what it can't take is dropped and the next chunk says so (gap).
"""
import json, os, socket, struct, sys, threading, time

FLAG_GAP, FLAG_OVERRUN, FLAG_DISCONTINUITY = 1, 2, 4
CHUNK_HEAD = struct.Struct(">QQdII")  # seq, sample_index, host_time (seconds), frames, flags
KIND_HEADER, KIND_CHUNK = b"H", b"C"
READER_BACKLOG = 64  # chunks a reader may fall behind before the rest are dropped (and flagged)


class Busy(Exception):
    def __init__(self, message, holder):
        super().__init__(message)
        self.holder = holder


class Lease:
    def __init__(self, device, holder, exclusive, priority, until):
        self.device, self.holder, self.exclusive, self.priority, self.until = device, holder, exclusive, priority, until

    def to_dict(self, now):
        return {"device": self.device, "holder": self.holder, "exclusive": self.exclusive, "priority": self.priority,
                "seconds_left": None if self.until is None else max(0, round(self.until - now))}


KINDS = ("mic", "speaker", "airplay", "bluetooth", "serial", "board")


class Devices:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self._expired = []  # leases that ran out, their holders not yet told
        self._asked = {}  # (holder, device, asker) -> when a release request last went
        self.known = {}  # device id -> {"kind", "name"}
        self.leases = {}  # device id -> [Lease]
        self.on_release_request = None  # (holder, device, asker): the host passes it to the holder
        self.on_end = None  # (holder, device): a lease ended (released, timed out, its holder gone): the host cuts
                            # what it gave with it (the mic stream)
        self.app_busy = None  # (device) -> who, when the app itself uses it now (Waudio's own dictation: the mic)

    def add(self, device, kind, name):
        """A device appears (at start, or plugged in): one entry per physical device, its id stable."""
        if kind not in KINDS:
            raise ValueError(f"a device is one of {', '.join(KINDS)}: not {kind!r}")
        with self.lock:
            self.known[device] = {"kind": kind, "name": name}

    ASK_EVERY_S = 5.0  # a release request to the same holder from the same asker, at most this often

    def _may_ask(self, holder, device, asker):
        now = self.clock()
        key = (holder, device, asker)
        if now - self._asked.get(key, -1e9) < self.ASK_EVERY_S:
            return False
        self._asked[key] = now
        return True

    def remove(self, device):
        """A device goes (unplugged): its leases end."""
        with self.lock:
            self.known.pop(device, None)
            ended = self.leases.pop(device, [])
        self._ended([(l.holder, device) for l in ended])

    def _ended(self, pairs):
        for holder, device in pairs:
            if self.on_end is not None:
                self.on_end(holder, device)

    def _alive(self, device):
        """The live leases (lock held); the ones that ran out are ended (their holders told after the lock)."""
        now = self.clock()
        live = [l for l in self.leases.get(device, []) if l.until is None or l.until > now]
        self._expired += [(l.holder, device) for l in self.leases.get(device, []) if l not in live]
        self.leases[device] = live
        return live

    def _tell_expired(self):
        out, self._expired = self._expired, []
        self._ended(out)

    def lease(self, device, holder, exclusive=False, priority=0, seconds=None):
        """-> the Lease, or Busy naming who holds it. An exclusive one is refused while the app itself uses the device."""
        try:
            return self._lease(device, holder, exclusive, priority, seconds)
        finally:
            self._tell_expired()

    def _lease(self, device, holder, exclusive, priority, seconds):
        with self.lock:  # the app's own claim (app_takes) and this check never interleave
            app = self.app_busy(device) if exclusive and self.app_busy is not None else None
            if app:
                raise Busy(f"{device} is in use by {app}", app)
            if device not in self.known:
                raise KeyError(device)
            held = [l for l in self._alive(device) if l.holder != holder]
            if held and (exclusive or any(l.exclusive for l in held)):
                top = max(held, key=lambda l: l.priority)
                if priority > top.priority and self.on_release_request and self._may_ask(top.holder, device, holder):
                    threading.Thread(target=self.on_release_request, args=(top.holder, device, holder), daemon=True).start()
                raise Busy(f"{device} is in use by {top.holder}" + (" (asked to let go)" if priority > top.priority else ""),
                           top.holder)
            lease = Lease(device, holder, exclusive, priority, None if seconds is None else self.clock() + seconds)
            self.leases[device] = [l for l in self._alive(device) if l.holder != holder] + [lease]
        if seconds is not None:  # it ends on time, not at the next housekeeping
            t = threading.Timer(seconds + 0.01, self.expire)
            t.daemon = True
            t.start()
        return lease

    def release(self, device, holder, exclusive_only=False):
        with self.lock:
            mine = [l for l in self.leases.get(device, []) if l.holder == holder and (l.exclusive or not exclusive_only)]
            self.leases[device] = [l for l in self.leases.get(device, []) if l not in mine]
        self._ended([(holder, device)] if mine else [])

    def release_all(self, holder):
        ended = []
        with self.lock:
            for d in self.leases:
                if any(l.holder == holder for l in self.leases[d]):
                    ended.append((holder, d))
                self.leases[d] = [l for l in self.leases[d] if l.holder != holder]
        self._ended(ended)

    def expire(self):
        """End the leases whose time ran out (the host's housekeeping calls this)."""
        with self.lock:
            for d in list(self.leases):
                self._alive(d)
        self._tell_expired()

    def app_takes(self, device, take):
        """The app's own use of a device, in one step with the leases: -> the holder of an exclusive lease on it (the
        app keeps off), else what take() says (the app's own claim, made while no lease can be granted)."""
        try:
            with self.lock:
                held = [l for l in self._alive(device) if l.exclusive]
                if held:
                    return held[0].holder
                return take()
        finally:
            self._tell_expired()

    def holds(self, device, holder):
        with self.lock:
            return any(l.holder == holder for l in self._alive(device))

    def holder_of(self, device):
        with self.lock:
            live = self._alive(device)
            return live[0].holder if live else None

    def may_use(self, device, holder):
        """Is the device free for holder (no one else's exclusive lease)? The app's own dictation asks this."""
        try:
            with self.lock:
                return not any(l.exclusive and l.holder != holder for l in self._alive(device))
        finally:
            self._tell_expired()

    def snapshot(self):
        now = self.clock()
        try:
            with self.lock:
                return {d: {**info, "leases": [l.to_dict(now) for l in self._alive(d)]} for d, info in self.known.items()}
        finally:
            self._tell_expired()


def peer_pid(conn):
    """The pid of the process at the other end of a Unix socket (macOS: LOCAL_PEERPID; Linux: SO_PEERCRED), or None."""
    try:
        if sys.platform == "darwin":
            return struct.unpack("i", conn.getsockopt(0, 0x002, 4))[0]  # SOL_LOCAL, LOCAL_PEERPID
        return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PEERCRED", 17), 12))[0]
    except (OSError, struct.error):
        return None


def from_group(conn, pgid):
    """Is the socket's other end a process of the process group pgid (a plugin's own)?"""
    pid = peer_pid(conn)
    try:
        return pid is not None and os.getpgid(pid) == pgid
    except OSError:
        return False


# --- the mic stream's frames ---

def frame(kind, body):
    return struct.pack(">cI", kind, len(body)) + body


def header(rate, channels, timebase, latency_frames, safety_frames, buffer_frames, host_time, wall_time):
    return frame(KIND_HEADER, json.dumps({
        "sample_rate": rate, "channels": channels, "format": "s16le", "timebase": timebase,
        "latency_frames": latency_frames, "safety_offset_frames": safety_frames, "buffer_frames": buffer_frames,
        "host_time": host_time, "wall_time": wall_time}).encode())


def chunk(seq, sample_index, host_time, pcm, channels=1, flags=0):
    frames = len(pcm) // (2 * channels)
    return frame(KIND_CHUNK, CHUNK_HEAD.pack(seq, sample_index, host_time, frames, flags) + pcm)


def read_frames(sock):
    """A reader's side: yields ("header", dict) and ("chunk", {seq, sample_index, host_time, frames, flags, pcm})."""
    buf = b""

    def need(n):
        nonlocal buf
        while len(buf) < n:
            data = sock.recv(65536)
            if not data:
                raise EOFError
            buf += data
        out, buf = buf[:n], buf[n:]
        return out

    try:
        while True:
            kind, size = struct.unpack(">cI", need(5))
            body = need(size)
            if kind == KIND_HEADER:
                yield "header", json.loads(body)
            else:
                seq, index, host, frames, flags = CHUNK_HEAD.unpack(body[:CHUNK_HEAD.size])
                yield "chunk", {"seq": seq, "sample_index": index, "host_time": host, "frames": frames, "flags": flags,
                                "pcm": body[CHUNK_HEAD.size:]}
    except EOFError:
        return


class MicStream:
    """Hands one source's frames to every reader (a Unix socket each). source: an object with start(on_block) and
    stop(), calling on_block(pcm16 bytes, sample_index, host_time, flags) from its capture thread, and describe() ->
    the header's dict. Readers that fall behind are dropped from, never waited for."""

    def __init__(self, source):
        self.source = source
        self.readers = {}  # sock -> {"backlog": [...], "gap": bool}
        self.lock = threading.Lock()  # the readers (the capture thread takes it for each block)
        self.switch = threading.Lock()  # starting and stopping the source, one at a time (never under self.lock:
                                        # a source's stop waits for its capture thread, which may wait for self.lock)
        self.cond = threading.Condition(self.lock)
        self.seq = 0
        self.running = False

    def add(self, sock):
        """A new reader: the source started first (so the header's clock pair is the stream's own), then the header,
        then every chunk from now on."""
        with self.switch:
            if not self.running:
                self.source.start(self._block)  # (raises: nothing changes, the next reader tries again)
                self.running = True
            info = self.source.describe()
            with self.lock:
                self.offset = info["wall_time"] - info["host_time"]
                self.readers[sock] = {"backlog": [header(**info)], "gap": False}
            threading.Thread(target=self._send, args=(sock,), daemon=True).start()

    offset = None  # wall clock minus the stream's clock, as the last header said
    WAKE_JUMP_S = 1.0  # the stream's clock stops while the computer sleeps: a jump this big is a wake

    def _block(self, pcm, sample_index, host_time, flags=0):
        """The capture thread: never blocks on a reader. After a wake (the stream's clock fell behind the wall clock)
        every reader gets a new header before the next chunk, flagged as a discontinuity."""
        with self.lock:
            again = None
            if self.offset is not None and abs((time.time() - host_time) - self.offset) > self.WAKE_JUMP_S:
                info = self.source.describe()
                self.offset = info["wall_time"] - info["host_time"]
                again = header(**info)
                flags |= FLAG_DISCONTINUITY
            self.seq += 1
            for r in self.readers.values():
                if again is not None:
                    r["backlog"].append(again)
                if len(r["backlog"]) >= READER_BACKLOG:
                    r["gap"] = True  # dropped: the next chunk it gets says so
                    continue
                f = flags | (FLAG_GAP if r["gap"] else 0)
                r["gap"] = False
                r["backlog"].append(chunk(self.seq, sample_index, host_time, pcm, flags=f))
            self.cond.notify_all()

    def _send(self, sock):
        while True:
            with self.lock:
                while sock in self.readers and not self.readers[sock]["backlog"]:
                    self.cond.wait(0.5)
                if sock not in self.readers:
                    return
                out = self.readers[sock]["backlog"]
                self.readers[sock]["backlog"] = []
            try:
                sock.sendall(b"".join(out))
            except OSError:
                self.remove(sock)
                return

    def remove(self, sock):
        with self.switch:  # a reader added meanwhile starts the source again after this stop, never before it
            with self.lock:
                self.readers.pop(sock, None)
                stop = not self.readers and self.running
            if stop:
                self.running = False
                self.source.stop()
        try:
            sock.close()
        except OSError:
            pass


class FakeMic:
    """A mic for tests: a tone in blocks of 1600 samples at 16 kHz. Its clock is the stream's own, as PortAudio's is:
    seconds from its start (before a start: the computer's monotonic clock, a different one), less `slept` (set it to
    stand for the computer having slept: the stream's clock stops while the wall clock goes on)."""

    def __init__(self, rate=16000, block=1600, gap=0.1):
        self.rate, self.block, self.gap = rate, block, gap
        self.stop_event = threading.Event()
        self.index = 0
        self.slept = 0.0
        self.t0 = None

    def now(self):
        return time.monotonic() - (self.t0 or 0.0) - self.slept

    def describe(self):
        return {"rate": self.rate, "channels": 1, "timebase": "seconds", "latency_frames": 0, "safety_frames": 0,
                "buffer_frames": self.block, "host_time": self.now(), "wall_time": time.time()}

    def start(self, on_block):
        self.stop_event.clear()
        self.t0 = time.monotonic()

        def run():
            while not self.stop_event.wait(self.gap):
                pcm = (b"\x00\x10" * self.block)
                on_block(pcm, self.index, self.now(), 0)
                self.index += self.block

        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self.stop_event.set()
