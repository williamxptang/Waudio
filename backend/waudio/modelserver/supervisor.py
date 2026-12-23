"""All engines of the model server: start one only if the ledger admits it, stop, unload, load, watch them, and keep
a status file that says, in plain words, what each engine is doing and why.

Locks: the supervisor's lock covers only admission (the ledger's answer, which may run nvidia-smi, and marking the
engine "starting" or "loading" so two starts or loads never count on the same free memory). The status file has a lock
of its own that is never held across a slow step, so a slow admission never holds up the status. Each engine's slow
steps (start, stop, unload, load) run under that engine's own lock, and each engine is watched in a thread of its own:
one slow check or kill never holds up another engine's. Every state change is written at once (with the last GPU
reading), and the whole status once a round (with a fresh one). A write is flushed to disk (fsync) under the status lock,
and a change made under the admission lock writes the status there too: a very slow disk can hold admission.

The status file is written whole (a temporary file, flushed to disk, then swapped in). It names the server process, its
version, when it started and whether it is running, stopping or stopped, so a reader can tell a fresh server from an old one. One
server per settings file: it holds a lock file for its whole life, and server_running() asks whether anyone holds it.
"""
import json, logging, os, socket, threading, time
from pathlib import Path

from .identity import VERSION
from .engine import Engine
from .ledger import Ledger

log = logging.getLogger("waudio.modelserver")
HOLDING = ("starting", "ready", "unloading", "unloaded", "loading", "stopping")  # states in which an engine holds (or is taking) its memory


class AlreadyRunning(RuntimeError):
    """Another model server already runs with these settings."""


def lock_path(cfg):
    return Path(cfg.status_file).with_suffix(".lock")


def server_running(cfg):
    """Whether a model server holds this settings file's lock right now (the lock dies with its process)."""
    return server_pid(cfg) is not None


