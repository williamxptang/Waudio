"""One engine: a model server process (kind "http": llama-server, breeze-server) or a model worker (kind "worker": OCR).

States: stopped → starting → ready (→ unloading → unloaded → loading → ready) → stopping → stopped, or failed (refused is the
supervisor's: the ledger said no). Every change is reported at once (on_change: the supervisor writes its status file),
before any slow step, so a reader never sees "ready" for an engine being ended; while one is ended, `ending` says its
processes may still hold memory. While an engine is being stopped or ended the status shows its pid (with
"stopping", or "failed" and ending) until the process is gone; a crash is seen at the next watch round, check_every_s
at most. Every step has a deadline, and a failure always ends with the engine's processes gone (its memory back) and
a reason in plain words:
  - a start that isn't ready within start_timeout_s, exits while starting, or finds its port already in use;
  - a crash mid-run (seen at the next check, with its exit code);
  - a health check that stops answering health_failures times in a row (a wedged server holds its memory);
  - a worker that stops saying "alive" for WORKER_SILENT_S (a model holding Python's lock, or a frozen process);
  - an unload that doesn't happen within unload_timeout_s (the engine is stopped instead).
An http engine runs in a session (process group) of its own, so a stop reaches its children too (lite mode's expert
lock): SIGTERM to the group, the grace for the whole group to leave, then SIGKILL to whatever is left. A worker is
stopped through its own protocol (plan 5's client: quit, then kill), which ends the worker process.
Health requests go straight to 127.0.0.1, never through a proxy (the system may have one set), and each has one hard
limit, health_timeout_s, for the whole request (a server that trickles its answer can't stretch it); an answer cut off,
not HTTP, or larger than MAX_BODY is a failed check like any other. So a wedged engine is failed at most
health_failures × (check_every_s + health_timeout_s) after it stops answering (12 s with the model server's settings; one
that refuses connections at once, 6 s).
A stop reaches a start or load in progress: an http start and a load stop waiting, a worker being started is killed.
Each engine has its own lock: a watch check never waits behind a start; it skips an engine that is busy.
"""
import http.client, json, logging, os, signal, socket, subprocess, threading, time
from pathlib import Path

log = logging.getLogger("waudio.modelserver")
WORKER_SILENT_S = 10.0  # a worker says "alive" every 0.5 s (protocol.HEARTBEAT_S); this long without a word = stuck
MAX_BODY = 64 * 1024  # a health answer is a few hundred bytes


_SAID_NO_PSUTIL = False  # told once: without psutil an engine's listeners aren't checked

