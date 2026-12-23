"""One plugin's process (docs/plugins.md): started on first use, one long-lived child of the app in its own process
group, speaking JSON lines on stdin/stdout. Calls carry ids; a job's progress lines come in between; the plugin may ask
the host for things (a device lease) with request lines. Every wait is bounded:

- a call: its kind's limit (status/check 15 s, action 2 min, job 15 min with progress at least every 10 s);
- cancelling one call: a cancel line, then a grace by kind (2 s; a job 10 s), then the plugin is restarted;
- shutdown: stdin closed, the same grace, SIGTERM to its process group, 2 s, SIGKILL.

A cancel or a refusal is a normal answer (PluginError kind "cancelled" / "denied"), not a crash."""
import json, logging, os, signal, subprocess, threading, time

log = logging.getLogger("waudio")
HELLO_S = 15.0
GRACE_S = {"quick": 2.0, "job": 10.0}
KILL_WAIT_S = 2.0
PROGRESS_EVERY_S = 10.0  # a job silent this long is given up on
MAX_LINE = 1 << 20  # one line of the plugin's at most (1 MB)
ERROR_KINDS = {"not_ready", "auth", "fatal", "user", "cancelled", "denied", "timeout"}


class PluginError(Exception):
    """kind: not_ready, auth, fatal, user, cancelled, denied, timeout (as docs/plugins.md types them)."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class _Pending:
    def __init__(self, on_progress):
        self.done = threading.Event()
        self.result = None
        self.error = None
        self.on_progress = on_progress
        self.heard = time.monotonic()


class PluginProcess:
    def __init__(self, manifest, env, on_request=None, on_end=None):
        """env: the environment it gets (and only that). on_request(request dict) -> its answer (a device lease …).
        on_end(process, cause, code): every end of its process, once, whatever ended it. cause: "stopped" (the
        host's shutdown), "cancelled" (a call the owner cancelled didn't stop), "hung" (a call past its limit didn't
        stop), "no hello", or "crashed" (it exited on its own)."""
        self.m = manifest
        self.env = env
        self.on_request = on_request or (lambda req: {"error": {"kind": "denied", "message": "nothing to ask for"}})
        self.on_end = on_end
        self.cause = None  # why the host ended it (None: it ended on its own)
        self.ended = threading.Event()
        self.handled = threading.Event()  # set once the host has heard of its end (on_end returned)
        self.jobs_running = 0  # a shutdown waits a job's grace while one runs
        self.proc = None
        self.lock = threading.Lock()  # writing lines, and starting/stopping
        self.pending = {}
        self.next_id = 0
        self.hello = None
        self.stopping = False
        self.last_used = time.monotonic()

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    # --- starting ---

    def start(self, hello):
        """Start it and say hello. -> its hello answer, or PluginError."""
        with self.lock:
            if self.running:
                return self.hello
            self.stopping = False
            self.cause = None
            self.ended = threading.Event()
            self.handled = threading.Event()
            try:
                self.proc = subprocess.Popen(self.m.run, cwd=self.m.folder, env=self.env, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            except OSError as e:
                raise PluginError("fatal", f"{self.m.name} can't start: {e}") from None
            self.pending = {}
            got = _Pending(None)
            self.pending["hello"] = got
            threading.Thread(target=self._read, args=(self.proc,), daemon=True, name=f"plugin {self.m.id}").start()
            threading.Thread(target=self._log_stderr, args=(self.proc,), daemon=True).start()
            threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()
            try:
                self._write({"hello": hello})
            except PluginError:
                pass  # it died at once: its hello fails below
        got.done.wait(HELLO_S)
        self.pending.pop("hello", None)  # (never a call in hand: the idle stop looks at what is pending)
        if not got.done.is_set():
            self.kill("it didn't say hello", "no hello")
            raise PluginError("fatal", f"{self.m.name} didn't answer its hello within {HELLO_S:g} s")
        if got.error is not None:
            self.kill("its hello failed", "no hello")
            raise got.error
        self.hello = got.result
        return self.hello

    def _write(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (OSError, ValueError, AttributeError):
            raise PluginError("fatal", f"{self.m.name} isn't running") from None

    def _log_stderr(self, proc):
        """Its stderr into the app's log: each line cut at 500 characters, at most 20 lines a second (the rest are
        counted, never kept: a chatty plugin can't flood the log)."""
        second, n, dropped = int(time.monotonic()), 0, 0
        while raw := proc.stderr.readline(MAX_LINE):
            now = int(time.monotonic())
            if now != second:
                if dropped:
                    log.info(f"plugin {self.m.id}: ({dropped} more lines)")
                second, n, dropped = now, 0, 0
            n += 1
            if n > 20:
                dropped += 1
                continue
            log.info(f"plugin {self.m.id}: {raw.decode('utf-8', 'replace').rstrip()[:500]}")

    def _read(self, proc):
        """Its stdout, one line at a time: answers, progress, hello, requests. It ends when the process does."""
        while True:
            try:
                raw = proc.stdout.readline(MAX_LINE)
            except (OSError, ValueError):
                raw = b""
            if not raw:
                return  # its end is _watch's to handle (a child holding this pipe never delays it)
            try:
                msg = json.loads(raw)
            except ValueError:
                log.warning(f"plugin {self.m.id}: a line that isn't JSON: {raw[:200]!r}")
                continue
            if not isinstance(msg, dict):
                continue
            if "hello" in msg:
                p = self.pending.get("hello")
                if p is not None:
                    h = msg["hello"]
                    if not (isinstance(h, dict) and h.get("ok") is True):
                        p.error = PluginError("fatal", f"{self.m.name} refused its hello: {str(h)[:200]}")
                    p.result = h
                    p.done.set()
            elif "request" in msg:
                threading.Thread(target=self._answer, args=(msg,), daemon=True).start()
            elif "id" in msg:
                p = self.pending.get(msg["id"])
                if p is None:
                    continue
                p.heard = time.monotonic()
                if "progress" in msg:
                    if p.on_progress:
                        p.on_progress({"progress": msg.get("progress"), "message": str(msg.get("message", ""))[:500]})
                    continue
                if "error" in msg:
                    e = msg["error"] if isinstance(msg["error"], dict) else {}
                    kind = e.get("kind") if e.get("kind") in ERROR_KINDS else "fatal"
                    p.error = PluginError(kind, str(e.get("message") or "it failed")[:1000])
                else:
                    p.result = msg.get("result")
                p.done.set()

    def _watch(self, proc):
        """Its end, as soon as it exits: every call still waiting ends, a crash takes its process group with it (a child
        left behind never goes on), and the host hears once, with the cause."""
        code = proc.wait()
        for p in list(self.pending.values()):  # every call still waiting ends now
            if not p.done.is_set():
                p.error = PluginError("fatal", f"{self.m.name} exited (code {code})")
                p.done.set()
        cause = self.cause or ("stopped" if self.stopping else "crashed")
        if cause == "crashed":
            self._kill_group(proc)
        self.ended.set()
        try:
            if self.on_end is not None:
                self.on_end(self, cause, code)
        finally:
            self.handled.set()

    def _answer(self, msg):
        try:
            out = self.on_request(msg)
        except Exception as e:  # the host's own failure: told plainly
            out = {"error": {"kind": "fatal", "message": f"{type(e).__name__}: {e}"}}
        with self.lock:
            try:
                self._write({"reply": msg.get("rid"), **out})
            except PluginError:
                pass

    # --- a call ---

    def call(self, method, params, limit, job=False, on_progress=None, cancel=None, owner=None):
        """-> the result, or PluginError. cancel: an Event; once set the cancel ladder runs. owner: for an action or a
        job, what the owner answered ({"asked", "remember"}), sent with the call."""
        with self.lock:
            if not self.running:
                raise PluginError("fatal", f"{self.m.name} isn't running")
            self.next_id += 1
            cid = self.next_id
            p = _Pending(on_progress)
            self.pending[cid] = p
            self._write({"id": cid, "method": method, "params": params or {}, **({"owner": owner} if owner else {})})
            self.jobs_running += 1 if job else 0
        self.last_used = time.monotonic()
        end = time.monotonic() + limit
        try:
            while not p.done.wait(0.05):
                now = time.monotonic()
                if cancel is not None and cancel.is_set():
                    return self._cancel(cid, p, "job" if job else "quick", "cancelled by the owner")
                if now >= end:
                    return self._cancel(cid, p, "job" if job else "quick", f"took longer than its {limit:g} s",
                                        kind="timeout")
                if job and now - p.heard > PROGRESS_EVERY_S:
                    return self._cancel(cid, p, "job", f"said nothing for {PROGRESS_EVERY_S:g} s", kind="timeout")
            if p.error is not None:
                raise p.error
            return p.result
        finally:
            self.pending.pop(cid, None)
            self.last_used = time.monotonic()
            if job:
                with self.lock:
                    self.jobs_running -= 1

    def _cancel(self, cid, p, how, why, kind="cancelled"):
        """The cancel ladder for one call: a cancel line, its grace, then the plugin restarted."""
        with self.lock:
            try:
                self._write({"cancel": cid})
            except PluginError:
                pass
        if p.done.wait(GRACE_S[how]):
            if p.error is None:  # it finished, or handed back what it did before stopping: its own words
                return p.result
            if p.error.kind != "cancelled":
                raise p.error
            raise PluginError(kind, f"{self.m.name}: {why} ({p.error})")
        self.kill(f"a call didn't end after its cancel ({why})", "hung" if kind == "timeout" else "cancelled")
        raise PluginError(kind, f"{self.m.name}: {why}; it didn't stop, so it was restarted")

    # --- stopping ---

    def stop(self, grace=None):
        """Shutdown: stdin closed, a grace (a job's while one runs), SIGTERM to its group, 2 s, SIGKILL; whatever it
        left behind in its group goes too."""
        with self.lock:
            proc = self.proc
            if proc is None:
                return
            self.stopping = True
            self.cause = self.cause or "stopped"
            grace = grace if grace is not None else GRACE_S["job" if self.jobs_running else "quick"]
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(grace)
        except subprocess.TimeoutExpired:
            pass
        self.kill("it didn't exit after its stdin closed" if proc.poll() is None else "", self.cause)
        self.ended.wait(5)  # the host has heard of its end before a shutdown returns

    def kill(self, why, cause="stopped"):
        """Its process group: SIGTERM, 2 s, SIGKILL (the group too when its first process already exited: a child it
        left behind must not go on). cause: what the host hears (see on_end)."""
        proc = self.proc
        if proc is None:
            return
        self.stopping = True
        if self.cause is None or self.cause == "stopped":
            self.cause = cause
        if why:
            log.warning(f"plugin {self.m.id}: ending it: {why}")
        self._kill_group(proc)

    def _kill_group(self, proc):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                return  # nothing left in its group
            end = time.monotonic() + KILL_WAIT_S
            while time.monotonic() < end:
                if proc.poll() is not None and not _group_alive(proc.pid):
                    return
                time.sleep(0.05)
        try:
            proc.wait(5.0)
        except subprocess.TimeoutExpired:
            log.error(f"plugin {self.m.id}: still running after SIGKILL")


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False
