"""The app's side of Wbridge, the LLM bridge on this Mac (its own program, kept running by its own launchd watchdog,
com.wbridge.watchdog): its admin door, its start and its stop. A newer Wbridge builds the door; this is
what Waudio expects of it, in one place. Unknown fields are ignored, missing ones are shown as unknown.

The door: http://127.0.0.1:11434/admin/..., on that port only. Every call: `Authorization: Bearer <admin token>`, the token
read from the file ~/Library/Application Support/Wbridge/admin-token on each call (never kept, logged, or sent to the
page), no Origin header, Host 127.0.0.1:<its port> (the port of the configured address). JSON in, JSON out.

    GET  /admin/status    {"version", "pid", "started" (ISO), "options": {NAME: {value, source}}, "inflight": {profile: n},
                           "stopped_mark": bool, "stopping": "idle" | "now" | null,
                           "today": {date, <group>: {label?, calls, fallbacks, <map>?: {name: {calls, fallbacks}}}, …},
                           "backends": {<name>: {label?, login?: "keychain" | "saved token" | "refused", health?: text
                           ("answers…" is good), served?, key?: bool, url?, spends_call?: bool}, …}}      (no ok/error per backend:
                           POST /admin/test/<backend> says). The page names no group or backend: it draws each one Wbridge
                           lists, by the fields it has (login; else health or served, with the key note when key is there; else key) and by its
                           label, else its key; a test spends a real call when spends_call is true (a backend with a login and no
                           spends_call is taken to): a backend that makes real calls should send label, login and spends_call; the
                           group "wbridge" (the calls programs make through it) is shown as "Programs".
    GET  /admin/options   {"options": {NAME: {value (saved, or null), in_force, source, applies: "live" | "next start",
                           pending_restart?: bool, label?: text, help?: text, kind?: "text" | "number" | "bool", default?}}, "file_error"?}
                           The page draws every option listed, in the order listed. label, help and kind are OPTIONAL: without
                           them it shows the NAME, no help, and a kind guessed from value (else in_force, else default): true/false is a
                           three-way choice (On, Off, the file beside Wbridge's code), a number a number box, else text. Wbridge
                           should send `kind` for an option whose value can be null (it takes "boolean" for bool, "integer", "int"
                           and "float" for number). An option whose value is an object or an array is shown read-only.
    PUT  /admin/options   {NAME: value | null} (only the names changed; null removes a saved value) -> the same as GET
    GET  /admin/backends  {"backends": [{name, kind, source: "built-in" | "route.json", url?, models?, key_env?, key_set,
                           pinned, cert_sha256?, wake_503?, login? (claude), controls: ["models"] | ["mode"] | []}], "route_json_error"?}
    PUT  /admin/backends  {"backends": [route.json's backends only]} -> the same as GET (a key is never sent: key_env is
                           ROUTE_<NAME> and its value goes in Wbridge's own .env by hand)
    GET  /admin/models    {"models": {name: {tries: ["backend:model" | "backend:*", 1 to 8], params, label?, help?,
                           source: "built-in" | "route.json"}}, "aliases": {alias: model}, "route_json_error"?}
    PUT  /admin/models    {"models": {route.json's whole set}} -> the same as GET (the GET's own body may go back as it is: `source` is
                           ignored and a built-in sent back unchanged is not written; a built-in can be replaced, not removed;
                           aliases are read-only and never sent). The old /admin/profiles is not used.
    GET  /admin/callers   {"callers": {<name>: {label, help, choices?: {<choice>: {gm, aux, gm_effort?, aux_effort?, gm_fallback?,
                           aux_fallback?, length, label?, help?, source}}, builtin_choices?, from_route_json?, route_json_error?}}}
                           The caller keyed "generic" is the template every program gets: it has no choices.
    PUT  /admin/callers   {"callers": {...}}: the GET's own body may go back as it is (read-only fields are ignored); only a caller
                           with choices takes one.
    /admin/backends      (above) also carries `controls` on each backend: ["models"] or ["mode"] or [] (read-only, ignored by a PUT).
                           Which control the page draws for a backend is decided by `controls` ONLY, never by its name.
    GET  /admin/backends/<name>/models              (controls "models") {"models": [{id, loaded, loading, label, context?}]}
    POST /admin/backends/<name>/models/<id>/load    and .../unload -> {ok, id, loaded}; a second action on that id while one runs is 409
    GET  /admin/backends/<name>/models/<id>/settings -> {id, settings}; PUT the same path {allow-listed fields} -> {ok, id, settings}
                           (a model id is one URL-encoded path part: no slash, backslash, ? # %, "..", control character, 1 to 200
                           characters; the app refuses a bad one itself, and so a backend name or a mode name)
    GET  /admin/backends/<name>/modes               (controls "mode") {current, default, next, problem, state, running,
                           modes: [{name, about, model, slots, ready_s, ram_mib}]}   (absent values are null)
    POST /admin/backends/<name>/mode  {"mode": name} (names may be upper case: letters, digits, . _ -, 1 to 40) -> as the server answers
                           A control the backend lacks is a 404, a server that is off a 502 with its reason: both shown as Wbridge says them.
    A save of models or backends that would break a caller's saved choice is a 400 naming the choice and the model, nothing written:
    the page shows that message next to what was saved.
    POST /admin/test/<backend>   -> {"ok": true, "seconds": 0.8, "error"?}   (Claude: one small real call)
    POST /admin/stop      {"when": "idle" | "now"} -> 202 {"stopping": when}; a repeat is 409 (it is on its way down)

A refused value is 400 {"error": {"message": "…"}} (no field: the page puts it next to what it saved); 409 is a broken
options.json or route.json (its message is shown as it is). 401/403: the token or Host isn't taken; a 404 on /admin/status
(or no admin-token file) is a Wbridge with no control door: the app says so plainly.

"Stopped" is the file ~/Library/Application Support/Wbridge/stopped: the watchdog neither starts nor stops anything
while it exists. Start = remove it, then `launchctl kickstart gui/<uid>/com.wbridge.watchdog` (Wbridge answers about
10 s later). Restart = stop when idle, wait until it stops answering (bounded), then start.
"""
import http.client, json, logging, os, re, socket, subprocess, threading, time
from pathlib import Path
from urllib.parse import quote

