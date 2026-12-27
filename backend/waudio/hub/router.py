"""A call's way through its backends (research 2026-12-09: LiteLLM's router, Home Assistant's repairs). It routes dictation,
read-aloud and page reading between "mac" and "server"; the LLM is not routed here (every LLM call goes to Wbridge):

- the backends are the service's list in the owner's settings, in order;
- a backend that fails with a kind that allows it (busy, down, refused, fatal) is cooled down (for its Retry-After, or
  cooldown_s) and, if fallback is on, the call moves to the next one: only before the answer's first byte, never to a
  backend already tried, at most max_hops more; after the first byte a failure ends the answer ("broken"), never spliced
  with another backend's;
- a request error (user, missing, denied) never moves on and never cools a backend down;
- a backend still cooling down is skipped; if every one is, the call is told when to come back (503, Retry-After);
- health is checked in the background with a cheap probe (never an inference, never a paid call), more slowly while a
  backend keeps failing (doubling up to 10 minutes); what the owner should fix goes on the "needs attention" list.
"""
import logging, threading, time

from .errors import HubError

log = logging.getLogger("waudio")
PROBE_EVERY_S = 30.0
RETRY_MOST_S = 600.0  # a backend's Retry-After is honoured up to this long (a day's would sideline it for a day)
PROBE_MOST_S = 600.0  # a failing backend is probed less and less often, at most this far apart
DOWN_FOR_ATTENTION_S = 120.0  # unreachable this long: on the owner's list

FIXES = {  # backend -> how the owner fixes it being down or refused
    "server": "Check that its machine is on and the server runs (Settings → Hub → Model server → Test).",
    "mac": "Open Settings → Model and check this Mac's models.",
    "wbridge": "Open Settings → LLM: start Wbridge on Overview, and check its key on Settings.",
}


class Attention:
    """What the owner should look at: one entry per problem, with what happened and how to fix it; gone once fixed."""

    def __init__(self, clock=time.time):
        self.items = {}
        self.lock = threading.Lock()
        self.clock = clock

    def set(self, key, what, fix):
        with self.lock:
            old = self.items.get(key)
            self.items[key] = {"key": key, "what": what, "fix": fix, "since": old["since"] if old else self.clock()}

    def put(self, item):
        """An item from another list, as it was (its since too)."""
        with self.lock:
            self.items[item["key"]] = dict(item)

    def clear(self, key):
        with self.lock:
            self.items.pop(key, None)

    def list(self):
        with self.lock:
            return sorted(self.items.values(), key=lambda i: i["since"])


