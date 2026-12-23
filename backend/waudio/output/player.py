"""Plays read-aloud speech on the default output device, piece after piece, and stops within one
block (50 ms) when asked. One player per reading; pieces are queued while earlier ones play. A piece
may come in chunks (a streaming voice model): chunks with the same index play as one piece. A
reading that ends by itself plays END_S of silence before the speaker closes, so the last word is
heard out; a stopped one ends at once.

It follows the system's output: a reading opens the output in use when it starts, and when the
output changes mid-reading (headphones connected, another output picked) the speaker is closed and
opened again on the new one, going on from the next block — what Chrome and Firefox do."""
import logging, queue, threading, time

import numpy as np

from .. import priority
from .. import audio as sound  # devices (audio.py); "audio" is a piece below
from ..engine.tts import PEAK_DB, soft_limit

log = logging.getLogger("waudio")
BLOCK_S = 0.05
DRY_S = 0.25              # waited longer than this for the next sound mid-reading: logged
PAUSE_IDLE_S = 2.0        # paused longer than this: the speaker is stopped until resume (no CPU, the computer may sleep)
LEAD_MAX_S = 3.0          # a newly opened output gets silence as long as its own delay, at most this, before the first
                          # sound (AirPlay: about 2 s; macOS needs about that to start it); a kept-open one none
KEEP_S = 120.0            # after a reading, its speaker is kept open (silence) this long by default ([read] keep_output_s)
MAX_DELAY_S = 5.0         # the most an output's own delay is followed (AirPlay: about 2 s)
FOLLOW_S = 0.5            # how often a reading asks which output the system uses
END_S = 0.4               # silence after a reading's last sound: the speaker closes in it, not on the last word
FADE_S = 0.008            # a voice that stops on a loud sample is brought down to silence over this (no click)
UNITY = 0.5               # the volume setting that plays pieces at their levelled loudness
LIMIT = 10 ** (PEAK_DB / 20)  # peaks never above -1 dBFS, however loud the volume


def loudness(audio, volume):
    """Volume 0.5 = as levelled, 1.0 = twice that; peaks above LIMIT are rounded off (the same
    soft limiter as levelling) so loud never crackles."""
    return soft_limit(np.asarray(audio, dtype=np.float32) * (float(volume) / UNITY), LIMIT)


