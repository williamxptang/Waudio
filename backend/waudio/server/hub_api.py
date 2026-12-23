"""The settings page's calls for the hub and the model server (plan 6 phase 8), mixed into api.Api. The owner's own view: full
details (addresses, reasons), never a backend's key.

    GET  hub                    the hub's settings, each backend's health, what needs the owner's attention (in full),
                                the callers (never a token), usage per caller, which keys are saved
    GET  hub/calls              [?limit=] the newest calls from the call log (who, what, which backend, status, time;
                                never what was said, read or asked)
    POST hub/test               {url}: is the model server there? -> {ok, message, version, engines} in plain words;
                                https with a certificate not trusted yet: {ok: false, untrusted, fingerprint}, nothing sent
    POST hub/server-trust       {url, fingerprint}: trust that certificate (only if the server shows it now) and save the
                                address with it
    POST hub/key                {name, value}: Wbridge's key ("wbridge") or the model server's search key ("server:search")
                                into this Mac's keychain ("" removes it); never read back
    POST hub/search-test        does the model server take the search key? -> {ok, message, collections}
    POST hub/callers/add        {name, services, profiles, daily_calls} -> {token} (shown this once)
    POST hub/callers/remove     {name}
    POST hub/callers/cap        {name, daily_calls}: a caller's day's cap (a plugin's too)
    POST hub/grants/revoke      {id}: end a session grant now (hub/grants.py; GET hub lists them, never a token)
    POST hub/llm-test           {profile, prompt}: one short question through Wbridge (the profile is Wbridge's) -> {text, backend, ms}
    GET  wbridge                Wbridge, the LLM bridge on this Mac (backend/waudio/wbridge.py): its state (running, stopped,
                                starting, stopping, unreachable, no_door) with its status, options, backends, models and callers
                                as its admin door gives them; never its admin token
    POST wbridge/start          remove its "stopped" file, kick its watchdog: {starting} (the page polls GET wbridge)
    POST wbridge/restart        {}: stop when idle, wait for it to stop, start: {restarting}
    POST wbridge/stop           {when: "idle" | "now"}: {stopping}
    POST wbridge/options        {values: {NAME: value | null}}: -> {ok: true, options} or {ok: false, message}: Wbridge's own refusal
    POST wbridge/backends       {backends}: route.json's whole list, the same answer
    POST wbridge/models         {models: {name: {tries, params, …}}}: route.json's whole set of models (Wbridge's /admin/models), likewise
    POST wbridge/callers        {callers: {name: {choices}}}: a caller's choices (Wbridge's /admin/callers), likewise
    POST wbridge/backend/models {backend}: that backend's models control (a list); POST wbridge/backend/model {backend, id, action:
                                "load" | "unload"}; POST wbridge/backend/modes {backend}: its mode control (a list); POST
                                wbridge/backend/mode {backend, mode}: Wbridge's refusal (400, 409, a backend's 403) comes back as {ok: false, message}
    POST wbridge/test           {backend}: one small call to that backend -> {ok, seconds, error}
    POST wbridge/key            {value}: Wbridge's LLM key into this Mac's keychain (as hub/key, name "wbridge"); never read back
    GET  server                   the model server as the hub sees it: its engines, memory, GPU queue and LLM mode
    POST server/mode              {mode, engine?}: one of an engine's model choices (the LLM: lite / fast), changed at its next idle moment
    POST server/pin               {engine | null}: keep an engine on the GPU (null: let it go)
    POST server/free              {engine}: an engine gives back its GPU memory now (never mid-call): stopped, and only a
                                  call starts it again
    POST server/free-after        {seconds}: an idle GPU is emptied after this long (0: at once; below 0: never)
    POST server/reserve           {seconds | true | null}: keep the GPU free for other work, for a while or until let go;
                                  null lets it go (GPU calls go to the next backend meanwhile)
    POST hub/callers/priority     {name, priority}: a caller's class on the model server's GPU (live, normal,
                                  background; "" = by its kind)
"""
import http.client as http_client, json, re, threading, time
from urllib.parse import urlsplit

from .. import platforms as osd
from ..hub import backends as B
from ..hub.errors import HubError
from ..hub.settings import SEARCH_KEY, server_label
from ..hub.settings import BACKENDS, OLD_PROVIDER_NAME, WBRIDGE
from .. import wbridge as wb

