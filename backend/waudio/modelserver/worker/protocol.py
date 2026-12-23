"""Messages between the engine and a model worker: over the worker's stdin and stdout, or any link that
carries bytes in order both ways (a pipe, an SSH tunnel, later a TLS socket).

One message: a 4-byte big-endian length, a JSON header of that many bytes, then the arrays the header
lists, one after another. Each array's spec: {"dtype": "<f4", "shape": [n]} (raw bytes), or with
"enc" and "bytes" for a packed one (below). JSON and plain bytes only, no pickle: a worker or an
engine written in another language can speak it.

engine -> worker                                       worker -> engine
  {"op": "start", "kind": "asr" | "tts" | "ocr",         {"op": "ready", "info": {…}, "protocol": 2,
   "protocol": 2, "version": …, "pack": bool, …}          "version": …, "kinds": […]}
  {"op": "call", "id": n, "method": …, "args": {…}}      {"op": "result", "id": n, "value": …} + arrays
   + arrays
                                                         {"op": "event", "id": n, "name": …, "args": {…}} + arrays
  {"op": "cancel", "id": n}                              {"op": "error", "id": n, "type": …, "message": …}
  {"op": "quit"}                                         {"op": "alive"}

Each call has an id (counting up): its cancel, events, result and error carry it, so nothing from one call is ever
taken for another's (an engine that gave up on a call skips what still comes from it).

Nothing in a call waits on the other side, so a link far away costs one round trip per call, not one
per step:
- events (a chunk of speech, a page's progress) go one way and are never answered;
- the engine stops a call with "cancel" whenever it likes; the worker checks for it between steps and
  answers the call as usual (with what it made so far);
- "alive", every HEARTBEAT_S, says the link and the process are there: from a worker even while a model
  works or loads (it says nothing about the model's progress: a hung model still sends it), and over a
  far link from the engine too, so a far worker whose engine has gone silent ends itself ("watch" at the
  start: seconds) instead of holding its model's memory. Any bytes arriving count, not only whole
  messages (Stamped): a big message crossing a slow link is not taken for silence.
Both sides say their protocol at the start; a worker or an engine of another protocol is refused there
("WorkerMismatch"), before any model loads.

Packing ("pack": true at the start, for a link far away; a pipe on the same computer sends raw bytes):
  "pcm16"  sound, floats in -1…1, as 16-bit integers (half the size; finer than a speaker plays)
  "png"    a picture, uint8 H x W (x C), as PNG: lossless, a fraction of the raw size
An array is packed only where its sender marks it (audio(), image()); every other array goes raw.
(The model server's own copy of the app's worker/protocol.py (server split phase 3): the server runs without the app's code.)
"""
import json, struct, threading, time

import numpy as np

PROTOCOL = 2
HEARTBEAT_S = 0.5
MAX_HEADER_BYTES = 1 << 20  # a header longer than this is not a message (stray text on the link: an SSH banner)
MAX_ARRAY_BYTES = 1 << 30   # nor is an array bigger than this (an hour of 24 kHz sound is 350 MB)


class Packed:
    """An array and how it may be packed for a far link ("pcm16", "png")."""
    __slots__ = ("array", "enc")

    def __init__(self, array, enc):
        self.array, self.enc = array, enc


def audio(a):
    """Sound (floats in -1…1): sent as 16-bit over a far link."""
    return Packed(a, "pcm16")


def image(a):
    """A picture (uint8 H x W or H x W x C): sent as PNG over a far link."""
    return Packed(a, "png")