class Router:
    def shown(self, name):
        """A backend as the owner knows it (the model server by the name it gives itself, once it has said it)."""
        b = self.backends.get(name)
        if name == "server" and isinstance(getattr(b, "shown", None), str):
            return b.shown
        return self.settings.shown(name)

    def fix(self, name):
        """How the owner fixes a backend that is down or refused."""
        return FIXES.get(name, "")

    def __init__(self, settings, backends, attention=None, clock=time.monotonic):
        self.settings = settings
        self.backends = backends  # name -> Backend
        self.attention = attention or Attention()
        self.clock = clock
        self.cool = {}  # backend -> until when it is skipped
        self.fails = {}  # backend -> failures in a row (its cool-down grows with them)
        self.trying = {}  # backend -> until when the one call trying it again after its cool-down holds it (half-open)
        self.lock = threading.Lock()
        self.health = {n: {"reachable": None, "ready": None, "detail": "not checked yet", "checked": None,
                           "down_since": None} for n in backends}
        self.closed = threading.Event()

    # --- a call ---

    def plan(self, service):
        """[(backend name, model)] the call may go to, in order; HubError("missing") when none is set."""
        out = [(b, m) for b, m in self.settings.route(service) if b in self.backends and service in self.backends[b].services]
        if not out:
            raise HubError("missing", f"no backend is set for {service} (Settings → Hub)")
        return out

    def route(self, service):
        """Where a call would go now, and why not elsewhere: {"attempts": [(backend, model)] in the order they are tried,
        "skipped": [{backend, model, reason, until}]}. The one way a call is routed: call() runs its attempts, and the
        same plan the hub's own pages read. Reads the state, writes nothing.
        Reasons: fallback_off (only the first backend), cooling (until), trying_again (its cool-down is over and another call
        is trying it: until that call is answered, or until), max_hops (enough backends tried)."""
        plan = self.plan(service)
        skipped = []
        if not self.settings.fallback:  # the first backend only, cooling or not (never the next one instead)
            skipped += [{"backend": b, "model": m, "reason": "fallback_off", "until": None} for b, m in plan[1:]]
            plan = plan[:1]
        now = self.clock()
        attempts, seen = [], set()
        with self.lock:
            for name, model in plan:
                if (name, model) in seen:
                    continue
                if len(seen) > self.settings.max_hops:
                    skipped.append({"backend": name, "model": model, "reason": "max_hops", "until": None})
                    continue
                until = self.cool.get(name, 0)
                if until > now:
                    skipped.append({"backend": name, "model": model, "reason": "cooling", "until": until})
                    continue
                if self.fails.get(name):  # its cool-down is over: one call tries it again, the others wait for it
                    held = self.trying.get(name, 0)
                    if held > now:
                        skipped.append({"backend": name, "model": model, "reason": "trying_again", "until": held})
                        continue
                seen.add((name, model))
                attempts.append((name, model))
        return {"attempts": attempts, "skipped": skipped}

    def call(self, service, do, sink=None, trip=None, gone=None):
        """Run do(backend, model) on the first backend that answers. -> its result. trip (a dict) gets "tried": the
        backends tried in order, and "backend": the one that answered."""
        trip = trip if trip is not None else {}
        trip["tried"] = tried = []
        other = None  # the last failure
        full = None  # this Mac had no room: what the owner is told if nothing else answers
        way = self.route(service)
        for name, model in way["attempts"]:
            with self.lock:
                until = self.cool.get(name, 0)
            if until > self.clock():  # it failed a moment ago in this call (on another of its models): it rests
                way["skipped"].append({"backend": name, "model": model, "reason": "cooling", "until": until})
                continue
            if not self._claim(name):  # another call took it after its cool-down a moment ago: that call tries it
                way["skipped"].append({"backend": name, "model": model, "reason": "trying_again",
                                       "until": self.trying.get(name)})
                continue
            tried.append(name)
            begun = self._on_start(sink, name)
            try:
                out = do(self.backends[name], model)
            except HubError as e:
                other = e
                if gone is not None and gone.is_set():  # the caller left: not this backend's failure, and no one
                    self._let_go(name)                  # to move the call on for
                    raise HubError("broken", "the caller left") from None
                if not e.fallback:  # the caller's mistake, or a broken answer: nothing more to do for this call
                    if e.kind == "broken":  # it broke off mid-answer (a stall, a cut): it rests, as one that failed
                        self._failed(name, e)  # before its first byte would
                    else:
                        self._let_go(name)
                    raise
                full = e if e.kind == "no_room" else full
                if e.kind not in ("unsupported", "reserved", "no_room"):  # none rests the backend for its other calls
                    self._failed(name, e)
                else:
                    self._let_go(name)
                if (sink is not None and sink.started) or not self.settings.fallback:
                    raise HubError("broken" if sink is not None and sink.started else e.kind, str(e), e.retry_after) from e
                log.info(f"hub: {service} on {name} failed ({e.kind}); trying the next backend")
                continue
            except BaseException:  # a surprise: the backend isn't held for it
                self._let_go(name)
                raise
            finally:
                begun()
            self._worked(name)
            trip["backend"] = name
            return out
        waiting = [x["until"] for x in way["skipped"] if x["reason"] in ("cooling", "trying_again") and x.get("until")]
        if other is not None:  # a backend that failed: its failure is the answer
            raise full or other
        wait = min(waiting) - self.clock() if waiting else self.settings.cooldown_s
        raise HubError("busy", f"every backend for {service} failed a moment ago; try again in {wait:.0f} s", wait)

    def _on_start(self, sink, name):
        """While do() runs on name: its answer beginning (sink started) is name working again, so a backend tried after
        its rest stops holding the other calls back then, not when a long answer ends. -> undo (puts sink back)."""
        if sink is None or not hasattr(sink, "start"):
            return lambda: None
        start = sink.start

        def started(*a, **k):
            if not sink.started:
                self._worked(name)
            return start(*a, **k)

        sink.start = started
        return lambda: setattr(sink, "start", start) if sink.start is started else None

    def _claim(self, name):
        """A backend whose cool-down is over is tried again by one call at a time (half-open): -> may this call try it?"""
        now = self.clock()
        with self.lock:
            if not self.fails.get(name):
                return True
            if self.trying.get(name, 0) > now:
                return False
            self.trying[name] = now + self.settings.timeout_s
            return True

    def _let_go(self, name):
        """A call that held name after its cool-down ended without saying anything about it: the next call may try."""
        with self.lock:
            self.trying.pop(name, None)

    def _failed(self, name, e):
        """Cool name down: for its Retry-After, else for cooldown_s, doubling with each failure in a row (at most
        RETRY_MOST_S)."""
        with self.lock:
            self.trying.pop(name, None)
            self.fails[name] = self.fails.get(name, 0) + 1
            wait = e.retry_after or self.settings.cooldown_s * 2 ** (self.fails[name] - 1)
            self.cool[name] = self.clock() + min(wait, RETRY_MOST_S)
        if e.kind == "refused" and getattr(self.backends.get(name), "attend_when_not_ready", True):  # (Wbridge with no key: no)
            self.attention.set(f"{name}-refused", f"{self.shown(name)} refused the hub's key or login: {e}", self.fix(name))

    def _worked(self, name):
        with self.lock:
            self.cool.pop(name, None)
            self.fails.pop(name, None)
            self.trying.pop(name, None)
        self.attention.clear(f"{name}-refused")

    # --- health, in the background ---

    def check(self, name):
        """Probe one backend now; update its health and the owner's list."""
        try:
            reachable, ready, detail = self.backends[name].probe()
        except Exception as e:  # a probe never takes the hub down
            reachable, ready, detail = False, False, f"{type(e).__name__}: {e}"
        now = self.clock()
        with self.lock:
            h = self.health[name]
            h.update(reachable=reachable, ready=ready, detail=detail, checked=now)
            h["down_since"] = None if reachable else (h["down_since"] or now)
            down_for = now - h["down_since"] if h["down_since"] is not None else 0
        b = self.backends.get(name)
        if not reachable and down_for >= DOWN_FOR_ATTENTION_S and not getattr(b, "down_is_quiet", False):
            self.attention.set(f"{name}-down", f"{self.shown(name)} hasn't answered for {down_for / 60:.0f} min: {detail}",
                               self.fix(name))
        elif reachable:
            self.attention.clear(f"{name}-down")
        if reachable and not ready and (getattr(b, "untrusted", False) or getattr(b, "attend_when_not_ready", False)):
            self.attention.set(f"{name}-refused", f"{self.shown(name)}: {detail}", self.fix(name))
        elif reachable and (ready and getattr(b, "probe_sees_login", True) or getattr(b, "attend_when_not_ready", None) is False):
            self.attention.clear(f"{name}-refused")  # fixed (a new key, a new login): off the owner's list
        return reachable, ready

    def watch(self):
        """Probe the backends the settings use, each every PROBE_EVERY_S, a failing one less often (up to PROBE_MOST_S)."""
        def run():
            gap = {n: PROBE_EVERY_S for n in self.backends}
            due = {n: 0.0 for n in self.backends}
            while not self.closed.is_set():  # the first look at once: a page opened now says more than "checking"
                for n in self.settings.used() & set(self.backends):
                    if self.clock() < due[n] or not getattr(self.backends[n], "wants_probe", lambda: True)():
                        continue
                    ok, _ = self.check(n)
                    gap[n] = PROBE_EVERY_S if ok else min(gap[n] * 2, PROBE_MOST_S)
                    due[n] = self.clock() + gap[n]
                self.closed.wait(1.0)
        threading.Thread(target=run, daemon=True, name="hub health").start()

    def status(self):
        """Per backend: reachable, ready, detail, and a plain state: ready, busy (cooling down after a failure),
        offline (not reachable), not ready, or unknown (not checked yet)."""
        now = self.clock()
        with self.lock:
            out = {}
            for n, h in self.health.items():
                cooling = max(0, round(self.cool.get(n, 0) - now))
                state = ("unknown" if h["reachable"] is None else "offline" if not h["reachable"] else
                         "busy" if cooling else "ready" if h["ready"] else "not ready")
                out[n] = {**{k: v for k, v in h.items() if k not in ("checked", "down_since")}, "state": state,
                          "checked_s_ago": None if h["checked"] is None else round(now - h["checked"]),
                          "cooling_s": cooling}
            return out

    def close(self):
        self.closed.set()