class Player:
    def __init__(self, sample_rate, volume=0.5, on_piece=None, on_done=None, stream_factory=None, output_device=None):
        """on_piece(index) when a piece starts to be heard: its first block written, plus the output's own delay
        (the stream's latency: about 2 s on AirPlay, a few ms on this Mac's speakers), so the pill and the text
        follow the voice, never ahead of it; never after a stop or the end. on_done(stopped, error) once, after the
        last piece, a stop, or a failure (error: the exception, e.g. no output device; else None). stream_factory(sample_rate) -> an object with write(block), start(), abort(),
        close(): a sounddevice OutputStream unless a test passes a fake. output_device() -> the
        system's output now (platforms.output_fingerprint, else output_device, for a real speaker; a fake
        speaker follows none)."""
        self.rate, self.volume = sample_rate, volume
        self.on_piece, self.on_done = on_piece or (lambda i: None), on_done or (lambda *a: None)  # (stopped, error)
        self.keep_s = 0.0  # after the end (or a stop), keep the speaker open this long playing silence (audio.keep)
        self.opened_on = None  # the output the speaker was opened on (a follow held off by a dictation leaves it there)
        self.real = stream_factory is None  # the device itself: its list is read again before opening
        self.stream_factory = stream_factory or _sounddevice_stream
        self.output_device = output_device or (_system_output if self.real else (lambda: None))
        self.pieces = queue.Queue()
        self.stopped = threading.Event()
        self.going = threading.Event()  # cleared while paused: no block is written
        self.going.set()
        self.over = False  # stopped, or done: an announcement still waiting for its sound is dropped
        self.delay = 0.0  # the output's own delay, as last read (the end waits it out: the sound is still coming; an
        # output switched away from was stopped, its sound with it)
        self.shown = -1  # the last piece announced: an earlier one (a longer delay before a switch) is never shown after it
        self.say_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def add(self, index, audio):
        """A piece, or the next chunk of piece index."""
        self.pieces.put((index, audio))

    def finish(self):
        """No more pieces: end after the queued ones."""
        self.pieces.put(None)

    def stop(self):
        self.stopped.set()
        self.going.set()  # a paused reading ends too
        self.pieces.put(None)

    def pause(self):
        """Hold mid-sentence: the next block isn't written until resume (the device plays out the
        one it has, ~50 ms)."""
        self.going.clear()

    def resume(self):
        self.going.set()

    @property
    def paused(self):
        return not self.going.is_set()

    def _open(self):
        """A started speaker on the system's output now; also the output it is on. One kept open after the last
        reading, if it is on that output, is used as it is; a newly opened one first gets silence as long as its own
        delay (an AirPlay output starts only after about that: the first words would be lost)."""
        device = self.output_device()
        kept = sound.take_kept(self.rate, device)
        if kept is not None:  # started again after a stop moments ago: the rest of its start-up still to wait
            stream, started = kept
            self.opened_on = device
            self._lead_in(stream, 0.0 if started is None else self._lead(stream) - (time.monotonic() - started))
            return stream, device
        def make():
            s = self.stream_factory(self.rate)
            try:
                s.start()
            except Exception:
                try:
                    s.close()  # the one that failed: never left open
                except Exception:
                    pass
                raise
            return s
        if self.real:
            sound.refresh_if_idle()  # PortAudio keeps the default it read: a new one is opened only after this
        stream = sound.open_stream(make)  # devices changed (a headset): read them again, once
        self.opened_on = device  # the output this stream is on (kept with it: never another's)
        self._lead_in(stream, self._lead(stream))
        return stream, device

    @staticmethod
    def _lead(stream):
        """How long a newly started output needs before it plays: its own delay, at most LEAD_MAX_S."""
        try:
            return min(max(float(getattr(stream, "latency", 0) or 0), 0.0), LEAD_MAX_S)
        except (TypeError, ValueError):
            return 0.0

    def _lead_in(self, stream, seconds):
        """Silence for seconds (whole blocks, never short of it). If the output fails meanwhile, this stream is
        closed and counted closed here (the caller never got it) and the failure goes on."""
        if seconds <= 0.001:
            return
        quiet = np.zeros((int(self.rate * 0.05), 1), np.float32)
        try:
            for _ in range(int(np.ceil(seconds / 0.05 - 1e-9))):
                if self.stopped.is_set():
                    break
                stream.write(quiet)
        except Exception:
            try:
                stream.abort()
                stream.close()
            except Exception:
                pass
            sound.closed()
            raise

    def _follow(self, stream, device):
        """The system's output changed: (stream, device) on the new one, or the same if it didn't —
        or if a dictation holds the microphone, as the device list can't be read again under it."""
        now = self.output_device()
        if now is None or now == device:
            return stream, device
        if sound.others_open():
            log.info("read aloud: the output changed while dictating; this reading stays where it is")
            return stream, now  # asked once per change; the next reading follows
        try:
            stream.abort()  # not stop(): it can wait on a device that has gone away
            stream.close()
        except Exception:
            pass
        sound.closed()
        self.stream = None  # closed: if the new one fails to open, nothing is closed twice
        self.stream, device = self._open()
        log.info("read aloud: the output changed; going on there")
        return self.stream, device

    def _announce(self, index):
        """on_piece(index) once its sound is heard: after the output's delay (the stream's latency)."""
        try:
            delay = float(getattr(self.stream, "latency", 0) or 0)
        except (TypeError, ValueError):
            delay = 0.0
        delay = self.delay = min(max(delay, 0.0), MAX_DELAY_S)

        def say():
            with self.say_lock:
                if self.over or self.stopped.is_set() or index <= self.shown:
                    return
                self.shown = index
            self.on_piece(index)
        if delay < 0.005:
            return say()
        t = threading.Timer(delay, say)
        t.daemon = True
        t.start()

    def _hold(self):
        """Paused: hold. A short pause keeps the speaker going; past PAUSE_IDLE_S it is stopped, so a paused
        reading costs no CPU and doesn't keep the computer awake, and started again on resume (the same
        stream; if it can't start, e.g. the device is gone, a new one opens on the output there is now:
        -> that output, else None)."""
        if self.going.wait(PAUSE_IDLE_S) or self.stream is None:
            self.going.wait()
            return
        try:
            self.stream.stop()
        except Exception:
            self.going.wait()
            return
        log.info("read aloud: paused a while; the speaker is stopped")
        self.going.wait()
        if self.stopped.is_set():
            return
        try:
            self.stream.start()
        except Exception:
            try:
                self.stream.close()
            except Exception:
                pass
            sound.closed()
            self.stream = None
            self.stream, device = self._open()
            return device

    def _run(self):
        priority.urgent_thread()  # the sound itself: a late block is a gap
        self.stream, error = None, None
        device, asked = None, 0.0
        due = [None]  # a piece to announce once its first block is written (after any pause before it)

        def write(a):  # in blocks: a pause holds between them, a stop ends after the one in flight
            nonlocal device, asked
            n = int(self.rate * BLOCK_S)
            for i in range(0, len(a), n):
                if not self.going.is_set():
                    device = self._hold() or device  # paused: hold here, then go on from this very block
                if self.stopped.is_set():
                    return
                if time.monotonic() - asked >= FOLLOW_S:
                    asked = time.monotonic()
                    self.stream, device = self._follow(self.stream, device)
                self.stream.write(a[i:i + n].reshape(-1, 1))
                if due[0] is not None:
                    self._announce(due[0])  # its sound is on its way now: heard after the output's delay
                    due[0] = None
        try:
            playing, ended, last = None, None, 0.0
            while not self.stopped.is_set():
                item = self.pieces.get()
                if item is None or self.stopped.is_set():
                    break
                index, audio = item
                if ended is not None and (waited := time.monotonic() - ended) > DRY_S:
                    log.info(f"read aloud: waited {waited:.1f}s for the next sound (piece {index + 1})")
                if self.stream is None:
                    self.stream, device = self._open()
                    asked = time.monotonic()
                if index != playing:
                    playing = index
                    due[0] = index
                a = loudness(audio, self.volume)
                write(a)
                if len(a):
                    last = float(a[-1])
                ended = time.monotonic()
            if self.stream is not None and not self.stopped.is_set():  # ended by itself: let the last word ring out
                fade = np.linspace(last, 0, int(self.rate * FADE_S) + 2, dtype=np.float32)[1:-1] if last \
                    else np.zeros(0, np.float32)  # not []: that makes the end float64, which the speaker refuses
                write(np.concatenate([fade, np.zeros(int(self.rate * END_S), np.float32)]))
        except Exception as e:  # no device, device gone, …: the reader is told
            error = e
        finally:
            if error is None and not self.stopped.is_set() and self.delay >= 0.005:
                self.stopped.wait(self.delay)  # its last sound is still on its way (AirPlay): done once it is heard
            self.over = True  # (before on_done: a piece's late announcement never comes after it)
            stream = self.stream
            if stream is not None and error is None and self.keep_s > 0:  # (audio.keep refuses if another is open)
                try:  # kept open, playing silence: the next reading starts at once with nothing cut
                    started = None
                    if self.stopped.is_set():
                        stream.abort()  # (a stop is heard at once: what was queued goes)
                        stream.start()
                        started = time.monotonic()
                    if sound.keep(stream, self.rate, self.opened_on, self.keep_s, self.output_device, started):
                        stream = None
                except Exception:
                    pass
            if stream is not None:
                try:
                    stream.abort() if self.stopped.is_set() else stream.stop()
                    stream.close()
                except Exception:
                    pass
                sound.closed()
            self.on_done(self.stopped.is_set(), error)


def _system_output():
    """What a reading follows: the output's fingerprint (its id, sample rate and format: a Bluetooth
    headset keeps its id while it settles after connecting or switches to call mode for its
    microphone, and a stream opened before that misses the change, e.g. its volume buttons), else
    its id."""
    try:
        from .. import platforms
        fingerprint = getattr(platforms, "output_fingerprint", lambda: None)()
        return fingerprint if fingerprint is not None else getattr(platforms, "output_device", lambda: None)()
    except Exception:  # a platform that can't tell: follow from the next reading only
        return None


def _sounddevice_stream(rate):
    return sound.sd.OutputStream(samplerate=rate, channels=1, dtype="float32", blocksize=int(rate * BLOCK_S))