from . import platforms as osd  # the folder and the start command are the OS's (macOS: launchd)

log = logging.getLogger("waudio")
NO_FOLDER = Path("/nonexistent/Wbridge")  # where the OS has no Wbridge: nothing is read, and Stop refuses before it writes (even root could make this path)


def default_folder():
    """Wbridge's own folder as the OS says it (platforms.wbridge_folder), else a path that is never there."""
    return getattr(osd, "wbridge_folder", lambda: NO_FOLDER)()


BASE = "http://127.0.0.1:11434"
WATCHDOG = "com.wbridge.watchdog"
START_WAIT_S = 90.0  # a start not answering after this long is "not answering"
WBRIDGE_STOP_CAP_S = 900.0  # Wbridge's own cap on a stop when idle (WBRIDGE_STOP_IDLE_MS); then it stops as "now" (a few seconds more)
STOP_WAIT_S = WBRIDGE_STOP_CAP_S + 30  # a stop waits for it a little longer than its cap, so a hung call can't make us give up first
RESTART_WAIT_S = WBRIDGE_STOP_CAP_S + 30  # a restart waits this long for Wbridge to stop, else it does not start (and says so)
STOPPED_SET = "its stopped file is set, so the watchdog won't restart it if it fails"
BAD_TOKEN = "the admin-token file isn't a single line"
READS = ("status", "options", "backends", "models", "callers")  # the door's lists, as state() reads them


def _part(value, what, pattern, max_len, rule):
    """One URL path part for the door: checked first (a bad one never reaches Wbridge), then percent-encoded."""
    if (not isinstance(value, str) or not value or len(value) > max_len or ".." in value or not re.fullmatch(pattern, value)
            or value in (".", "..")):
        raise ValueError(f"{what}: {rule}")
    return quote(value, safe="")


def backend_part(name):
    return _part(name, "which backend?", r"[a-z0-9._-]+", 100, "a name of lower case letters, digits, . _ -")


def id_part(model_id):
    """A model id: 1 to 200 characters, no slash, backslash, ? # %, "..", or control character (Wbridge's own rule)."""
    return _part(model_id, "which model?", r"[^/\\?#%\x00-\x1f\x7f]+", 200,
                 "1 to 200 characters, and no slash, backslash, ?, #, %, .. or control character")