SERVER_TIMEOUT_S = 6.0


def _server_call(base, method, path, body=None, timeout=SERVER_TIMEOUT_S, pin="", auth=None):
    """-> (status, the JSON answer) from the model server; ValueError in plain words when it can't be reached. https:
    its certificate must be the trusted one (pin, its SHA-256), checked before anything is sent; http: this Mac only.
    Never through a proxy (http.client goes straight to it). base: its address, or its addresses in the order to try
    (home and away: the first that connects is used)."""
    base, also = (base, []) if isinstance(base, str) else (base[0], list(base[1:]))
    https = any(u.startswith("https://") for u in [base, *also])  # every https address with the trusted certificate
    http = B._Http(base, timeout, "the model server", pin=pin if https else None, also=also)
    try:
        conn, r = http.open(method, path, json.dumps(body).encode() if body is not None else None,
                            {"Content-Type": "application/json", **({"Authorization": f"Bearer {auth}"} if auth else {})})
    except HubError as e:
        if e.kind == "refused":  # not trusted (yet), or another certificate: said as it is
            raise ValueError(str(e)[:1].upper() + str(e)[1:]) from None
        host = urlsplit(base).hostname or base
        raise ValueError(f"Can't reach the model server at {host} ({_why(e)})") from None
    try:
        status, data = r.status, r.read()
    except (OSError, http_client.HTTPException) as e:
        raise ValueError(f"The model server's answer broke off ({type(e).__name__})") from None
    finally:
        B._Http.close(conn, r)
    try:
        out = json.loads(data or b"{}")
    except ValueError:
        out = {}
    if status >= 400:
        msg = out.get("error") if isinstance(out, dict) else None
        msg = msg.get("message") if isinstance(msg, dict) else msg
        return status, {"error": str(msg or status)}
    return status, out


def _why(e):
    text = str(getattr(e, "reason", e)).lower()
    if "https" in text:
        return "it didn't answer in https: is its release older than this app?"
    if "refused" in text:
        return "it answered, but its server isn't running"
    if any(w in text for w in ("timed out", "no route", "host is down", "unreachable", "not known", "nodename")):
        return "no answer: is it on, and on this network?"
    return "no answer"  # never an error number in front of the owner