class Engine:
    def __init__(self, spec, cfg, on_change=None):
        self.on_change = on_change  # called after every state change (the supervisor writes its status file)
        self.ending = False  # True while a failed engine's processes are being ended (they may still hold memory)
        self.spec = spec
        self.cfg = cfg
        self.state = "stopped"
        self.reason = ""
        self.since = time.time()
        self.proc = None
        self.worker = None
        self.fails = 0
        self.lock = threading.RLock()
        self.ticket = None  # the supervisor's reservation for the next start: a stop before that start withdraws it

    @property
    def pid(self):
        w, p = self.worker, self.proc
        if w is not None:
            return w.pid
        return p.pid if p is not None else None

    def _set(self, state, reason=""):
        if state != self.state or reason != self.reason:
            log.info(f"{self.spec.name}: {self.state} -> {state}{' (' + reason + ')' if reason else ''}")
            self.state, self.reason, self.since = state, reason, time.time()
            if self.on_change is not None:
                try:
                    self.on_change()
                except Exception as e:  # a status file that can't be written never stops an engine's step
                    log.error(f"{self.spec.name}: reporting the change: {type(e).__name__}: {e}")
        return state

    def _out(self):
        if not self.cfg.log_dir:
            return subprocess.DEVNULL
        Path(self.cfg.log_dir).mkdir(parents=True, exist_ok=True)
        return open(Path(self.cfg.log_dir) / f"{self.spec.name}.log", "ab")

    # --- health ---

    def _ask(self, method, path, t, data=b"{}", abort=None):
        """One request to the engine with one hard limit t for all of it (in a thread of its own; one not done by then
        is cut off). -> (status, body) or None (refused, cut off, not HTTP, too large, or out of time)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.spec.port, timeout=t)  # no proxy: straight to the engine
        box = {}

        def ask():
            try:
                if method == "POST":
                    conn.request("POST", path, data, {"Content-Type": "application/json"})
                else:
                    conn.request(method, path)
                r = conn.getresponse()
                if r.length is not None and r.length > MAX_BODY:
                    return
                body = r.read() if r.length is not None else r.read(MAX_BODY + 1)  # cut short: IncompleteRead
                if len(body) > MAX_BODY:
                    return
                box["answer"] = (r.status, body)
            except (OSError, ValueError, http.client.HTTPException):  # refused, cut off, not HTTP
                pass
            except Exception:  # the connection was closed under it after its time ran out: nobody waits for it
                pass

        th = threading.Thread(target=ask, daemon=True, name=f"{method} {self.spec.name}")
        th.start()
        end = time.monotonic() + t
        while th.is_alive() and time.monotonic() < end and not (abort is not None and abort.is_set()):
            th.join(0.1)  # a stopping server (abort) stops waiting for the answer
        if th.is_alive():  # trickling or wedged: cut it off
            try:
                conn.sock and conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        conn.close()
        return box.get("answer")

    def _health(self):
        """(answered 200, loaded) — loaded is None when the engine doesn't say (llama-server). The whole request has
        health_timeout_s."""
        answer = self._ask("GET", self.spec.health, self.spec.health_timeout_s)
        if answer is None or answer[0] != 200:
            return False, None
        path, field, flip = self.spec.health, "loaded", False
        if self.spec.loaded:  # it says so elsewhere (llama-server's context sleep: /props "is_sleeping")
            path, _, field = self.spec.loaded.partition(" ")
            flip = field.startswith("!")
            field = field.lstrip("!")
            answer = self._ask("GET", path, self.spec.health_timeout_s)
            if answer is None or answer[0] != 200:
                return True, None
        try:
            body = json.loads(answer[1] or b"{}")
        except ValueError:
            body = {}
        said = body.get(field) if isinstance(body, dict) else None
        return True, (not said if flip else said) if isinstance(said, bool) else None

    def _post(self, path, limit=None, abort=None):
        """POST path; True if it answered 200 within its limit (limit, else 5 s or unload_timeout_s if shorter). path
        may carry a JSON body after a space ("/tokenize {\"content\":\"x\"}": a request that wakes a sleeping
        llama-server, answered only once it is awake)."""
        path, _, body = path.partition(" ")
        limit = limit if limit is not None else min(5.0, self.spec.unload_timeout_s)
        answer = self._ask("POST", path, limit, (body or "{}").encode(), abort)
        return answer is not None and answer[0] == 200

    def _exited(self):
        """The exit code if the engine's process has ended, else None."""
        return self.proc.poll() if self.proc is not None else None

    # --- start / stop ---

    def start(self, abort=None, ticket=None):
        """Start and wait until ready, within start_timeout_s. abort: an Event that ends the start early (the server is
        stopping) -> "stopped". ticket: the supervisor's reservation; a stop that came between the reservation and
        this start withdrew it, and then nothing starts. -> the state ("ready", "unloaded", "failed" or "stopped")."""
        with self.lock:
            if ticket is not None and ticket is not self.ticket:
                return self.state  # stopped before it started: the stop wins
            self.ticket = None
            if self.state in ("ready", "unloaded"):
                return self.state
            self._set("starting")
            self.fails = 0
            s = self.spec
            if s.kind == "worker":
                return self._start_worker(abort)
            if self._port_taken():  # something else listens on its port: never take its answers for ours
                return self._set("failed", f"port {s.port} is already in use (another process?); not started")
            try:
                out = self._out()
            except OSError as e:  # its log can't be opened (disk full, read-only, no such folder)
                return self._fail(f"couldn't open its log: {e}")
            try:
                self.proc = subprocess.Popen(s.cmd, cwd=s.cwd or None, env={**os.environ, **s.env},
                                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                             start_new_session=True)
            except (OSError, ValueError, TypeError) as e:
                return self._fail(f"couldn't start: {e}")
            finally:
                if out is not subprocess.DEVNULL:
                    out.close()  # the engine has its own copy
            end = time.monotonic() + s.start_timeout_s
            while time.monotonic() < end:
                if abort is not None and abort.is_set():
                    self._kill_group(s.stop_grace_s)
                    return self._set("stopped", "stopped while starting")
                rc = self.proc.poll()
                if rc is not None:
                    return self._fail(f"exited with code {rc} while starting")
                ok, loaded = self._health()
                if ok:
                    elsewhere = self._listening_elsewhere()
                    if elsewhere:  # the command said 127.0.0.1; what it really listens on decides
                        return self._fail(f"listens on {', '.join(elsewhere)}, not on 127.0.0.1 only")
                    return self._set("unloaded" if loaded is False else "ready")
                time.sleep(0.1)
            return self._fail(f"wasn't ready within {s.start_timeout_s:g} s")

    def _listening_elsewhere(self):
        """The addresses other than this machine's own that the engine (or a process it started) listens on: an engine
        must be reachable through the front door only. [] when it can't be read (then the command's check stands)."""
        try:
            import psutil
        except ImportError:
            global _SAID_NO_PSUTIL
            if not _SAID_NO_PSUTIL:
                log.warning("engines: psutil isn't installed, so what an engine listens on isn't checked")
                _SAID_NO_PSUTIL = True
            return []
        try:
            top = psutil.Process(self.proc.pid)
            out = []
            for p in [top, *top.children(recursive=True)]:
                for c in p.net_connections(kind="inet"):
                    if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.ip not in ("127.0.0.1", "::1"):
                        out.append(f"{c.laddr.ip}:{c.laddr.port}")
            return sorted(set(out))
        except Exception:  # psutil missing, the process gone, a system that won't tell: no finding
            return []

    def _port_taken(self):
        """Whether anything at all listens on the engine's port (answering or not)."""
        try:
            with socket.create_connection(("127.0.0.1", self.spec.port), timeout=0.5):
                return True
        except OSError:
            return False

    def _start_worker(self, abort=None):
        """The worker is built in a thread of its own (the client returns once the model is loaded), so a stop can end
        it while it loads: its process exists from the client's first step and is killed directly."""
        from .worker.client import Worker  # the model worker protocol (plan 5)
        s = self.spec
        w, box = Worker.__new__(Worker), {}

        def build():
            try:
                w.__init__(dict(s.worker), cmd=(list(s.cmd), dict(s.env)), timeout=s.start_timeout_s)
            except Exception as e:  # a worker that can't start says why (WorkerError and friends)
                box["error"] = e

        th = threading.Thread(target=build, daemon=True, name=f"start {s.name}")
        th.start()
        while th.is_alive():
            th.join(0.1)
            if th.is_alive() and abort is not None and abort.is_set():
                while th.is_alive():  # until the build ends: a process it starts even now is killed too
                    p = getattr(w, "proc", None)
                    if p is not None and p.poll() is None:
                        w.kill_group()
                    th.join(0.05)
                p = getattr(w, "proc", None)
                if p is not None:
                    w.kill_group()
                    p.wait()
                return self._set("stopped", "stopped while starting")
        if "error" in box:
            e = box["error"]
            return self._fail(f"couldn't start: {type(e).__name__}: {e}")
        self.worker = w
        return self._set("ready")

    def stop(self, reason=""):
        """Stop it (an http engine: its whole group; a worker: through its protocol). -> "stopped". A failed engine
        keeps its failure's reason."""
        with self.lock:
            if not reason and self.state == "failed":
                reason = f"after it failed: {self.reason}"
            self.ticket = None  # a start reserved but not begun won't begin
            if self.state == "stopped" and self.proc is None and self.worker is None:
                return self.state  # already stopped: keeps how it stopped
            if self.worker is not None:
                self._set("stopping")
                try:
                    self.worker.close()  # its pid still shows while it is ended
                except Exception as e:
                    log.warning(f"{self.spec.name}: closing its worker: {type(e).__name__}: {e}")
                self.worker = None
            elif self.proc is not None:
                self._set("stopping")
                self._kill_group(self.spec.stop_grace_s)
            return self._set("stopped", reason)

    def _kill_group(self, grace):
        """SIGTERM to the group; up to grace for every member to leave (not only the leader); SIGKILL what is left. The
        engine's pid still shows meanwhile; it is cleared once the group is gone."""
        p = self.proc
        if p is None:
            return
        try:
            self._end_group(p, grace)
        finally:
            if self.proc is p:
                self.proc = None

    def _end_group(self, p, grace):
        p.poll()
        try:
            os.killpg(p.pid, 0)
        except ProcessLookupError:  # the group already left: its id may be someone else's by now, signal nothing
            return
        except PermissionError:
            pass
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        end, left = time.monotonic() + grace, False
        while time.monotonic() < end:
            p.poll()  # reaps the leader once it exits, so the group can empty
            try:
                os.killpg(p.pid, 0)
            except ProcessLookupError:
                left = True  # the whole group has left: no SIGKILL to a group id that may be someone else's by now
                break
            except PermissionError:
                break
            time.sleep(0.05)
        if not left:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            # a SIGKILL is sent, not done: the group is gone only once the kernel says so (on a busy machine a member
            # still shows a moment after), and nothing of it may be left when the stop returns
            end = time.monotonic() + 5
            while time.monotonic() < end:
                p.poll()
                try:
                    os.killpg(p.pid, 0)
                except (ProcessLookupError, PermissionError):
                    break
                time.sleep(0.02)
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            log.error(f"{self.spec.name}: pid {p.pid} still there after SIGKILL")

    def _fail(self, reason):
        self.ending = True  # its memory still counts until its processes are gone
        try:
            self._set("failed", reason)  # said (and written) first: nobody counts on an engine being ended
            w = self.worker
            if w is not None:
                try:
                    w.close()  # its pid still shows while it is ended
                except Exception:
                    pass
                self.worker = None
            self._kill_group(self.spec.stop_grace_s)
        finally:
            self.ending = False
            if self.on_change is not None:
                try:
                    self.on_change()  # the file says it no longer holds anything
                except Exception as e:
                    log.error(f"{self.spec.name}: reporting the change: {type(e).__name__}: {e}")
        return self.state

    # --- watch ---

    def check(self):
        """One watch step for a running engine. -> its state (now "failed" if it crashed or stopped answering).
        An engine busy with a start, stop, unload or load is skipped (its own step has its own deadline)."""
        if not self.lock.acquire(blocking=False):
            return self.state
        try:
            if self.state not in ("ready", "unloaded"):
                return self.state
            if self.worker is not None:
                if not self.worker.alive:
                    return self._fail(f"stopped unexpectedly (exit code {self.worker.proc.poll()})")
                quiet = time.monotonic() - self.worker.heard
                if quiet > WORKER_SILENT_S:
                    return self._fail(f"stopped answering (no word from the worker for {quiet:.0f} s)")
                return self.state
            rc = self.proc.poll() if self.proc is not None else -1
            if rc is not None:
                return self._fail(f"stopped unexpectedly (exit code {rc})")
            ok, loaded = self._health()
            if ok:
                self.fails = 0
                if loaded is False and self.state == "ready":
                    return self._set("unloaded")
                if loaded is True and self.state == "unloaded":  # unknown (its own check failed) stays unloaded
                    return self._set("ready")
                return self.state
            self.fails += 1
            if self.fails >= self.cfg.health_failures:
                return self._fail(f"stopped answering its health check ({self.fails} checks in a row)")
            return self.state
        finally:
            self.lock.release()

    # --- unload / load (an engine that can free its memory without stopping) ---

    def unload(self, abort=None):
        """-> "unloaded", or "stopped" when it didn't unload in time (it is stopped instead, its memory back). abort: the
        server is stopping: the wait ends and the engine is stopped at once."""
        with self.lock:
            s = self.spec
            if self.state != "ready" or not s.unload:
                return self.state
            self._set("unloading")  # not "ready" while it frees its memory
            end = time.monotonic() + s.unload_timeout_s
            if not self._post(s.unload):
                rc = self._exited()
                if rc is None and self.proc is not None:  # its socket closes a moment before its exit can be read
                    try:
                        rc = self.proc.wait(0.5)
                    except subprocess.TimeoutExpired:
                        rc = None
                if rc is not None:  # it died answering: a failure, not a stop
                    return self._fail(f"exited with code {rc} while unloading")
                return self.stop("its unload request failed, so it was stopped")
            while time.monotonic() < end:
                if abort is not None and abort.is_set():
                    return self.stop("the server is stopping")
                rc = self._exited()
                if rc is not None:
                    return self._fail(f"exited with code {rc} while unloading")
                ok, loaded = self._health()
                if ok and loaded is False:
                    return self._set("unloaded")
                time.sleep(0.1)
            return self.stop(f"didn't unload within {s.unload_timeout_s:g} s, so it was stopped")

    def load(self, abort=None):
        """-> "ready", or "failed" when it didn't load within start_timeout_s; when abort is set (the server stops) it
        stops waiting and returns its state, so the stop can go ahead."""
        with self.lock:
            s = self.spec
            if self.state != "unloaded" or not s.load:
                return self.state
            self._set("loading")  # not "unloaded" while it takes its memory back
            end = time.monotonic() + s.start_timeout_s
            if not self._post(s.load, s.start_timeout_s, abort):  # a wake answers once the model is back: the start's limit
                if abort is not None and abort.is_set():
                    return self._set("unloaded", "the server stopped during the load")
                return self._fail("its load request failed")
            while time.monotonic() < end:
                if abort is not None and abort.is_set():
                    return self._set("unloaded", "the server stopped during the load")
                rc = self._exited()
                if rc is not None:
                    return self._fail(f"exited with code {rc} while loading")
                ok, loaded = self._health()
                if ok and (loaded is True or (loaded is None and not s.loaded)):  # its own check said so (not unknown)
                    return self._set("ready")
                time.sleep(0.1)
            return self._fail(f"didn't load within {s.start_timeout_s:g} s")