def mode_part(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", name):
        raise ValueError("which mode? (letters, digits, . _ -, 1 to 40, starting with a letter or digit)")
    return name


class WbridgeError(Exception):
    """kind: "no_door" (no token file, or a 404: not built yet), "down" (no answer), "slow" (it took the call but didn't answer in time: it is there), "auth" (the token isn't taken),
    "refused" (Wbridge says no, 400: its message), "conflict" (409: a broken file, or a stop already under way:
    its message), "other"."""

    def __init__(self, kind, message, field=None):
        super().__init__(message)
        self.kind, self.field = kind, field


def _run_command(argv):
    """-> (return code, its words). The real one: tests never use it."""
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return out.returncode, (out.stderr or out.stdout).strip()


class Wbridge:
    def __init__(self, base=BASE, folder=None, run=_run_command, uid=None, clock=time.monotonic, poll_s=0.5,
                 start_wait_s=START_WAIT_S, stop_wait_s=STOP_WAIT_S, restart_wait_s=RESTART_WAIT_S, timeout_s=15.0, list_timeout_s=15.0, action_timeout_s=120.0):
        """base: the door's address; folder: Wbridge's own (admin-token, stopped); run(argv) -> (code, words): launchctl."""
        self.base, self.folder, self.run = base, Path(default_folder() if folder is None else folder).expanduser(), run
        self.uid = os.getuid() if uid is None else uid
        self.clock, self.poll_s, self.timeout_s = clock, poll_s, timeout_s
        self.list_timeout_s, self.action_timeout_s = list_timeout_s, action_timeout_s  # a backend's list is read quickly; a load or a switch may take long
        self.start_wait_s, self.stop_wait_s, self.restart_wait_s = start_wait_s, stop_wait_s, restart_wait_s
        self.lock = threading.Lock()  # guards the fields below
        self.starting_until = 0.0  # a start was asked: until when it may take
        self.stopping_until = 0.0  # a stop was asked: until when it may take
        self.restarting = False
        self.cancel_restart = False  # Stop now was asked during a restart: it ends there
        self.acting = False  # a start, stop or restart is being done: another asked meanwhile is ignored
        self.problem = ""  # the last start that failed, in words (shown until it runs)
        self._last = None  # the last state that was read in full (a slow answer keeps it)
        self.stuck = ""  # a restart that gave up waiting for Wbridge to stop (shown until the next try)

    # --- the door ---

    def _read_token(self):
        """-> (the token, or None; whether the file is there but isn't one line of plain characters: such a value can't be
        sent as a header, and is never put in a message)."""
        try:
            text = (self.folder / "admin-token").read_text().strip()
        except (OSError, UnicodeError):
            return None, False
        if not text:
            return None, False
        if not all(32 <= ord(c) < 127 for c in text):
            return None, True
        return text, False

    def token(self):
        """The admin token as the file has it now, or None (no file, empty, unreadable, not one plain line)."""
        return self._read_token()[0]

    @property
    def stopped_file(self):
        return self.folder / "stopped"

    def call(self, method, path, body=None, timeout=None):
        """-> the door's JSON answer (a dict). WbridgeError otherwise (its words never hold the token)."""
        token = self.token()
        if token is None:
            raise WbridgeError("no_door", "Wbridge has no control door yet")
        host, _, port = self.base.split("//", 1)[-1].partition(":")
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {token}", "Host": f"{host}:{port or 80}",
                   **({"Content-Type": "application/json"} if data is not None else {})}  # never an Origin
        conn = http.client.HTTPConnection(host, int(port or 80), timeout=timeout or self.timeout_s)
        try:
            conn.request(method, path, data, headers)
            r = conn.getresponse()
            raw = r.read(4_000_000)
        except TimeoutError:  # connected, then no answer in time (a status that waits on a slow server): not the same as down
            raise WbridgeError("slow", "Wbridge is slow to answer") from None
        except (OSError, http.client.HTTPException) as e:
            raise WbridgeError("down", f"Wbridge didn't answer ({type(e).__name__})") from None
        except Exception:  # (a header http.client won't send: nothing of it goes into the words)
            raise WbridgeError("other", "The call to Wbridge couldn't be made") from None
        finally:
            conn.close()
        try:
            out = json.loads(raw or b"{}")
        except ValueError:
            out = {}
        out = out if isinstance(out, dict) else {}
        # (under these a 404 is "no such backend", "no such model" or "no such control": Wbridge's own words, not a missing door)
        testing = path.startswith(("/admin/test/", "/admin/backends/"))
        if r.status == 404 and not testing:
            raise WbridgeError("no_door", "Wbridge has no control door yet")
        err = out.get("error")
        err = err if isinstance(err, dict) else {"message": err}
        # a 403 under /admin/backends/ with its own words is that backend's refusal (a "not allowed" comes through as it is):
        # only a 401, or a 403 with no words, is the token
        said = isinstance(err.get("message"), str) and bool(err["message"])
        backend_refusal = r.status == 403 and path.startswith("/admin/backends/") and said
        if r.status in (401, 403) and not backend_refusal:
            raise WbridgeError("auth", "Wbridge didn't take its control token")
        if r.status >= 400:
            field = err.get("field")
            raise WbridgeError("refused" if r.status == 400 or backend_refusal or (testing and r.status == 404) else
                               "conflict" if r.status == 409 else "other",
                               str(err.get("message") or f"Wbridge answered {r.status}")[:500],
                               field if isinstance(field, str) else None)
        return out

    def answers(self):
        """Is something there at the door's address: does a plain connection get through (whatever it would say)?"""
        host, _, port = self.base.split("//", 1)[-1].partition(":")
        try:
            socket.create_connection((host, int(port or 80)), timeout=3).close()
            return True
        except OSError:
            return False

    # --- the state ---

    def state(self):
        """What the page shows, never the token: {state, door, message, status, options, backends, models, callers, problem}.
        state: running, stopped, starting, stopping, unreachable (should run, doesn't answer), no_door (answers, but has no
        admin door: it needs a newer Wbridge). status/options/backends/models/callers: Wbridge's own JSON, or None (its door
        doesn't have that yet: *_problem says why). A running Wbridge whose stopped file is set says so in problem."""
        token, bad = self._read_token()
        out = {"state": "unreachable", "door": token is not None, "message": "", "problem": BAD_TOKEN if bad else self.stuck or self.problem,
               "status": None, "options": None, "backends": None, "models": None, "callers": None}
        now = self.clock()
        try:
            out["status"] = self.call("GET", "/admin/status")
        except WbridgeError as e:
            if e.kind == "no_door":
                out.update(state="no_door", message="Wbridge has no control door yet (it needs a newer Wbridge)")
                if out["door"] is False and not self.answers():  # no token and nothing there: it is stopped or off
                    out.update(self._off(now), message="")
                return out
            if e.kind == "auth":
                out.update(state="no_door", message="Wbridge didn't take its control token: look at the token file")
                return out
            if e.kind == "slow" and self.answers():  # it is there, only slow (its status waits on a slow server): as it was, not "down"
                with self.lock:
                    last = self._last
                out = {**(last or {**out, "state": "running"}), "slow": True, "message": "Wbridge is slow to answer"}
                return out
            out.update(self._off(now))  # not answering
            return out
        st = out["status"] if isinstance(out["status"], dict) else {}
        with self.lock:
            file_there = st["stopped_mark"] if isinstance(st.get("stopped_mark"), bool) else self.stopped_file.exists()
            pending = self.stopping_until > now or self.restarting or st.get("stopping") in ("idle", "now")
            if not pending:
                self.stopping_until = 0.0
                if not file_there:
                    self.starting_until = 0.0
                    self.problem = ""
                    out["problem"] = self.stuck
                else:  # answering with its stopped file set, and no stop under way: nothing is ending
                    out["problem"] = out["problem"] or STOPPED_SET
        out["state"] = "stopping" if pending else "running"
        for name in READS[1:]:
            try:
                out[name] = self.call("GET", f"/admin/{name}")
            except WbridgeError as e:
                out[f"{name}_problem"] = str(e)
        with self.lock:
            self._last = out
        return out

    def _off(self, now):
        """The state of a Wbridge that doesn't answer: stopping done (stopped), starting, stopped, or not answering."""
        with self.lock:
            if self.stopping_until:  # the stop asked has come to its end (it no longer answers)
                self.stopping_until = 0.0
            file_there = self.stopped_file.exists()
            if self.restarting:
                return {"state": "stopping"}
            if file_there:
                return {"state": "stopped"}
            if self.starting_until > now:
                return {"state": "starting"}
            if self.starting_until:  # a start was asked and nothing answered within its time
                self.starting_until = 0.0
                self.problem = f"Wbridge didn't answer within {self.start_wait_s:.0f} s of Start: look at its own log"
        said = self.stuck or self.problem
        return {"state": "unreachable", **({"problem": said} if said else {})}

    # --- start, restart, stop: one at a time (another asked meanwhile is ignored: the state comes back) ---

    def _begin(self):
        with self.lock:
            if self.acting:
                return False
            self.acting = True
            return True

    def _end(self):
        with self.lock:
            self.acting = False

    def start(self):
        """Remove "stopped", kick the watchdog: Wbridge answers about 10 s later (the page polls state())."""
        if not self._begin():
            return self.state()
        try:
            return self._start()
        finally:
            self._end()

    def _start(self):
        self.problem = self.stuck = ""
        argv = getattr(osd, "wbridge_start_argv", lambda uid, label: None)(self.uid, WATCHDOG)
        if argv is None:  # before anything is touched
            self.problem = "Starting Wbridge from here isn't available on this computer"
            raise ValueError(self.problem)
        try:
            self.stopped_file.unlink(missing_ok=True)
        except OSError:
            raise ValueError("Can't remove Wbridge's stopped file") from None
        code, said = self.run(argv)
        if code != 0:
            self.problem = ("Wbridge's watchdog isn't installed on this Mac (" + WATCHDOG + ")" if "could not find" in said.lower()
                            or "no such" in said.lower() else f"Couldn't start Wbridge: {said[:200] or 'launchctl failed'}")
            raise ValueError(self.problem)
        with self.lock:
            self.stopping_until = 0.0
            self.starting_until = self.clock() + self.start_wait_s
        return {"starting": True}

    def stop(self, when):
        """Stop it, now or when its calls in flight have finished. -> {"stopping": True}."""
        if when not in ("idle", "now"):
            raise ValueError('when is "idle" or "now"')
        if when == "now" and self.restarting:  # Stop now during a restart's stop (Wbridge takes "now" while an "idle" is pending):
            self.cancel_restart = True  # the restart then doesn't start it again
            try:
                return self._stop("now")
            except BaseException:
                self.cancel_restart = False
                raise
        if not self._begin():
            return self.state()
        try:
            return self._stop(when)
        finally:
            self._end()

    def _stop(self, when):
        if self.folder == NO_FOLDER:  # no Wbridge here: nothing to stop, and no file is written
            raise ValueError("Stopping Wbridge from here isn't available on this computer")
        if self.token() is None and when != "now":
            raise ValueError("Wbridge has no control door yet: it can't be stopped from here")
        try:
            self.call("POST", "/admin/stop", {"when": when})
        except WbridgeError as e:
            if e.kind != "conflict":  # (a conflict: a stop is already under way, it ends as it was asked)
                if when != "now" or e.kind not in ("no_door", "down"):  # (a refusal, a 5xx or a bad token: show it, write nothing)
                    raise ValueError(str(e) if e.kind != "down" else
                                     "Wbridge isn't answering: use Stop now to keep it from being started again") from None
                # no door, not answering, or it ended before it answered: "stopped" keeps the watchdog from starting it again
                try:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    self.stopped_file.write_text("")
                except OSError:
                    raise ValueError("Couldn't set Wbridge's stopped file") from None
        with self.lock:
            self.stopping_until = self.clock() + self.stop_wait_s
            self.starting_until = 0.0
        return {"stopping": True}

    def restart(self):
        """Stop when idle, wait until it no longer answers (bounded), then start; in the background, the page polls
        state(). Not answering at all: just a start. -> {"restarting": True}."""
        if not self._begin():
            return self.state()
        handed_on = False  # the background job ends the action when it has the work
        try:
            self.problem = self.stuck = ""
            if not self.answers():
                return {**self._start(), "restarting": True}
            with self.lock:
                self.restarting = True
            try:
                self._stop("idle")
            except BaseException:
                with self.lock:
                    self.restarting = False
                raise
            threading.Thread(target=self._restart_job, daemon=True, name="wbridge restart").start()
            handed_on = True
            return {"restarting": True}
        finally:
            if not handed_on:
                self._end()

    def _restart_job(self):
        try:
            end = self.clock() + self.restart_wait_s
            while self.answers():
                if self.clock() > end:
                    self.stuck = "Wbridge didn't stop in time, so it was not started again"
                    return
                time.sleep(self.poll_s)
            if self.cancel_restart:
                return
            self._start()
        except Exception as e:
            self.stuck = self.stuck or str(e)
            log.error(f"wbridge restart: {e}")
        finally:
            with self.lock:
                self.restarting = False
                if not self.cancel_restart:
                    self.stopping_until = 0.0
                self.cancel_restart = False
            self._end()