class HubApi:
    """Mixed into api.Api (self.app: the App)."""

    def _hub(self):
        hub = self.app.hub
        if hub is None:
            raise ValueError("the hub is off: [hub] has a mistake, or it couldn't start (see Hub → Overview)")
        return hub

    def _pin(self):
        """The model server's certificate as the owner trusted it (its SHA-256), or ""."""
        hub = self.app.hub
        return hub.settings.server_cert_sha256 if hub is not None else (self.app.cfg.get("hub") or {}).get("server_cert_sha256", "")

    @staticmethod
    def _server_at(hub):
        """Which of the model server's addresses the hub reached it at last: "home", "away", or None (one address)."""
        b = hub.router.backends.get("server")
        return b.http.where() if b is not None and hub.settings.server_away else None

    def _server_base(self):
        """Its addresses, the one the hub reaches it at now first (home, else away: [hub] server_away)."""
        hub = self._hub()
        url = hub.settings.server_url
        if not url:
            raise ValueError("The model server's address isn't set (Hub → Model server)")
        both = [url] + ([hub.settings.server_away] if hub.settings.server_away else [])
        backend = hub.router.backends.get("server")
        both = both[::-1] if len(both) == 2 and getattr(getattr(backend, "http", None), "at", 0) == 1 else both
        return tuple(both)  # (a cache key too)

    # --- the hub ---

    def hub_state(self):
        hub = self.app.hub
        if hub is None:
            off = dict(self.app.cfg.get("hub", {}))
            return {"on": False, "settings": {**off, "server_name": server_label(off.get("server_url"))}}
        s = hub.settings
        return {
            "on": s.on, "port": hub.port,
            # (server_name: not a setting: the name the model server gives itself, for the pages)
            "settings": {**{k: getattr(s, k) for k in s.__dataclass_fields__}, "server_name": hub.router.shown("server")},
            "server_at": self._server_at(hub), "search_key": hub.search_key_state(),
            "backends": hub.router.status(), "attention": hub.attention.list(),
            "callers": hub.callers.list(), "callers_problem": hub.callers.problem, "grants": hub.grants.list(),
            "usage": hub.usage.summary(1).get(hub.usage.today(), {}),
            "wbridge_key": bool(self._keys().get(WBRIDGE)),
        }


    def _llm_model(self, base):
        """The LLM's model as the model server names it, by its file name (a path's folders dropped): asked at most once a
        minute per address, so a page left open doesn't double the model server's call log."""
        seen = getattr(self, "_models_seen", None)
        if seen is None:
            seen = self._models_seen = {}
        hit = seen.get(base)
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        try:  # its front door answers this from a copy even while the LLM starts
            ms, models = _server_call(base, "GET", "/v1/models", timeout=3, pin=self._pin())
            name = (models.get("data") or [{}])[0].get("id") if ms == 200 and isinstance(models, dict) else None
        except ValueError:
            name = None
        name = name.replace("\\", "/").rsplit("/", 1)[-1] if isinstance(name, str) else None
        seen[base] = (time.monotonic(), name)
        return name

    _keys_seen = (0.0, {})

    @classmethod
    def _keys(cls):
        """{"wbridge": its key saved?}, asked of the keychain at most every 30 s, never reading a key."""
        now = time.monotonic()
        if now - cls._keys_seen[0] > 30 or set(cls._keys_seen[1]) != {WBRIDGE}:
            has = getattr(osd, "has_secret", None) or (lambda n: bool(getattr(osd, "secret", lambda n: None)(n)))
            HubApi._keys_seen = (now, {WBRIDGE: has(WBRIDGE)})
        return dict(cls._keys_seen[1])

    def hub_calls(self, limit=50):
        limit = max(1, min(500, int(limit)))
        path = self._hub().usage.log_path
        if path is None or not path.exists():
            return {"calls": []}
        with open(path, "rb") as f:  # its last 200 kB: never the whole log
            size = f.seek(0, 2)
            f.seek(max(0, size - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
        if size > 200_000:
            lines = lines[1:]  # the first line is cut
        out = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
            if len(out) >= limit:
                break
        return {"calls": out}

    def _seen_certificate(self, url):
        """The SHA-256 of the certificate the model server at url shows now (a handshake, nothing sent), or ValueError."""
        u = urlsplit(url)
        try:
            return B.fingerprint_of(u.hostname, u.port or 443)
        except (OSError, ValueError) as e:
            raise ValueError(f"Can't reach the model server at {u.hostname} in https ({_why(e)})") from None

    def _server_url(self, url):
        url = str(url or "").strip().rstrip("/")
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise ValueError("The model server's address looks like https://10.0.0.5:8080")
        if u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("The model server speaks https: its address starts with https://")
        return url, u

    def hub_test(self, url):
        """Is the model server there? https: the first time (or with a new certificate) nothing is sent: the answer is
        its certificate's fingerprint, for the owner to compare with the one its install said, and trust."""
        url, u = self._server_url(url)
        pin = ""
        if u.scheme == "https":
            seen = self._seen_certificate(url)
            if seen != self._pin():
                return {"ok": False, "untrusted": True, "fingerprint": seen,
                        "message": "Not trusted yet: compare its fingerprint with the one its install said, then trust it"}
            pin = seen
        t = time.monotonic()
        status, st = _server_call(url, "GET", "/status", pin=pin)
        ms = round((time.monotonic() - t) * 1000)
        if status != 200 or not isinstance(st, dict) or "engines" not in st:
            return {"ok": False, "message": f"Something answered at {u.hostname}, but not the model server: check the address and its port"}
        engines = {n: e.get("state") for n, e in st["engines"].items()}
        server = st.get("server") if isinstance(st.get("server"), dict) else {}
        name = server_label(url, server.get("host"))
        return {"ok": True, "message": f"{name} answered in {ms} ms", "version": server.get("version"),
                "engines": engines, "name": name}

    def _search_key_save(self, value):
        set_secret = getattr(osd, "set_secret", None)
        if set_secret is None:
            raise ValueError("this system has no keychain for keys")
        value = str(value or "").strip()
        if value and (len(value) > 512 or not value.isascii() or not value.isprintable() or " " in value):
            raise ValueError("That doesn't look like a search key: one line of plain characters, as its install gave it")
        hub = self._hub()
        if value and not hub.settings.server_url:
            raise ValueError("Set the model server's address first: the key is kept for that server")
        if value and hub.settings.server_url.startswith("https://") and not hub.settings.server_cert_sha256:
            raise ValueError("Trust the model server first (Test, then Trust): the key is kept for that server")
        # kept with the certificate of the server it is for: a server trusted later never gets it
        if not set_secret(SEARCH_KEY, f"{hub.settings.server_cert_sha256} {value}" if value else ""):
            raise ValueError("the keychain didn't take the search key")
        HubApi._keys_seen = (0.0, {})
        if self.app.hub is not None:
            self.app.hub.forget_search_key()
        return {"saved": bool(value)}

    def hub_search_test(self):
        """Does the model server take the hub's search key? Its collections' names (GET /v1/vector_stores), nothing else."""
        hub = self._hub()
        key = hub.search_key()
        if not key:
            return {"ok": False, "message": "No search key saved yet" if hub.search_key_state() is None else
                    "The search key was saved for a server trusted before this one: save it again for this one"}
        status, out = _server_call(self._server_base(), "GET", "/v1/vector_stores", pin=self._pin(), auth=key)
        if status in (401, 403):
            return {"ok": False, "message": "The model server didn't take this key: check it with its install"}
        if status != 200 or not isinstance(out, dict) or not isinstance(out.get("data"), list):
            return {"ok": False, "message": f"The model server didn't list its collections ({status})"}
        names = [str(c.get("name") or c.get("id")) for c in out["data"] if isinstance(c, dict)][:50]
        return {"ok": True, "message": f"It takes the key: {len(names)} collection{'s' * (len(names) != 1)}", "collections": names}

    def hub_server_trust(self, url, fingerprint):
        """The owner trusts the model server at url with this certificate (as Test connection showed it): saved only if
        the server shows that same one now, then the address with it."""
        url, u = self._server_url(url)
        if u.scheme != "https":
            raise ValueError("Only an https address has a certificate to trust")
        fingerprint = str(fingerprint or "").lower()
        if self._seen_certificate(url) != fingerprint:
            raise ValueError("Its certificate isn't the one you were shown: test it again")
        self.set_setting("hub", "server_cert_sha256", fingerprint)
        self.set_setting("hub", "server_url", url)
        return {"trusted": fingerprint}

    def hub_key(self, name, value):
        if name == SEARCH_KEY:  # the model server's search key: its collections, for callers granted "search"
            return self._search_key_save(value)
        if name != WBRIDGE:
            old = isinstance(name, str) and OLD_PROVIDER_NAME.fullmatch(name) and name not in BACKENDS
            if not (old and not str(value or "").strip()):  # the one thing allowed: removing an old provider's key, on request
                raise ValueError("Only Wbridge's key and the model server's search key are kept here "
                                 "(an old provider's key can be removed: send it an empty value)")
        set_secret = getattr(osd, "set_secret", None)
        if set_secret is None:
            raise ValueError("this system has no keychain for keys")
        value = str(value or "").strip()
        if not set_secret(name, value):
            raise ValueError(f"the keychain didn't take the {name} key")
        HubApi._keys_seen = (0.0, {})  # asked again next time
        backend = self.app.hub.router.backends.get(name) if self.app.hub is not None else None
        if backend is not None and hasattr(backend, "set_key"):
            backend.set_key(value)  # counted at once, not a minute later
            threading.Thread(target=self.app.hub.router.check, args=(name,), daemon=True).start()  # and its list looked at
        return {"saved": bool(value)}

    def hub_caller_add(self, name, services=None, profiles=None, daily_calls=0):
        token = self._hub().callers.add(str(name), kind="app", services=services, profiles=profiles or ["*"],
                                        daily_calls=daily_calls or 0)
        return {"token": token}

    def hub_caller_remove(self, name):
        if not self._hub().callers.remove(str(name)):
            raise KeyError(f"no caller {name}")
        return {"removed": name}

    def hub_caller_cap(self, name, daily_calls):
        if not self._hub().callers.set_cap(str(name), daily_calls):
            raise KeyError(f"no caller {name}")
        return {"name": name, "daily_calls": daily_calls}

    def hub_grant_revoke(self, id):
        if not self._hub().grants.revoke(str(id)):
            raise KeyError(f"no grant {id}")
        return {"revoked": id}

    def hub_caller_priority(self, name, priority=""):
        if not self._hub().callers.set_priority(str(name), priority):
            raise KeyError(f"no caller {name}")
        return {"name": name, "priority": priority}

    def hub_llm_test(self, profile="default", prompt=""):
        prompt = str(prompt or "").strip()[:2000]
        if not prompt:
            raise ValueError("write a short question first")
        if not self._hub().settings.on:
            raise ValueError("The hub is switched off: switch it on (Hub → Overview) to ask through it")
        return self._hub().ask_llm(profile, prompt)

    # --- Wbridge ---

    _wbridge_made = threading.Lock()

    def _wbridge(self):
        with HubApi._wbridge_made:  # two first calls at once make one client
            client = getattr(self.app, "wbridge", None)
            if client is None:
                client = self.app.wbridge = wb.Wbridge()
            return client

    def wbridge_state(self):
        return self._wbridge().state()

    def wbridge_start(self):
        return self._wbridge().start()

    def wbridge_restart(self):
        return self._wbridge().restart()

    def wbridge_stop(self, when="idle"):
        return self._wbridge().stop(when)

    def _wbridge_put(self, what, body):
        try:
            return {"ok": True, what: self._wbridge().call("PUT", f"/admin/{what}", body)}
        except wb.WbridgeError as e:
            if e.kind in ("refused", "conflict"):  # Wbridge's own words (a 400, or a 409: a broken file), as they are
                return {"ok": False, "message": str(e), "field": e.field}
            raise ValueError(str(e)) from None

    def wbridge_options(self, values):
        if not isinstance(values, dict):
            raise ValueError("values are the options to change")
        return self._wbridge_put("options", values)  # (Wbridge's PUT is the flat {NAME: value | null})

    def wbridge_backends(self, backends):
        if not isinstance(backends, list):
            raise ValueError("backends are a list")
        return self._wbridge_put("backends", {"backends": backends})

    def wbridge_models(self, models):
        if not isinstance(models, dict):
            raise ValueError("models are {name: {tries, params, …}}")
        return self._wbridge_put("models", {"models": models})  # (the aliases are Wbridge's, read-only: never sent)

    def wbridge_callers(self, callers):
        if not isinstance(callers, dict):
            raise ValueError("callers are {name: {choices: {…}}}")
        return self._wbridge_put("callers", {"callers": callers})

    # a backend's own controls (the page draws them from its `controls` list): every path part is checked here, then URL-encoded
    def _wbridge_control(self, method, path, body=None):
        """-> {ok: True, <Wbridge's answer>}; Wbridge's 400, 409 and a backend's own 403 come back as {ok: False, message}; anything
        else raises (a 502's plain reason, a 404 "no such model", a missing door) for the page to show. A list (GET) is read within
        a short time; a load or a switch (POST) may take long, and one that runs out of time says it is still going."""
        wbridge = self._wbridge()
        action = method != "GET"
        try:
            return {"ok": True, **wbridge.call(method, path, body, timeout=wbridge.action_timeout_s if action else wbridge.list_timeout_s)}
        except wb.WbridgeError as e:
            if e.kind in ("refused", "conflict"):
                return {"ok": False, "message": str(e)}
            if e.kind == "slow" and action:
                raise ValueError("Wbridge is still working on it: the list shows the result when it ends") from None
            raise ValueError(str(e)) from None

    def wbridge_backend_models(self, backend):
        return self._wbridge_control("GET", f"/admin/backends/{wb.backend_part(backend)}/models")

    def wbridge_model_action(self, backend, id, action):
        if action not in ("load", "unload"):
            raise ValueError("a model is loaded or unloaded")
        return self._wbridge_control("POST", f"/admin/backends/{wb.backend_part(backend)}/models/{wb.id_part(id)}/{action}", {})

    def wbridge_backend_modes(self, backend):
        return self._wbridge_control("GET", f"/admin/backends/{wb.backend_part(backend)}/modes")

    def wbridge_backend_mode(self, backend, mode):
        return self._wbridge_control("POST", f"/admin/backends/{wb.backend_part(backend)}/mode", {"mode": wb.mode_part(mode)})

    def wbridge_test(self, backend):
        from urllib.parse import quote
        if not isinstance(backend, str) or not re.fullmatch(r"[a-z0-9._-]+", backend) or backend in (".", ".."):
            raise ValueError("which backend? (a name: lower case letters, digits, . _ -)")
        try:
            out = self._wbridge().call("POST", f"/admin/test/{quote(backend, safe='')}", {}, timeout=120)
        except wb.WbridgeError as e:
            if e.kind in ("refused", "conflict"):
                return {"ok": False, "seconds": None, "error": str(e)}
            raise ValueError(str(e)) from None
        return {"ok": bool(out.get("ok")), "seconds": out.get("seconds"), "error": out.get("error")}

    def wbridge_key(self, value):
        value = str(value or "").strip()
        if not all(32 <= ord(c) < 127 for c in value):  # one plain line: it is sent as a header
            raise ValueError("That doesn't look like Wbridge's key: one line of plain characters")
        return self.hub_key(WBRIDGE, value)

    # --- the model server ---

    def server_state(self):
        base = self._server_base()
        status, st = _server_call(base, "GET", "/status", pin=self._pin())
        if status != 200 or not isinstance(st, dict):
            raise ValueError(f"The model server answered, but couldn't say how it is: {st.get('error') if isinstance(st, dict) and st.get('error') else 'try again'}")
        llm_model = self._llm_model(base)
        return {"server": st.get("server"), "engines": st.get("engines", {}), "gpu_free_mib": st.get("gpu_free_mib"),
                "ram_free_mib": st.get("ram_free_mib"), "queue": st.get("gpu_queue", {}), "modes": st.get("modes", {}),
                "llm_model": llm_model}

    def _server_control(self, body):
        status, out = _server_call(self._server_base(), "POST", "/gpu", body, pin=self._pin())
        if status != 200:
            raise ValueError(out.get("error") or "The model server didn't take that just now: try again")
        return out

    def server_mode(self, mode, engine="llm"):
        """One of the model server's model choices for an engine (its modes: the LLM's Lite / Fast, read-aloud's
        models), changed at its next idle moment."""
        return self._server_control({"mode": {str(engine): str(mode)}})

    def server_pin(self, engine=None):
        return self._server_control({"pin": engine})

    def server_free(self, engine):
        return self._server_control({"free": str(engine)})

    def server_free_after(self, seconds):
        return self._server_control({"free_after": seconds})

    def server_reserve(self, seconds=None):
        return self._server_control({"reserve": seconds})


ROUTES = {
    ("GET", "hub"): "hub_state", ("GET", "hub/calls"): "hub_calls", ("POST", "hub/test"): "hub_test",
    ("POST", "hub/key"): "hub_key", ("POST", "hub/search-test"): "hub_search_test",
    ("POST", "hub/server-trust"): "hub_server_trust", ("POST", "hub/callers/add"): "hub_caller_add",
    ("POST", "hub/callers/remove"): "hub_caller_remove", ("POST", "hub/callers/cap"): "hub_caller_cap",
    ("POST", "hub/llm-test"): "hub_llm_test",
    ("GET", "server"): "server_state", ("POST", "server/mode"): "server_mode", ("POST", "server/pin"): "server_pin",
    ("POST", "server/free"): "server_free", ("POST", "server/free-after"): "server_free_after",
    ("POST", "server/reserve"): "server_reserve", ("POST", "hub/callers/priority"): "hub_caller_priority",
    ("POST", "hub/grants/revoke"): "hub_grant_revoke",
    ("GET", "wbridge"): "wbridge_state", ("POST", "wbridge/start"): "wbridge_start", ("POST", "wbridge/restart"): "wbridge_restart",
    ("POST", "wbridge/stop"): "wbridge_stop", ("POST", "wbridge/options"): "wbridge_options",
    ("POST", "wbridge/backends"): "wbridge_backends", ("POST", "wbridge/models"): "wbridge_models",
    ("POST", "wbridge/callers"): "wbridge_callers", ("POST", "wbridge/backend/models"): "wbridge_backend_models",
    ("POST", "wbridge/backend/model"): "wbridge_model_action",
    ("POST", "wbridge/backend/modes"): "wbridge_backend_modes", ("POST", "wbridge/backend/mode"): "wbridge_backend_mode",
    ("POST", "wbridge/test"): "wbridge_test", ("POST", "wbridge/key"): "wbridge_key",
}
