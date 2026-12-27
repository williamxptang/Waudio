"""The language model on this Mac as the app sees it (Settings → Model → LLM → This Mac): load, unload, ask.

The model runs in a worker process of its own (qwen4.py), on the copy of oMLX's engine in the data folder
(packaging/macos/copy_llm_engine.py makes it). The process starts under macOS's sandbox: no network, and it can
write only into its own temp folder, /dev and the system's per-user cache (compiled graphics code). So what the
model is given can't leave this Mac, whatever the engine's code does. It is told to keep nothing on disk either; tried
with real sessions, those folders hold only the model's own small code files afterwards. And after every session it
forgets what it has read (the model stays loaded).
"""
import logging, os, threading, time
from pathlib import Path

import numpy as np

from .. import NAME, platforms as osd
from ..budget import NoRoom, estimate, room
from ..worker.client import CLOSE_WAIT_S, Worker, WorkerDied, WorkerError, WorkerMismatch
from . import Answer, Trouble, models
from .options import option

SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "TMP")) (subpath "/dev") (subpath "/private/var/folders"))
"""
STOP_EVERY_S = 0.02  # how often a call waiting behind another looks whether it was told to stop
SETTINGS = "Settings → Model → LLM → This Mac"
THINKING_TOKENS = 2000  # most it may think, on top of its answer

log = logging.getLogger("waudio")


def engine_dir():
    """Where the engine is (WAUDIO_LLM_ENGINE: another folder, for tests)."""
    return Path(os.environ.get("WAUDIO_LLM_ENGINE") or osd.data_dir() / "mac-driver" / "engine").expanduser()


def engine_paths(root):
    """-> (its Python, its libraries), laid out as in oMLX's Resources."""
    return (root / "Python" / "cpython-3.11" / "bin" / "python3",
            root / "Python" / "framework-mlx-base" / "lib" / "python3.11" / "site-packages")


def installed(root):
    python, site = engine_paths(root)
    return (root / "omlx").is_dir() and site.is_dir() and os.access(python, os.X_OK)


def command(root, tmp):
    """(argv, extra env) that start the worker, sandboxed. tmp: the one folder of its own it may write (a real path:
    the sandbox compares those)."""
    if not os.access(SANDBOX, os.X_OK):
        raise Trouble("This Mac can't keep the model off the network (sandbox-exec is missing), so it isn't started.")
    python, site = engine_paths(root)
    # (without the app's own Python's variables: they would make oMLX's Python look for the app's libraries)
    # a crash's Python stacks go to the log through stderr: it may not write the usual trace file
    argv = ["/usr/bin/env", "-u", "__PYVENV_LAUNCHER__", "-u", "PYTHONHOME", "-u", "WAUDIO_CRASH_LOG",
            SANDBOX, "-D", f"TMP={tmp}", "-p", PROFILE, str(python), "-m", "waudio.mac_driver.qwen4"]
    env = {"PYTHONPATH": f"{root}{os.pathsep}{site}", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPYCACHEPREFIX": "", "PYTHONFAULTHANDLER": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "HF_HOME": f"{tmp}/huggingface", "HF_MODULES_CACHE": f"{tmp}/modules", "TMPDIR": str(tmp),
           "TIKTOKEN_CACHE_DIR": f"{tmp}/tiktoken", "OMLX_BASE_PATH": f"{tmp}/omlx"}
    return argv, env


def wire(messages):
    """-> (messages without their pictures' bytes, the pictures as arrays beside them)."""
    pictures = []

    def part(p):
        if p["type"] != "picture":
            return p
        pictures.append(np.frombuffer(p["jpeg"], np.uint8))
        return {**{k: v for k, v in p.items() if k != "jpeg"}, "n": len(pictures) - 1}
    return [{**m, "content": m["content"] if isinstance(m["content"], str) else [part(p) for p in m["content"]]}
            for m in messages], pictures


class StartingWorker(Worker):
    """A Worker that hands itself out while it still loads, so that an unload can end it then."""

    def __init__(self, start, cmd, started):
        self.started = started
        super().__init__(start, cmd=cmd)

    def _send(self, header, arrays=()):
        if header["op"] == "start":  # the process runs; what follows waits for its model
            self.started(self)
        return super()._send(header, arrays)


def size(model, cache_gb):
    """What it takes (GiB): its weights, and the text already read that its worker keeps in memory ([llm] cache_gb)."""
    weights = estimate(model)
    return weights + cache_gb if weights else 0.0


class Load:
    """One load, running in a thread of its own."""

    def __init__(self, model, cache_gb):
        self.model = model  # its folder
        self.cache_gb = cache_gb  # as it is loaded: a later edit counts from the next load
        self.done = threading.Event()
        self.cancelled = False  # an unload came: its worker is ended
        self.worker = None  # as soon as its process runs
        self.error = None