def _pack(a, enc):
    """-> (spec, bytes) for array a packed as enc, or None if it can't be (then it goes raw)."""
    if enc == "pcm16" and a.dtype.kind == "f":
        data = np.rint(np.clip(np.nan_to_num(a), -1.0, 1.0) * 32767).astype("<i2").tobytes()  # NaN: silence
    elif enc == "png" and a.dtype == np.uint8 and (a.ndim == 2 or (a.ndim == 3 and a.shape[2] in (1, 3, 4))) and a.size:
        import cv2  # only where a picture is packed: the engine's process has it (the app), and so has the worker
        ok, buf = cv2.imencode(".png", a, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if not ok:
            return None
        data = buf.tobytes()
    else:
        return None
    return {"dtype": a.dtype.str, "shape": list(a.shape), "enc": enc, "bytes": len(data)}, data


def _unpack(spec, data):
    dtype, shape = np.dtype(spec["dtype"]), [int(n) for n in spec["shape"]]
    if any(n < 0 for n in shape):
        raise ValueError(f"not a message: an array of shape {shape}")
    _checked(dtype.itemsize * int(np.prod(shape, dtype=np.int64)))  # what it says it unpacks to, within the limit
    if spec["enc"] == "pcm16":
        return (np.frombuffer(data, "<i2").astype(np.float32) / 32767).astype(dtype).reshape(shape)
    if spec["enc"] == "png":
        import cv2
        a = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
        if a is None:
            raise ValueError("a picture that isn't a PNG")
        if a.size != int(np.prod(shape, dtype=np.int64)) or a.dtype != dtype:
            raise ValueError(f"not a message: a picture of {a.shape} {a.dtype} said to be {shape} {dtype}")
        return a.reshape(shape)
    raise ValueError(f"an array packed as {spec['enc']!r}, which this side doesn't know")


class LinkClosed(ConnectionError):
    """The stream can't carry more: its other end has gone, or a message before was cut off midway. (Only this
    means the link is gone: a connection error a model raises itself is the model's error.)"""


PIECE_BYTES = 1 << 13  # a message is written in pieces of this size, each one done is progress (Writer.sending): a far
                       # link slower than a piece per link deadline (8 KB / 2 s = 32 kbit/s) is taken for a stalled one


def send(stream, header, arrays=(), pack=False, progressed=None):
    """Write one message -> its size in bytes. arrays: numpy arrays, or Packed ones (audio(), image()):
    packed when pack is true, raw otherwise. progressed(): called after each piece written."""
    return write(stream, prepare(header, arrays, pack), progressed)


def prepare(header, arrays=(), pack=False):
    """A message made ready to write: (head bytes, parts). Whatever can fail without the stream (a value
    JSON can't carry, packing) fails here, before a byte is written."""
    specs, parts = [], []
    for a in arrays:
        packed = None
        if isinstance(a, Packed):
            a, enc = np.asarray(a.array), a.enc
            if pack:
                packed = _pack(a, enc)
        else:
            a = np.asarray(a)  # its shape as it is (a 0-d array too); tobytes() lays it out in C order
        spec, data = packed or ({"dtype": a.dtype.str, "shape": list(a.shape)}, a.tobytes())
        specs.append(spec)
        parts.append(data)
    head = json.dumps({**header, "arrays": specs}).encode()
    return struct.pack(">I", len(head)) + head, parts


def write(stream, message, progressed=None):
    head, parts = message
    try:
        stream.write(head)
        for data in parts:  # each on its own, in pieces: a big page is never copied once more
            view = memoryview(data)
            for at in range(0, len(view), PIECE_BYTES):
                stream.write(view[at:at + PIECE_BYTES])
                stream.flush()
                if progressed:
                    progressed()
        stream.flush()
    except (OSError, ValueError) as e:  # a closed pipe or file: the other end is gone
        raise LinkClosed(str(e)) from e
    return len(head) + sum(len(d) for d in parts)


class Writer:
    """send() for a stream that more than one thread writes to (a worker's heartbeat beside its model):
    one message at a time, never two interleaved."""

    def __init__(self, stream, pack=False):
        self.stream, self.pack, self.lock = stream, pack, threading.Lock()
        self.sending = None  # since when the message being written last made progress (None: not writing)
        self.broken = False  # a message was cut off midway (Ctrl-C mid-write): nothing more may follow it

    def send(self, header, arrays=()):
        message = prepare(header, arrays, self.pack)  # a value that can't go fails here, and the stream stays whole
        with self.lock:
            if self.broken:
                raise LinkClosed("a message before this one was cut off midway: the stream can't carry more")
            self.sending = time.monotonic()
            try:
                return write(self.stream, message, self._progressed)
            except BaseException:
                self.broken = True  # part of it may be on the stream: the next message would land inside it
                raise
            finally:
                self.sending = None

    def _progressed(self):
        self.sending = time.monotonic()


class Stamped:
    """A stream that calls on_bytes() whenever any bytes arrive, a whole message or a piece of one."""

    def __init__(self, stream, on_bytes):
        self.stream, self.on_bytes = stream, on_bytes

    def read(self, n):
        data = self.stream.read(n)
        if data:
            self.on_bytes()
        return data


def recv(stream):
    """-> (header, arrays), or None when the stream has ended between messages. ValueError for what isn't
    a message (a header or an array over its limit, a header that isn't JSON)."""
    size = _read(stream, 4, at_start=True)
    if size is None:
        return None
    length = struct.unpack(">I", size)[0]
    if length > MAX_HEADER_BYTES:
        raise ValueError(f"not a message: a header of {length} bytes (starts {size!r})")
    header = json.loads(_read(stream, length))
    arrays = []
    for spec in header.pop("arrays", []):
        if "enc" in spec:
            arrays.append(_unpack(spec, _read(stream, _checked(int(spec["bytes"])))))
            continue
        dtype, shape = np.dtype(spec["dtype"]), [int(n) for n in spec["shape"]]
        if any(n < 0 for n in shape):
            raise ValueError(f"not a message: an array of shape {shape}")
        data = _read(stream, _checked(dtype.itemsize * int(np.prod(shape, dtype=np.int64))))
        arrays.append(np.frombuffer(data, dtype).reshape(shape).copy())
    return header, arrays


def _checked(n):
    if not 0 <= n <= MAX_ARRAY_BYTES:
        raise ValueError(f"not a message: an array of {n} bytes")
    return n


def _read(stream, n, at_start=False):
    chunks, left = [], n
    while left:
        chunk = stream.read(left)
        if not chunk:
            if at_start and left == n:
                return None
            raise EOFError("the stream ended inside a message")
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)
