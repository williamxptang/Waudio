"""Sound devices: the microphone (input/microphone.py), Run checks' microphone test and read aloud's
speaker (output/player.py) open their streams through here.

PortAudio (sounddevice) reads the list of devices once. After a device comes or goes — a Bluetooth
headset connected or taken off — opening the default it remembers fails (e.g. PaErrorCode -9986)
until the list is read again. Reading it again closes every open stream, so it is done only while
none is open: `opened` counts them, and `open_stream` re-reads the list and tries once more when an
open fails and nothing else is playing or recording.

PortAudio also keeps the default it read: a new default (headphones connected, another output picked
in Control Center) opens nothing new until the list is read again. So read aloud reads it again
before each reading and, mid-reading, closes its speaker and reopens it when the system's output
changes (output/player.py), as Chrome and Firefox do.

A reading's speaker can be kept open after it ends, playing silence (keep / take_kept, [read] keep_output_s): an
AirPlay or Bluetooth output that sleeps or has to start again loses the first seconds of the next reading. Anything
else opening a stream (a dictation's microphone, a check) or re-reading the devices closes it first: it never holds
up anything."""
import logging, threading, time

import numpy as np

import sounddevice as sd

log = logging.getLogger("waudio")
_lock = threading.Lock()
_open = 0  # streams open now (microphone, speaker, a check)


class _Kept:
    """A speaker kept open after a reading, writing silence until its time is up, the output changes, or it is taken
    or let go."""
    BLOCK_S = 0.05

    def __init__(self, stream, rate, device, seconds, output_device, started=None):
        self.stream, self.rate, self.device, self.started = stream, rate, device, started
        self.until, self.output_device = time.monotonic() + seconds, output_device
        self.done = threading.Event()  # set: stop writing (taken, or let go)
        self.failed = False  # a write failed (the device went away): never handed on
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        quiet, asked = np.zeros((int(self.rate * self.BLOCK_S), 1), np.float32), time.monotonic()
        try:
            while not self.done.is_set() and time.monotonic() < self.until:
                if time.monotonic() - asked >= 0.5:  # another output chosen: this one is no use any more
                    asked = time.monotonic()
                    if self.output_device() != self.device:
                        break
                self.stream.write(quiet)
        except Exception:  # the device went away
            self.failed = True
        if not self.done.is_set():
            release_kept(self)


_kept = None  # the speaker kept open, or None


def keep(stream, rate, device, seconds, output_device, started=None):
    """Keep this started speaker (on output device; started: when it was started again, None if it has been playing
    all along) open for seconds, playing silence; its count stays open until it is closed. -> False, and nothing
    kept, if another stream is open (a new reading or a dictation began meanwhile: the caller closes it)."""
    global _kept
    with _lock:
        if _open - 1 - (_kept is not None) > 0:
            return False
        old, _kept = _kept, _Kept(stream, rate, device, seconds, output_device, started)
    if old is not None:  # (two readings ending at once: the older one goes)
        old.done.set()
        _close(old)
    return True


def take_kept(rate, device):
    """The speaker kept open, if it is at this rate on this output: -> (its stream, still counted open; when it was
    started again or None), else None (and one that doesn't fit is closed)."""
    global _kept
    with _lock:
        k, _kept = _kept, None
    if k is None:
        return None
    k.done.set()
    k.thread.join(1.0)
    if k.thread.is_alive() or k.failed or k.rate != rate or k.device != device:
        _close(k)
        return None
    return k.stream, k.started


def release_kept(only=None):
    """Close the speaker kept open (only: just that one, if it is still the one kept)."""
    global _kept
    with _lock:
        k = _kept
        if k is None or (only is not None and k is not only):
            return
        _kept = None
    k.done.set()
    if k.thread is not threading.current_thread():
        k.thread.join(1.0)
    _close(k)


def _close(k):
    try:
        k.stream.abort()
        k.stream.close()
    except Exception:
        pass
    closed()


def refresh_if_idle():
    """Read the device list again, if no stream is open. -> True if it did."""
    release_kept()  # a kept speaker never holds up a re-read
    with _lock:
        if _open:
            return False
        try:
            sd._terminate()
            sd._initialize()
        except Exception as e:  # PortAudio itself is unwell: the open that follows says so
            log.warning(f"audio: re-reading the devices failed ({type(e).__name__})")
        return True


def open_stream(make):
    """make() -> a started stream (or a finished blocking recording). It counts as open from the
    moment it starts opening, so nothing re-reads the devices under it. If it fails because the
    devices changed, read them again (when nothing else is open) and try once more. The caller
    calls closed() when done with it."""
    global _open
    release_kept()  # anything else opening goes first (a dictation's microphone; a reading takes it with take_kept)
    for attempt in (1, 2):
        with _lock:
            _open += 1
        try:
            return make()
        except Exception as e:
            closed()
            if attempt == 2 or not isinstance(e, sd.PortAudioError) or not refresh_if_idle():
                raise
            log.info(f"audio: devices changed? read them again ({e})")


def others_open():
    """Is a stream open besides the caller's own one (a dictation's microphone)?"""
    with _lock:
        return _open > 1


def closed():
    with _lock:
        global _open
        _open = max(0, _open - 1)