def server_pid(cfg):
    """The pid of the model server holding this settings file's lock right now (it writes it there), or None. A pid
    not written yet is 0: a server is there, but no status file is its yet."""
    import fcntl  # POSIX; imported here so the module still loads where it doesn't exist
    path = lock_path(cfg)
    if not path.exists():
        return None
    with open(path, "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared: two askers never fool each other
        except BlockingIOError:
            f.seek(0)
            text = f.read().strip()
            return int(text) if text.isdigit() else 0
        fcntl.flock(f, fcntl.LOCK_UN)
        return None


class Supervisor:
    def __init__(self, cfg, ledger=None):
        self.cfg = cfg
        self.ledger = ledger or Ledger(cfg)
        self.engines = {name: Engine(spec, cfg, on_change=self._changed) for name, spec in cfg.engines.items()}
        self.lock = threading.RLock()  # admission: the ledger's answer (it may run nvidia-smi) and marking the engine
        self.status_lock = threading.Lock()  # the status snapshot and its write: quick, never held across a slow step
        self.abort = threading.Event()  # set when the server stops: a start in progress gives up
        self.loading = set()  # engines being loaded back: their GPU need is reserved like a start's
        self.started_at = time.time()
        self.state = "running"  # the server's own: running, stopping, stopped
        self._gpu_seen = {}  # the last GPU reading, for writes that mustn't wait for nvidia-smi
        self.unfinished = []  # engines whose stop didn't finish in time when the server stopped
        self.front = None  # the front door, while the server runs with [server] listen set
        self.queue = None  # its GPU queue (gpuqueue.GpuQueue), set by the front door
        self._instance = None

    def holders(self, but=None):
        return [n for n, e in self.engines.items()
                if n != but and (e.state in HOLDING or n in self.loading or e.ending)]

    def _starting(self, but=None):
        """Specs whose need is reserved on top of what the machine shows free: starting, loading back, or being ended
        (its processes may still be taking memory)."""
        return [e.spec for n, e in self.engines.items()
                if n != but and (e.state == "starting" or n in self.loading or e.ending)]

    def ensure(self, name):
        """Have name ready. -> (True, "") or (False, the reason: refused by the ledger, busy, or failed to start)."""
        e = self.engines[name]
        with self.lock:
            if e.state == "ready" and name not in self.loading:
                return True, ""
            if e.state == "unloaded" and name not in self.loading:
                action = "load"
            elif e.state in ("starting", "stopping", "unloading", "loading") or name in self.loading or e.ending:
                return False, f"{name} is busy ({'loading' if name in self.loading else e.state})"
            else:
                ok, why = self.ledger.admit(e.spec, self.holders(but=name), starting=self._starting(but=name))
                if not ok:
                    e._set("refused", why)
                    action = "refused"
                else:
                    e._set("starting")  # reserved: the next admission counts this engine's need
                    ticket = e.ticket = object()  # a stop before the start withdraws it
                    action = "start"
        if action == "load":
            return self.load(name)
        if action == "refused":
            return False, e.reason
        try:
            state = e.start(abort=self.abort, ticket=ticket)  # slow: holds only the engine's own lock
        except Exception as exc:  # never left reserved as "starting"
            state = e._fail(f"couldn't start: {type(exc).__name__}: {exc}")
        if e.state == "starting":  # stopped between the reservation and the start: the stop won
            e._set("stopped", "stopped before it started")
            state = e.state
        self.write_status()
        return state == "ready", e.reason or ("" if state == "ready" else f"{name} is {state}")

    def fits(self, name):
        """Would name fit now, beside what runs? -> (ok, why). Asks the ledger only: nothing is started or marked."""
        e = self.engines[name]
        with self.lock:
            return self.ledger.admit(e.spec, self.holders(but=name), starting=self._starting(but=name),
                                     gpu_only=e.state == "unloaded")

    def stop(self, name, reason=""):
        self.engines[name].stop(reason)
        self.write_status()

    def unload(self, name):
        state = self.engines[name].unload(abort=self.abort)
        self.write_status()
        return state

    def load(self, name):
        """Load an unloaded engine back (its GPU memory must fit again; it kept its RAM). -> (ok, reason). A refusal
        stays in the status file as the engine's reason."""
        e = self.engines[name]
        with self.lock:
            if e.state != "unloaded" or name in self.loading:
                return e.state == "ready", "" if e.state == "ready" else f"{name} is {e.state}"
            ok, why = self.ledger.admit(e.spec, self.holders(but=name), starting=self._starting(but=name), gpu_only=True)
            if ok:
                self.loading.add(name)  # reserved until the load ends
            else:
                e._set("unloaded", f"loading it back was refused: {why}")
        if not ok:
            return False, why
        try:
            state = e.load(abort=self.abort)  # slow: outside the supervisor's lock
        except Exception as exc:  # never left "loading"
            state = e._fail(f"couldn't load: {type(exc).__name__}: {exc}")
        finally:
            with self.lock:
                self.loading.discard(name)
        self.write_status()
        return state == "ready", e.reason

    def watch_once(self):
        """Check every running engine once, all at the same time (one slow check or kill doesn't hold up the others; a
        busy engine is skipped); each change is written as it happens, and the whole status once at the end.
        -> {name: state}."""
        states = {}

        def one(n, e):
            states[n] = e.check()

        threads = [threading.Thread(target=one, args=(n, e), daemon=True, name=f"check {n}") for n, e in self.engines.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(self._longest_step())
        self.write_status()
        return {n: states.get(n, self.engines[n].state) for n in self.engines}

    def _longest_step(self):
        # a check may meet an unload in progress (its lock): it waits for that too
        return max(e.spec.health_timeout_s + e.spec.stop_grace_s + (e.spec.unload_timeout_s if e.spec.unload else 0)
                   for e in self.engines.values()) + 10

    def stop_all(self):
        """Stop every engine at once (in parallel: one slow stop doesn't hold up the others)."""
        self.abort.set()
        todo = list(self.engines.values())  # every one: a stop waits for an engine still being ended (its lock)
        threads = [threading.Thread(target=e.stop, daemon=True, name=f"stop {e.spec.name}") for e in todo]
        for t in threads:
            t.start()
        end = time.monotonic() + self._longest_step()  # one deadline for all of them
        for t in threads:
            t.join(max(0.0, end - time.monotonic()))
            if t.is_alive():  # said in the status: the server doesn't claim a stop it didn't finish
                self.unfinished.append(t.name.removeprefix("stop "))
                log.error(f"{t.name}: still going after {self._longest_step():g} s")
        self.write_status(fresh_gpu=False)  # no nvidia-smi on the way out: a stuck one must not hold the stop

    def run(self, stop_event):
        """One server per settings file. Watch from the first moment (each engine on its own), start the engines marked
        autostart (in the settings' order), and on stop_event stop everything (a start in progress gives up). The
        status says "stopping" from the first moment of the stop, and "stopped" last."""
        self.claim()
        self.started_at = time.time()  # the server starts now (a deploy's wait compares this)
        self.write_status(fresh_gpu=False)  # at once: from here on the status file is this server's, not an old one's
        self.front = None
        if self.cfg.listen:
            from .front import FrontDoor
            try:
                self.front = FrontDoor(self)  # its port taken: the server doesn't start (the lock let go)
            except Exception:
                self.state = "stopped"
                self.write_status(fresh_gpu=False)
                self.release()
                raise
            self.front.serve()
            self.write_status(fresh_gpu=False)  # the status says the front door answers now
        watchers = [threading.Thread(target=self._watch_engine, args=(e, stop_event), daemon=True, name=f"watch {n}")
                    for n, e in self.engines.items()]
        watchers.append(threading.Thread(target=self._keep_status, args=(stop_event,), daemon=True, name="status"))
        threading.Thread(target=lambda: (stop_event.wait(), self.abort.set()), daemon=True, name="abort").start()  # a start
        # in progress gives up the moment the server is told to stop
        for w in watchers:
            w.start()
        try:
            for name, e in self.engines.items():
                if stop_event.is_set():
                    break
                if e.spec.autostart and e.spec.device == "gpu" and self.queue is not None and self.queue.reserved_now():
                    log.info(f"{name}: not started: the owner keeps the GPU free (a call starts it once let go)")
                    continue
                if e.spec.autostart:
                    try:
                        ok, why = self.ensure(name)
                    except Exception as err:  # one engine's surprise never takes the server (and the others) down
                        ok, why = False, f"{type(err).__name__}: {err}"
                        e._fail(f"couldn't start: {why}")
                    if not ok:
                        log.warning(f"{name}: didn't start: {why}")
            stop_event.wait()
        finally:
            self.state = "stopping"
            self.abort.set()
            if self.front is not None:
                self.front.close()  # no new calls; calls in progress end with their engines
            self.write_status(fresh_gpu=False)
            for w in watchers:
                w.join(1.0)
            self.stop_all()
            self.state = "stopped"
            self.write_status(fresh_gpu=False)  # its last status says "stopped"
            self.release()

    def release(self):
        """Let go of the settings' lock: from here on this isn't a running server."""
        f, self._instance = self._instance, None
        if f is not None:
            f.close()

    def _watch_engine(self, e, stop_event):
        while not stop_event.wait(self.cfg.check_every_s):
            try:
                e.check()  # a change is written by the engine's on_change
            except Exception as err:  # one bad check must not end the watch
                log.error(f"watch {e.spec.name}: {type(err).__name__}: {err}")

    def _keep_status(self, stop_event):
        """The whole status (with a fresh GPU reading) once a round: written_at shows the server is alive."""
        while not stop_event.wait(self.cfg.check_every_s):
            try:
                self.write_status()
            except Exception as err:
                log.error(f"status: {type(err).__name__}: {err}")

    def claim(self):
        """Hold the settings' lock file for this process's life: a second server on the same settings is refused. A
        lock taken for an instant by someone asking whether a server runs is waited out (up to a second)."""
        import fcntl
        path = lock_path(self.cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a+")
        end = time.monotonic() + 1.0
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    f.close()
                    raise AlreadyRunning(f"another model server already runs with these settings (lock {path})") from None
                time.sleep(0.05)
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))  # who holds it: a status file from another process is never taken for this one's
        f.flush()
        self._instance = f

    def status(self, gpu=None):
        """The status as a dict; gpu: {card: free MiB} read beforehand (nvidia-smi stays outside any lock)."""
        engines = {n: {"state": e.state, "reason": e.reason, "pid": e.pid, "device": e.spec.device, "role": e.spec.role,
                       "model": e.spec.model_name(),  # as the owner named it, never a path
                       "gpu_mib": e.spec.gpu_mib, "ram_mib": e.spec.ram_mib, "ending": e.ending,
                       "since": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(e.since))}
                   for n, e in self.engines.items()}
        now = time.time()
        st = {"server": {"pid": os.getpid(), "version": VERSION, "host": socket.gethostname(),  # its machine: its name
                         "state": self.state, "unfinished": self.unfinished,
                         "started_at": self.started_at, "written_at": now, "check_every_s": self.cfg.check_every_s,
                         "front": self.cfg.listen if self.front is not None else ""},  # where the front door answers
              "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "engines": engines,
              "ram_free_mib": self.ledger.ram_free()}
        if self.queue is not None:
            st["gpu_queue"] = self.queue.snapshot()
        if gpu is None:
            gpu = self._gpu_seen
        if gpu:
            st["gpu_free_mib"] = gpu  # None = can't be read
        return st

    def _gpu(self):
        cards = sorted({e.spec.card for e in self.engines.values() if e.spec.device == "gpu"})
        return {str(c): self.ledger.gpu_free(c) for c in cards}

    def _changed(self):
        self.write_status(fresh_gpu=False)  # at once: no wait for nvidia-smi

    def write_status(self, fresh_gpu=True):
        """Write the status file whole. fresh_gpu: read the GPU first (outside every lock); else the last reading."""
        if fresh_gpu:
            self._gpu_seen = self._gpu()
        path = Path(self.cfg.status_file)
        with self.status_lock:  # the snapshot and its write together: an older snapshot never lands after a newer one
            st = self.status(self._gpu_seen)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(json.dumps(st, indent=1))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except OSError as e:
                log.error(f"status file {path}: {e}")
