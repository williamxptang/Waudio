"""The engine's stand-ins for a model: the same calls as a runner (engine/models), as TtsEngine
(engine/tts.py) and as a page reader (engine/ocr/page.py), answered by a model worker. Loading starts
the worker; unloading ends it. over_network: the worker is far away (worker/client.py): sound and pages
then cross packed (16-bit, PNG).
"""
import threading

import numpy as np

from ..budget import estimate, room
from ..engine import tts
from ..engine.safeguards import STOP_RULES
from . import protocol
from .client import Worker, WorkerError

STOP_NAMES = {check: name for name, check in STOP_RULES.items()}


class RemoteRunner:
    """models.load's runner: a runner module's Runner, in a worker process."""

    def __init__(self, name, model, cmd=None, over_network=False):
        self.worker = Worker({"kind": "asr", "runner": name, "model": str(model)}, cmd=cmd, over_network=over_network)

    @property
    def alive(self):
        return self.worker.alive

    cancellable = True  # Engine.transcribe passes should_cancel: a stop reaches the worker at once

    def transcribe(self, audio, language, max_tokens, context, should_stop, prefix="", strict=False, draft="",
                   on_partial=None, should_cancel=None):
        """should_stop: one of engine/safeguards STOP_RULES. It crosses by name and runs beside the model,
        so a far worker stops as soon as a near one would, with no round trip per check. on_partial(text so
        far): called as the model writes (at its stop checks), ahead of the answer; None: nothing is sent."""
        if should_stop not in STOP_NAMES:
            raise ValueError(f"a stop check the model worker doesn't know ({should_stop!r}): add it to engine/safeguards STOP_RULES")
        value, _ = self.worker.call(
            "transcribe", {"language": language, "max_tokens": max_tokens, "context": context, "prefix": prefix,
                           "strict": strict, "draft": draft, "stop": STOP_NAMES[should_stop], "partial": on_partial is not None},
            [protocol.audio(np.asarray(audio, np.float32))],
            events={"partial": lambda args, _: on_partial(args["text"])} if on_partial else None,
            should_cancel=should_cancel)
        return tuple(value)

    def rollback(self, raw, tokens=5):
        return self.worker.call("rollback", {"raw": raw, "tokens": tokens})[0]

    def close(self):
        self.worker.close()


class RemoteTts:
    """TtsEngine for reader.py, its model in a worker process. Voices are looked up here (files only);
    the worker does the rest of speak() with the same TtsEngine code."""

    def __init__(self, cfg, cmd=None, over_network=False):
        self.cfg = cfg  # the [read] table of config.toml, shared with the app (changes apply live)
        self.cmd = cmd  # how to start the worker (None: client.command())
        self.over_network = over_network
        self.worker = None
        self.loaded_model = None
        self.lock = threading.Lock()  # the reader and the hub may both load or unload it
        self.budget = None  # the app's memory budget (budget.py), asked before a load; None: no check
        self.busy = 0  # speeches under way: release() leaves the model alone
        self.busy_lock = threading.Lock()
        self.options = lambda model: {}  # model path -> the owner's sampling for it (app.py sets it; read each call)

    @property
    def loaded(self):
        return self.worker is not None and self.worker.alive

    @property
    def sample_rate(self):
        return self.worker.info["sample_rate"] if self.loaded else 24000

    @property
    def streams(self):
        return self.loaded and tts.streams(self.worker.info["is_breeze"], self.cfg)

    def voice(self, name=None):
        return tts.configured_voice(self.cfg, name)

    def load(self):
        with self.lock:
            swapped = bool(self.worker and (self.loaded_model != self.cfg["model"] or not self.worker.alive))
            if swapped:
                self._unload()
            if not self.worker:
                with room(self.budget, "tts", lambda: estimate(self.cfg["model"]), swapped):
                    self.worker = Worker({"kind": "tts", "cfg": dict(self.cfg)}, cmd=self.cmd, over_network=self.over_network)
                    self.loaded_model = self.cfg["model"]

    def unload(self):
        with self.lock:
            self._unload()

    def release(self):
        """Unload if idle, never waiting (the memory budget) -> whether it did."""
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if not self.worker or self.busy:
                return False
            self._unload()
            return True
        finally:
            self.lock.release()

    def _unload(self):
        if self.worker:
            self.worker.close()
            self.worker = None
            self.loaded_model = None

    def speak(self, text, should_stop=lambda: False, voice=None, persona_text=None, on_chunk=None, speed=1.0, sampling=None):
        """TtsEngine.speak, in the worker (sampling: a caller's own for this reading, over the owner's options). should_stop is checked here (every POLL_S and after each chunk):
        once true the worker is told to stop, and no chunk after it is played. A worker that has died
        (WorkerDied) took the model with it: loaded is then False, and the next piece loads it again."""
        with self.busy_lock:
            self.busy += 1
        try:
            self.load()
            events = {"chunk": lambda args, arrays: on_chunk(arrays[0])} if on_chunk else {}
            _, (audio,) = self.worker.call("speak", {"text": text, "voice": voice, "persona_text": persona_text,
                                                     "mood": isinstance(persona_text, tts.Moody),  # a str subclass: lost in the pipe
                                                     "speed": speed, "cfg": dict(self.cfg), "stream": on_chunk is not None,
                                                     "options": {**self.options(self.cfg.get("model", "")), **(sampling or {})}},
                                           events=events, should_cancel=should_stop)
        except WorkerError as e:
            if type(e).__name__ == "VoiceMissing":
                raise tts.VoiceMissing(str(e)) from None
            raise
        finally:
            with self.busy_lock:
                self.busy -= 1
        return audio


class RemoteOcr:
    """A page reader (engine/ocr/page.py) for one OCR setup (engine/ocr SETUPS), in a worker process.
    The worker reports after each block, so a long page never looks like a hung worker."""

    def __init__(self, setup, models_dir, cmd=None, reader=None, over_network=False):
        """reader: the custom setup's page reader folder (engine/ocr chosen)."""
        self.worker = Worker({"kind": "ocr", "setup": setup, "models_dir": str(models_dir), "reader": reader}, cmd=cmd,
                             over_network=over_network)

    @property
    def alive(self):
        return self.worker.alive

    def read(self, page, progress=lambda info: None, route=None, should_stop=None):
        """page: H x W x 3 uint8 BGR -> the page result (engine/ocr/page.py). route: its fast mode's
        TAU (page readers only), or None. should_stop(): once true the reading gives up after the block in
        hand and CallCancelled (a WorkerError) is raised."""
        value, _ = self.worker.call("read", {"route": route}, [protocol.image(np.ascontiguousarray(page, np.uint8))],
                                    events={"progress": lambda args, _: progress(args)}, should_cancel=should_stop)
        return value

    def close(self):
        self.worker.close()