class LocalLlm:
    """The contract's Llm (mac_driver/__init__.py). cfg: the live [llm] table: a changed model, fast_reading
    or one of options.py's last four counts from the next load, the others from the next answer."""

    def __init__(self, cfg, clock=time.monotonic):
        self.cfg, self.clock = cfg, clock
        self.budget = None  # the app's memory budget (budget.py), asked before a load; None: no check
        self.worker = None
        self.model = ""  # the folder of the worker's model
        self.cache_gb = 0  # and what it was loaded with
        self.job = None  # the newest Load
        self.unloads = 0  # a call made before an unload doesn't load again after it
        self.problem = ""  # why the last load failed, in the owner's words
        self.memory_gb = None
        self.setup = {}  # what the worker says it was set up with
        self.used = clock()
        self.lock = threading.Lock()  # one call to the worker at a time
        self.guard = threading.Lock()  # worker, job, unloads: held for moments only, never while anything loads or answers
        self.keep_awake = self.is_awake = False  # as asked for, and as the worker was told
        self.changed = lambda: None  # told when it is loading, loaded or unloaded (the menu); from any thread
        self.to_forget = False  # a session ended: what the worker has read goes before anything else is asked

    def size(self):
        """What the loaded one takes (GiB): "In use"."""
        return size(self.model, self.cache_gb)

    @property
    def loaded(self):
        worker = self.worker
        return worker is not None and worker.alive

    @property
    def loading(self):
        job = self.job
        return job is not None and not job.done.is_set() and not job.cancelled

    def load(self):
        job = self._begin()
        if job:
            job.done.wait()
            if job.error:
                raise job.error

    def unload(self):
        """A load under way is ended at once, not waited for."""
        with self.guard:
            self.unloads += 1
            job, self.job = self.job, None
            if job:
                job.cancelled = True
            starting = job.worker if job and not job.done.is_set() else None
        if starting:
            starting.kill_group()
            job.done.wait(CLOSE_WAIT_S)
        with self.lock:
            self._drop(self.worker)
            self.problem = ""

    def read(self, messages, stop=None):
        self._call("read", messages, {"thinking": option(self.cfg, "thinking")}, None, stop)

    def stream(self, messages, on_text=None, stop=None, max_tokens=None, think=True):
        """max_tokens: None = the owner's "Longest answer". think=False: an easy question, no thinking whatever the setting."""
        how = {k: option(self.cfg, k) for k in ("thinking", "temperature", "top_p", "top_k")}
        if not think:
            how["thinking"] = "off"
        return self._call("stream", messages, {**how, "max_tokens": max_tokens or option(self.cfg, "answer_tokens"),
                                               "thinking_tokens": THINKING_TOKENS}, on_text, stop)

    def awake(self, on):
        """A session begins (on) or ended: kept warm meanwhile, and what was said and shown in it is forgotten after it.
        Returns at once: the worker is told when no call is running -> the thread that tells it."""
        self.keep_awake = bool(on)
        if not on:
            self.used = self.clock()  # the end of a session is a use
            self.to_forget = True
        thread = threading.Thread(target=self._tell_awake, daemon=True)
        thread.start()
        return thread

    def snapshot(self):
        loaded, job = self.loaded, self.job  # (read once: another thread changes them)
        loading = job is not None and not job.done.is_set() and not job.cancelled
        model = self.model if loaded else job.model if loading else ""  # really there, not just chosen
        return {"loaded": loaded, "loading": loading, "problem": self.problem, "engine": installed(engine_dir()),
                "model": model, "memory_gb": self.memory_gb if loaded else None,
                "cannot_compress": bool(loaded and self.setup.get("cannot_compress"))}

    def idle(self):
        """Called about once a minute: unloads a model left unused."""
        minutes = self.cfg.get("unload_after_minutes", 30)
        if not minutes or self.keep_awake or not self.lock.acquire(blocking=False):
            return
        try:
            if self.worker and not self.keep_awake and self.clock() - self.used >= minutes * 60:
                self._drop(self.worker)
        finally:
            self.lock.release()

    def release(self):
        """Unload if idle (the memory budget) -> whether it did: never during a session, an answer or a load."""
        if self.keep_awake or not self.lock.acquire(blocking=False):
            return False
        try:
            if not self.worker or self.keep_awake:
                return False
            self._drop(self.worker)
            return True
        finally:
            self.lock.release()

    @property
    def idling(self):
        """Loaded and nothing using it: what release() would do, without doing it."""
        return self.loaded and not self.keep_awake and not self.lock.locked()

    # --- loading

    def _begin(self, unloads=None):
        """-> the Load to wait for, or None: loaded already, or unloaded since `unloads` was read."""
        with self.guard:
            if self.loaded or unloads not in (None, self.unloads):
                return None
            if self.loading:
                return self.job
            chosen = self.cfg.get("model", "")
            job = self.job = Load(str(Path(chosen).expanduser()) if chosen else "", option(self.cfg, "cache_gb"))
            dead, self.worker = self.worker, None
        if dead:
            dead.close()
        self.changed()
        threading.Thread(target=self._run_load, args=(job,), daemon=True, name="llm-load").start()
        return job

    def _run_load(self, job):
        def started(worker):
            with self.guard:
                job.worker = worker
                if job.cancelled:
                    worker.kill_group()
        worker = None
        try:
            with room(self.budget, "llm", lambda: size(job.model, job.cache_gb)):
                worker = self._start(job.model, started, job.cache_gb)
                with self.guard:
                    if not job.cancelled:
                        self.memory_gb, self.setup = worker.info.get("memory_gb"), worker.info
                        self.used, self.problem, self.is_awake = self.clock(), "", False
                        self.to_forget = False  # (it has read nothing yet)
                        self.model, self.worker, worker = job.model, worker, None
                        self.cache_gb = job.cache_gb
        except Exception as e:
            if isinstance(e, NoRoom):
                e = Trouble(str(e))  # its sentence, as mac-driver shows one
            if not job.cancelled:  # (an ended load fails, as it should)
                job.error = e
                self.problem = str(e)
        finally:
            if worker:
                worker.close()
            job.done.set()
            self.changed()
        self._tell_awake()

    def _start(self, chosen, started, cache_gb):
        root = engine_dir()
        if not installed(root):
            raise Trouble("The model engine isn't set up yet. Copy it from the oMLX app: see packaging/macos/README.md.")
        folder = Path(chosen)
        model = models.look(folder) if chosen else None
        if model is None:
            raise Trouble(f"There is no model at {chosen or '(none chosen)'}. Choose one in {SETTINGS}.")
        if model["why"]:
            raise Trouble(f"{model['name']} can't run here. {model['why']} Choose another in {SETTINGS}.")
        data = osd.data_dir() / "mac-driver"
        try:
            (data / "tmp").mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.error(f"the language model's folder: {e}")
            raise Trouble(f"{NAME} can't make its folder for the language model. Check that the disk has room.") from None
        start = {"kind": "llm", "model": str(folder), "fast_reading": bool(self.cfg.get("fast_reading", True)),
                 **{k: option(self.cfg, k) for k in ("draft", "compress_bits", "fast_reading_from")}, "cache_gb": cache_gb,
                 "never": str(data / "never")}  # outside what it may write: nothing can be cached there
        try:
            return StartingWorker(start, command(root, (data / "tmp").resolve()), started)
        except (WorkerDied, WorkerError, WorkerMismatch, OSError) as e:
            log.error(f"the language model didn't start: {e}")
            raise Trouble(f"The language model didn't start. {NAME}'s log says why.") from None

    # --- with the lock held

    def _drop(self, worker):
        """Close this worker, and forget it if it is still ours."""
        if not worker:
            return
        with self.guard:
            if self.worker is worker:
                self.worker, self.memory_gb, self.is_awake = None, None, False
        worker.close()
        self.changed()

    def _call(self, method, messages, args, on_text, stop):
        stop = stop or (lambda: False)
        unloads = self.unloads
        while not self.lock.acquire(timeout=STOP_EVERY_S):
            if stop():
                return Answer("", stopped=True)
        try:
            if stop():
                return Answer("", stopped=True)
            self._forget()
            job = self._begin(unloads)
            if job:  # the load goes on if this call is stopped
                while not job.done.wait(STOP_EVERY_S):
                    if stop():
                        return Answer("", stopped=True)
                if job.error:
                    raise job.error
            worker = self.worker
            if worker is None or unloads != self.unloads:  # unloaded meanwhile
                return Answer("", stopped=True)
            self._send_awake()
            messages, pictures = wire(messages)
            events = {"text": lambda a, _: on_text(a["text"])} if on_text else None
            try:
                value, _ = worker.call(method, {"messages": messages, **args}, pictures, events=events, should_cancel=stop)
            except WorkerDied as e:
                log.error(f"the language model's worker is gone: {e}")
                self._drop(worker)
                if unloads != self.unloads:
                    return Answer("", stopped=True)
                raise Trouble("The language model stopped unexpectedly. It loads again at the next try.") from None
            except WorkerError as e:
                log.error(f"the language model: {e}")
                raise Trouble("The language model couldn't answer that. Try again.") from None
            self.used = self.clock()
            self.memory_gb = value.pop("memory_gb", self.memory_gb)
            return Answer(**value)
        finally:
            self.lock.release()

    def _tell_awake(self):
        with self.lock:
            self._forget()
            self._send_awake()

    def _forget(self):
        """After a session: the worker drops what it has read. One that can't is closed, which forgets it too."""
        worker = self.worker
        if not self.to_forget or worker is None or not worker.alive:
            return
        self.to_forget = False
        try:
            self.memory_gb = worker.call("forget")[0]["memory_gb"]
        except (WorkerDied, WorkerError) as e:
            log.warning(f"the language model couldn't forget the session, so it is unloaded: {e}")
            self._drop(worker)

    def _send_awake(self):
        worker, on = self.worker, self.keep_awake
        if worker is None or not worker.alive or self.is_awake == on:
            return
        try:
            worker.call("awake", {"on": on})
            self.is_awake = on
        except (WorkerDied, WorkerError) as e:
            log.warning(f"the language model couldn't be kept awake: {e}")
