"""The GPU queue (plan 6 phase 5): each GPU card's calls by their class, then in arrival order, whatever the model.

A call's class (owner 2026-12-12): "live" (someone is waiting: dictation, read-aloud, a chat), "normal" or
"background" (batch work), as the Mac's hub says it for each of its callers (X-Waudio-Priority, trusted from the
owner's control addresses only; any other caller gets [server] default_priority). A call of a higher class goes
before the lower ones waiting; a call that has waited AGE_S moves up a class (so batch work is never starved); within a
class, arrival order. A running call is never cut, whatever its class.

Every call for a GPU engine joins its card's queue and is let in only from the front (the first by class and arrival):
- its engine is ready and has a free slot: the call runs (calls for the engine that holds the card run side by side,
  up to its `slots`, while they are at the front);
- its engine isn't ready: it is started (or loaded back) if it fits beside what holds the card now; if it doesn't, the
  queue waits until the holders' running calls have finished (a running call is never cut), frees them (unload where
  the engine can, else stop; the LLM's prompt slots saved first when it keeps them, `keep_slots`) and makes the front
  call's engine ready (its slots restored).
Nothing behind the front call goes ahead of it, not even a call for the engine that holds the card.

An idle card is emptied (owner 2026-12-12: "the GPU idle and empty, only load when called for"): once no call has run
or waited on it for free_after_s ([server] gpu_free_after_s, or the owner's choice from the Mac, kept in gpu.json),
every GPU engine on it is stopped (its prompt slots saved first), unless the owner pinned one. Nothing loads an engine
again but a call for it. The owner's "unload now" stops it the same way.

The owner may reserve the GPU for other work (`reserve`, for a while or until let go): the card is emptied as soon as
its running calls end, and every GPU call meanwhile is answered 503 at once with the reason (state "reserved"), so the
Mac's hub sends it to the next backend without resting the model server's other services.

A call whose expected wait (the calls ahead, the switches they need, from learned times) is longer than its limit is
answered 503 at once with Retry-After and the reason; one still waiting at its limit is answered 503 too. A caller that
hangs up leaves the queue. CPU engines (dictation, OCR) never queue.

The owner may pin an engine to its card (`pin`): the queue never frees it, and a call that would need it freed is
refused with that reason.
"""
import http.client
import itertools
import json
import logging
import math
import threading
import time
from dataclasses import dataclass, field

from .identity import NAME
from .config import PRIORITIES, keep_gpu, keep_mode, kept_gpu

log = logging.getLogger(__name__)

RETRY_AGAIN_S = 10  # an engine whose switch failed: tried again by the queue at most this often
IDLE_LOOK_S = 0.25  # the idle thread looks at most this often
IDLE_BACKOFF_MAX_S = 600  # an engine whose emptying keeps failing: tried at most this rarely (the gap doubles up to it)
AGE_S = 60.0  # a call that has waited this long moves up one class (then another after as long again)
RANK = {p: i for i, p in enumerate(PRIORITIES)}
FREED_TRIES = 10  # after freeing the card, a start the ledger still refuses is asked again this many times, 0.5 s apart
CHEAP_TRIES = 3  # after unloading the holders, how often the start is asked before unloaded engines are stopped too
LEARN = 0.3  # the weight of the newest measurement in a learned time
HOLDS_GPU = ("starting", "ready", "loading", "unloading", "stopping")  # a GPU engine's states that take its card's memory
SETTLING = ("starting", "loading", "unloading", "stopping")
SLOT_FILE = f"{NAME.lower()}-slot{{}}.bin"  # a saved prompt slot, in the LLM's own --slot-save-path


class Busy(Exception):
    """The call can't go to its engine now: str = the reason in plain words; retry_after: seconds."""

    def __init__(self, reason, retry_after):
        super().__init__(reason)
        self.retry_after = max(1, int(math.ceil(retry_after)))


class Reserved(Busy):
    """The owner reserved the GPU for other work: no GPU call now (the hub falls back without resting the server)."""


class Gone(Exception):
    """The caller hung up while it waited."""


@dataclass
class Ticket:
    name: str
    card: int
    seq: int
    priority: str = "normal"
    arrived: float = field(default_factory=time.monotonic)
    started: float = 0.0


class GpuQueue:
    def __init__(self, sup):
        self.sup = sup
        self.cond = threading.Condition()
        self.gpu = {n: e for n, e in sup.engines.items() if e.spec.device == "gpu"}
        cards = sorted({e.spec.card for e in self.gpu.values()})
        self.waiting = {c: [] for c in cards}
        self.active = {n: [] for n in self.gpu}  # granted tickets, per engine
        self.switching = {c: None for c in cards}  # what the card is being made ready for (an engine name), or None
        self.pinned = {c: None for c in cards}
        self.call_s = {n: e.spec.call_s for n, e in self.gpu.items()}  # learned: how long a call holds its engine
        self.ready_s = {n: e.spec.ready_s for n, e in self.gpu.items()}  # learned: from stopped to ready (a start)
        self.load_s = {n: e.spec.ready_s for n, e in self.gpu.items()}  # learned: from unloaded / asleep to ready
        self.free_s = {n: 1.0 for n in self.gpu}  # learned: unloading or stopping it
        self.failure = {}  # engine -> (the Busy its last switch ended in, when): asked again after RETRY_AGAIN_S
        self._beside_no = {c: None for c in cards}  # card -> (engine, holders) that didn't fit beside each other: not
        # asked again until they change
        self.switch_started = {c: 0.0 for c in cards}  # when the card's switch began (the estimate counts it)
        self.saved_slots = {}  # engine -> slot ids saved before it was freed, restored when it is ready again
        self.last_use = {c: time.monotonic() for c in cards}
        self.seq = itertools.count()
        self.closed = threading.Event()
        self.pending_mode = {}  # engine -> the mode the owner chose, applied at its next idle moment
        self.changing = {}  # engine -> the mode it is being changed to right now
        self.modes_lock = threading.Lock()  # modes.json written one choice at a time
        self.mode_problem = {}  # engine -> why it didn't start again in its new mode (cleared by its next start)
        self.freeing = set()  # engines past the last pin check of their freeing: a pin now is refused
        if any(e.spec.modes for e in self.gpu.values()):
            threading.Thread(target=self._keep_modes, daemon=True, name="gpu modes").start()
        kept = kept_gpu(sup.cfg.status_file)  # the owner's choices from the Mac win over the settings file's
        self.free_after_s = kept.get("free_after_s", sup.cfg.gpu_free_after_s)
        self.reserved_until = kept.get("reserved_until")  # None: not reserved; 0: until let go; else a wall-clock time
        self.freed_why = {}  # engine -> why the queue last emptied it ("idle", "owner", "reserved"), till it loads again
        self.idle_failed = {}  # engine -> (failures in a row emptying it, when it may be tried again)
        self.choosing = threading.Lock()  # one owner's choice at a time: gpu.json and memory always say the same
        if sup.cfg.gpu_home:
            log.warning("GPU queue: [server] gpu_home is no longer used: an idle card is emptied instead "
                        f"(after {self.free_after_s:g} s; gpu_free_after_s)")
        threading.Thread(target=self._keep_free, daemon=True, name="gpu idle").start()

    def close(self):
        self.closed.set()
        with self.cond:
            self.cond.notify_all()

    # --- a call's way through ---

    def enter(self, name, limit, gone=None, priority="normal"):
        """Wait for name's turn on its card (by priority, then arrival), at most limit seconds. -> the Ticket (give it
        back with leave). Raises Busy (503: why, retry after; Reserved while the owner holds the GPU) or Gone (the
        caller left)."""
        card = self.gpu[name].spec.card
        self._drop_failed_pins()
        t = Ticket(name, card, next(self.seq), priority if priority in RANK else "normal")
        end = time.monotonic() + max(0.0, limit)
        q = self.waiting[card]
        try:
            with self.cond:
                self._refuse_if_reserved()
                q.append(t)
                expected = self._expected(t)
                if expected > limit:
                    raise Busy(f"{name} would wait about {expected:.0f} s, longer than this call's limit of {limit:g} s "
                               f"({self._ahead_words(t)})", expected)
                while True:
                    if gone is not None and gone.is_set():
                        raise Gone()
                    if self.sup.abort.is_set() or self.closed.is_set():
                        raise Busy("the server is stopping", 30)
                    self._refuse_if_reserved()
                    action = self._next(t) if self._first(card) is t and self.switching[card] is None else None
                    if action == "go":
                        q.remove(t)
                        t.started = time.monotonic()
                        self.active[name].append(t)
                        self.last_use[card] = t.started
                        self.freed_why.pop(name, None)
                        self.cond.notify_all()
                        return t
                    if isinstance(action, Busy):
                        raise action
                    if action is not None:  # "make" or "make-beside": done in the background, so this call keeps
                        self.switching[card] = name  # its limit and hears its caller hang up meanwhile
                        self.switch_started[card] = time.monotonic()
                        threading.Thread(target=self._switch, args=(card, name, action == "make"), daemon=True,
                                         name=f"gpu switch to {name}").start()
                    if time.monotonic() >= end:
                        raise Busy(f"{name} is still queued after {limit:g} s ({self._ahead_words(t)})",
                                   self._expected(t))
                    self.cond.wait(0.05)
        except BaseException:
            with self.cond:
                self._drop(t)
            raise

    def leave(self, t, learn=True):
        """The call is over (answered, failed or cut off): its slot is free. learn: it was a whole call (answered as
        asked), so its time counts toward the engine's usual call time; a failed or cut-off one doesn't."""
        with self.cond:
            if t in self.active.get(t.name, []):
                self.active[t.name].remove(t)
                took = time.monotonic() - t.started
                if learn:
                    self.call_s[t.name] += LEARN * (took - self.call_s[t.name])
                self.last_use[t.card] = time.monotonic()
                self.cond.notify_all()

    def _key(self, t, now):
        """A waiting call's place: its class, moved up one per AGE_S waited, then its arrival."""
        return RANK[t.priority] - int((now - t.arrived) // AGE_S), t.seq

    def _first(self, card):
        q = self.waiting[card]
        if not q:
            return None
        now = time.monotonic()
        return min(q, key=lambda a: self._key(a, now))

    def _ordered(self, card):
        now = time.monotonic()
        return sorted(self.waiting[card], key=lambda a: self._key(a, now))

    def reserved_now(self):
        """Whether the owner keeps the GPU free now (the supervisor starts no GPU engine at boot meanwhile)."""
        with self.cond:
            return self._reserved() is not None

    def _refuse_if_reserved(self):
        """(Under self.cond.) Raise Reserved while the owner holds the GPU."""
        until = self._reserved()
        if until is None:
            return
        if until == 0:
            raise Reserved("the owner keeps the GPU free for other work (until let go: Settings → Model → LLM)", 600)
        left = until - time.time()
        raise Reserved(f"the owner keeps the GPU free for other work until {time.strftime('%H:%M', time.localtime(until))}"
                       " (Settings → Model → LLM)", min(max(left, 1), 600))

    def _reserved(self):
        """(Under self.cond.) The reservation now: None, 0 (until let go) or its end; one that has ended is let go."""
        until = self.reserved_until
        if until and until <= time.time():
            self.reserved_until = None
            log.info("GPU queue: the owner's reservation of the GPU ended")
            self._keep(reserved_until=None)
            self.cond.notify_all()
            return None
        return until

    def _drop(self, t):
        if t in self.waiting[t.card]:
            self.waiting[t.card].remove(t)
            self.cond.notify_all()

    # --- deciding (under self.cond) ---

    def _holders(self, card, but):
        """The other GPU engines on card that hold (or are taking or giving back) its memory."""
        return [n for n, e in self.gpu.items()
                if n != but and e.spec.card == card and (e.state in HOLDS_GPU or e.ending or n in self.sup.loading)]

    def _next(self, t):
        """What the front ticket t does now: "go", "make" (make its engine ready, freeing the holders if it doesn't fit
        beside them), "make-beside" (try it beside holders that still run calls), a Busy to answer, or None (wait)."""
        name, e = t.name, self.gpu[t.name]
        if e.state == "ready" and name not in self.sup.loading and not e.ending:
            return "go" if len(self.active[name]) < e.spec.slots else None
        if e.state in SETTLING or e.ending or name in self.sup.loading:
            return None  # it is on its way somewhere: wait for it to settle
        failed = self.failure.get(name)
        if failed is not None and time.monotonic() - failed[1] < RETRY_AGAIN_S:  # its last switch failed: say so
            return Busy(str(failed[0]), RETRY_AGAIN_S - (time.monotonic() - failed[1]))
        holders = self._holders(t.card, name)
        pinned = self.pinned[t.card]
        if pinned in holders:
            return "make-beside" if (name, tuple(holders)) != self._beside_no[t.card] else Busy(
                f"the GPU is pinned to {pinned} by the owner, and {name} doesn't fit beside it", 60)
        if any(self.active[h] for h in holders) or any(self.gpu[h].state in SETTLING for h in holders):
            # the holders still run calls: never cut; see once whether it fits beside them, else wait for them
            return "make-beside" if (name, tuple(holders)) != self._beside_no[t.card] else None
        return "make"

    # --- doing (outside self.cond: slow) ---

    def _switch(self, card, name, free):
        """Make name ready for the front call (a background thread: the call itself keeps waiting, with its limit). A
        failure is kept for RETRY_AGAIN_S, for the calls that wait for name to hear; a surprise fails the engine
        plainly, never leaves the card stuck."""
        try:
            self._make_ready(card, name, free)
        except Busy as err:
            with self.cond:
                self.failure[name] = (err, time.monotonic())
        except Exception as err:
            log.error(f"GPU queue: switching to {name}: {type(err).__name__}: {err}")
            e = self.gpu[name]
            if e.state in SETTLING:
                e._fail(f"the switch to it failed: {type(err).__name__}: {err}")
            with self.cond:
                self.failure[name] = (Busy(f"{name} couldn't be made ready: {type(err).__name__}: {err}",
                                           RETRY_AGAIN_S), time.monotonic())
        finally:
            with self.cond:
                self.switching[card] = None
                self.cond.notify_all()

    def _make_ready(self, card, name, free):
        before = self.gpu[name].state
        if self.sup.abort.is_set():  # the server is stopping: nothing is started
            raise Busy("the server is stopping", 30)
        if not free and not self.sup.fits(name)[0]:  # beside the running holders it doesn't fit: wait for them
            with self.cond:
                self._beside_no[card] = (name, tuple(self._holders(card, name)))
            return
        ok, why, took = self._ensure(name)
        if not ok and not free and self.gpu[name].state in ("refused", "unloaded"):  # it changed its mind: wait as above
            with self.cond:
                self._beside_no[card] = (name, tuple(self._holders(card, name)))
            return
        if not ok and free and self.gpu[name].state in ("refused", "unloaded"):  # it doesn't fit: free the card
            freed = self._holders_now(card, name)
            for h in freed:  # the cheap way first: unload (or sleep) where the engine can
                self._free(h, card)
            ok, why, took = self._ensure_again(name, CHEAP_TRIES if freed else 1)
            short = not ok and self.gpu[name].state in ("refused", "unloaded")  # a load refused leaves it unloaded
            resting = self._resting(card, name) if short else []
            for h in resting:  # still no room: an unloaded engine's process still holds some of the card (breeze-server's
                self.sup.stop(h)  # CUDA context, ~0.9 GB), so it is stopped too
                log.info(f"GPU queue: stopped unloaded {h}, which still held memory, for {name}")
            if resting or (freed and not ok and self.gpu[name].state in ("refused", "unloaded")):
                ok, why, took = self._ensure_again(name, FREED_TRIES)  # what was freed may show a moment late
        e = self.gpu[name]
        with self.cond:
            if ok:
                self._beside_no[card] = None
                self.failure.pop(name, None)
                learned = self.load_s if before == "unloaded" else self.ready_s
                if before != "ready":
                    learned[name] += LEARN * (took - learned[name])
        if ok:
            self._restore_slots(name)
            return
        if e.state == "failed":
            raise Busy(f"{name} failed: {e.reason or why}", RETRY_AGAIN_S)
        if free:
            raise Busy(f"{name} can't start now: {why}", RETRY_AGAIN_S)

    def _ensure(self, name):
        """Make name ready. -> (ok, why, seconds it took): the start (or load) itself, what the queue learns."""
        if self.sup.abort.is_set():  # the server is stopping: nothing more is started
            raise Busy("the server is stopping", 30)
        t0 = time.monotonic()
        ok, why = self.sup.ensure(name)
        if ok:
            with self.cond:
                self.mode_problem.pop(name, None)  # it started fine since: nothing to say any more
        return ok, why, time.monotonic() - t0

    def _ensure_again(self, name, tries):
        """Ask for name up to tries times, 0.5 s apart, while the ledger refuses it. -> (ok, why, seconds)."""
        for i in range(tries):
            ok, why, took = self._ensure(name)
            if ok or self.gpu[name].state not in ("refused", "unloaded") or i == tries - 1 or self.sup.abort.is_set():
                return ok, why, took
            time.sleep(0.5)
        return False, "", 0.0

    def _resting(self, card, but):
        """The other GPU engines on card that are unloaded (and not pinned): their process still holds a little."""
        with self.cond:
            return [n for n, e in self.gpu.items() if n != but and e.spec.card == card and e.state == "unloaded"
                    and self.pinned[card] != n]

    def _holders_now(self, card, but):
        with self.cond:
            holders = self._holders(card, but)
            if self.pinned[card] in holders:
                raise Busy(f"the GPU is pinned to {self.pinned[card]} by the owner", 60)
            return holders

    def _free(self, name, card=None, empty=False, why=""):
        """Give back name's GPU memory: its prompt slots saved first (keep_slots), then unloaded where it can be,
        else stopped; empty: stopped whatever it can do (an unloaded engine's process still holds some of the card).
        A pin set meanwhile (card given) stops it. why: said as the stopped engine's reason."""
        e = self.gpu[name]
        if card is not None:
            with self.cond:
                if self.pinned[card] == name:
                    raise Busy(f"the GPU is pinned to {name} by the owner", 60)
        try:
            t0 = time.monotonic()
            if e.state == "ready":
                self._save_slots(name)
            if card is not None:  # a pin set while its slots were saved (a moment) still stops it; from here on, a pin
                with self.cond:   # is refused as "being freed now"
                    if self.pinned[card] == name:
                        raise Busy(f"the GPU is pinned to {name} by the owner", 60)
                    self.freeing.add(name)
            if e.spec.unload and e.state == "ready" and not empty:
                state = self.sup.unload(name)
            else:
                self.sup.stop(name, why)
                state = e.state
            took = time.monotonic() - t0
            with self.cond:
                self.free_s[name] += LEARN * (took - self.free_s[name])
            log.info(f"GPU queue: freed {name} in {took:.1f} s ({state})")
        finally:
            with self.cond:
                self.freeing.discard(name)

    # --- the LLM's prompt slots across a switch (llama-server's --slot-save-path; phase 1b: saving 0.2-0.4 s and
    #     restoring 1-1.8 s against 8-33 s to read a long prompt again) ---

    def _slots_call(self, name, path, body=None, timeout=60):
        e = self.gpu[name]
        conn = http.client.HTTPConnection("127.0.0.1", e.spec.port, timeout=timeout)
        try:
            conn.request("POST" if body is not None else "GET", path, json.dumps(body).encode() if body is not None else None,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            data = r.read(1 << 20)
            return r.status, json.loads(data) if data else None
        finally:
            conn.close()

    def _save_slots(self, name):
        if not self.gpu[name].spec.keep_slots:
            return
        saved = []
        try:
            st, props = self._slots_call(name, "/props", timeout=5)
            total = int((props or {}).get("total_slots") or 1) if st == 200 else 1
            for i in range(total):
                st, out = self._slots_call(name, f"/slots/{i}?action=save", {"filename": SLOT_FILE.format(i)})
                if st == 200 and (out or {}).get("n_saved"):
                    saved.append(i)
                elif st != 200:
                    log.warning(f"GPU queue: {name} didn't save slot {i}: {st} {str(out)[:200]}")
        except Exception as err:  # a slot not saved never stops a switch
            log.warning(f"GPU queue: saving {name}'s slots: {type(err).__name__}: {err}")
        with self.cond:
            self.saved_slots[name] = saved

    def _restore_slots(self, name):
        with self.cond:
            saved = self.saved_slots.pop(name, [])
        for i in saved:
            try:
                st, out = self._slots_call(name, f"/slots/{i}?action=restore", {"filename": SLOT_FILE.format(i)})
                if st != 200:
                    log.warning(f"GPU queue: {name} didn't restore slot {i}: {st} {str(out)[:200]}")
            except Exception as err:  # nor does one not restored
                log.warning(f"GPU queue: restoring {name}'s slot {i}: {type(err).__name__}: {err}")

    # --- the expected wait (under self.cond) ---

    def _expected(self, t):
        """Seconds t is expected to wait: what is left of a switch under way, then each call ahead of it in order (one
        for the engine on the card takes a slot, and waits only when the slots are full; one for another engine waits
        for every running call to end, the card to be freed and its engine to start), then t's own turn."""
        now = time.monotonic()
        here = [n for n in self.gpu if self.gpu[n].spec.card == t.card]
        on = {n for n in self._holders(t.card, None) if self.gpu[n].state == "ready"}
        running = {n: [max(self.call_s[n] - (now - a.started), 0.0) for a in self.active[n]] for n in here}
        wait = 0.0
        coming = self.switching[t.card]  # a switch already under way: only what is left of it
        if coming in self.gpu:
            wait += max(self._ready_time(coming) - (now - self.switch_started[t.card]), 0.0)
            on, running = {coming}, {coming: []}
        elif isinstance(coming, str) and coming.startswith("freeing ") and coming[8:] in self.gpu:  # the owner's
            freed = coming[8:]                                                                          # "free now"
            wait += max(self.free_s[freed] - (now - self.switch_started[t.card]), 0.0)
            on, running = on - {freed}, {n: rs for n, rs in running.items() if n != freed}
        order = self._ordered(t.card)
        ahead = order[:order.index(t)] if t in order else []
        for a in ahead + [t]:
            if a.name not in on:  # a switch: every running call ends, the card is freed, a.name starts
                wait += max([r for rs in running.values() for r in rs], default=0.0) \
                    + sum(self.free_s[n] for n in on) + self._ready_time(a.name)
                on, running = {a.name}, {a.name: []}
            slots = max(1, self.gpu[a.name].spec.slots)
            if len(running[a.name]) >= slots:  # the slots are full: it waits for the soonest to end
                soonest = min(running[a.name])
                wait += soonest
                running = {n: [max(r - soonest, 0.0) for r in rs] for n, rs in running.items()}
                running[a.name].remove(0.0)
            if a is not t:
                running[a.name].append(self.call_s[a.name])
        return wait

    def _ready_time(self, name):
        return self.load_s[name] if self.gpu[name].state == "unloaded" else self.ready_s[name]

    def _ahead_words(self, t):
        running = {n: len(v) for n, v in self.active.items() if v}
        parts = []
        if running:
            parts.append("running: " + ", ".join(f"{n} ×{c}" for n, c in running.items()))
        order = self._ordered(t.card)
        before = [a.name for a in order[:order.index(t)]] if t in order else []
        if before:
            parts.append(f"{len(before)} call{'s' if len(before) != 1 else ''} ahead")
        if self.pinned[t.card]:
            parts.append(f"pinned to {self.pinned[t.card]}")
        return "; ".join(parts) or "the GPU is switching"

    # --- the owner's controls and the status ---

    def _drop_failed_pins(self):
        """A pin on an engine that has failed (or was refused) keeps nothing on the card: it is let go, and said."""
        with self.cond:
            for c, n in self.pinned.items():
                if n is not None and self.gpu[n].state in ("failed", "refused"):
                    self.pinned[c] = None
                    log.warning(f"GPU queue: {n} failed while pinned: the pin is let go")
                    self.cond.notify_all()

    def pin(self, name):
        """Keep name on its card (None: unpin every card). -> (the pins now, "") or (None, why it can't be pinned):
        only an engine on its card, and not while it is being freed."""
        with self.cond:
            if name is None:
                for c in self.pinned:
                    self.pinned[c] = None
            else:
                card, e = self.gpu[name].spec.card, self.gpu[name]
                if self._reserved() is not None:
                    return None, "the owner keeps the GPU free: let it go first"
                if self.switching[card] == f"freeing {name}" or name in self.freeing:
                    return None, f"{name} is being freed now"
                if e.state not in ("ready", "starting", "loading"):
                    return None, f"{name} isn't on the card ({e.state}): a pin keeps an engine there, it doesn't load one"
                self.pinned[card] = name
            self._beside_no = {c: None for c in self._beside_no}
            self.cond.notify_all()
            return dict(self.pinned), ""

    FREED = {"owner": "unloaded by the owner: it starts again at its next call",
             "idle": "the GPU was idle: it starts again at its next call",
             "reserved": "the owner keeps the GPU free for other work"}

    def free_now(self, name, why="owner", idle_after=None):
        """Empty name off its card (stopped, its prompt slots saved first) if it runs no call: the owner's "unload now"
        (why "owner"), or the idle thread's (idle_after: only if its card has had no call running or waiting for that
        long). Nothing starts it again but a call for it. -> (True, "") or (False, why not)."""
        card = self.gpu[name].spec.card
        with self.cond:
            if idle_after is not None and (self.waiting[card] or any(self.active[n] for n in self.gpu
                                                                     if self.gpu[n].spec.card == card)
                                           or time.monotonic() - self.last_use[card] < idle_after):
                return False, "the card isn't idle"
            if self.active[name]:
                return False, f"{name} is running {len(self.active[name])} call(s); they are never cut"
            if self.switching[card] is not None:
                return False, "the GPU is switching now"
            if self.pinned[card] == name:
                return False, f"{name} is pinned; unpin it first"
            if self.gpu[name].state not in ("ready", "unloaded") or name in self.sup.loading or self.gpu[name].ending:
                return False, f"{name} isn't holding the GPU ({self.gpu[name].state})"
            self.switching[card] = f"freeing {name}"
            self.switch_started[card] = time.monotonic()  # the wait estimate counts what is left of it
        try:
            self._free(name, card, empty=True, why=self.FREED.get(why, ""))
            with self.cond:
                self.freed_why[name] = why
        except Busy as err:  # pinned meanwhile
            return False, str(err)
        finally:
            with self.cond:
                self.switching[card] = None
                self.cond.notify_all()
        return True, ""

    def set_free_after(self, seconds):
        """The owner's idle time before a card is emptied (0: at once, below 0: never), kept in gpu.json. -> (seconds,
        "") or (None, why)."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
            return None, "free_after is a number of seconds (0: at once, -1: never)"
        seconds = float(seconds) if seconds >= 0 else -1.0
        with self.choosing:
            self._keep(free_after_s=seconds)
            with self.cond:
                self.free_after_s = seconds
                self.cond.notify_all()
        return seconds, ""

    def _keep(self, **values):
        """The owner's GPU choice kept in gpu.json for the next start; one that can't be written still holds now (the
        log says it won't outlive a restart)."""
        try:
            keep_gpu(self.sup.cfg.status_file, **values)
        except OSError as err:
            log.warning(f"GPU queue: couldn't keep {', '.join(values)} in gpu.json ({err}): it holds until a restart")

    def reserve(self, seconds):
        """The owner keeps the GPU free for other work: for seconds (> 0), until let go (True), or no more (None /
        False). Every pin is let go; the card is emptied once its running calls end. Kept in gpu.json (a restart keeps
        it). -> (the reservation: None, 0 = until let go, or its end as a wall-clock time; "") or (None, why)."""
        if seconds is None or seconds is False:
            until = None
        elif seconds is True:
            until = 0.0
        elif isinstance(seconds, (int, float)) and math.isfinite(seconds) and 0 < seconds <= 7 * 86400:
            until = time.time() + float(seconds)
        else:
            return None, "reserve is a number of seconds (up to a week), true (until let go), or null (let go)"
        with self.choosing:
            self._keep(reserved_until=until)
            with self.cond:
                self.reserved_until = until
                if until is not None:
                    for c in self.pinned:
                        self.pinned[c] = None
                self.cond.notify_all()
        log.info("GPU queue: " + ("the owner let the GPU go" if until is None else "the owner keeps the GPU free "
                 + ("until let go" if until == 0 else f"until {time.strftime('%H:%M', time.localtime(until))}")))
        return until, ""

    # --- the owner's mode for an engine (the LLM: lite or fast), at its next idle moment, never mid-answer ---

    def set_mode(self, name, mode):
        """The owner's mode for name. -> (state, "") with state "now" (already so) or "next idle", or (None, why)."""
        e = self.gpu.get(name)
        if e is None or not e.spec.modes:
            return None, f"{name} has no modes"
        if mode not in e.spec.modes:
            return None, f"{name}'s modes are {', '.join(e.spec.modes)}: not {mode!r}"
        with self.modes_lock:  # the owner's last choice is what modes.json says, whatever it was
            with self.cond:
                heading = self.changing.get(name) or e.spec.mode  # where it is now, or where a change under way ends
                if mode == heading:
                    self.pending_mode.pop(name, None)
                    when = "now"
                else:
                    self.pending_mode[name] = mode  # after a change under way, if one is: never lost, never mid-answer
                    self.cond.notify_all()
                    when = "next idle"
            keep_mode(self.sup.cfg.status_file, name, mode)  # kept at once: a restart meanwhile starts in it
        return when, ""

    def _keep_modes(self):
        while not self.closed.wait(0.5):
            for name, mode in list(self.pending_mode.items()):
                try:
                    self._change_mode(name, mode)
                except Exception as err:  # never the end of the owner's changes
                    log.error(f"GPU queue: changing {name} to {mode}: {type(err).__name__}: {err}")

    def _change_mode(self, name, mode):
        """name in mode once it runs no call and none waits for it: the card held as a switch meanwhile (calls wait)."""
        e = self.gpu[name]
        card = e.spec.card
        with self.cond:
            if self.pending_mode.get(name) != mode or self.switching[card] is not None or self.active[name] \
                    or any(t.name == name for t in self.waiting[card]) or self.sup.abort.is_set():
                return
            self.switching[card] = f"changing {name} to {mode}"
            self.switch_started[card] = time.monotonic()
            self.changing[name] = mode
            self.pending_mode.pop(name, None)  # taken: a new choice from now on waits for this one to end
            self.mode_problem.pop(name, None)
        try:
            was = e.state
            on = was in ("ready", "starting", "loading")  # running: restarted in the new mode
            if was in ("unloaded", "unloading"):  # asleep, but its process is the old mode's: it ends, and the next
                self.sup.stop(name)               # call starts the new mode (never woken for nothing)
            if on:
                if was == "ready":
                    self._save_slots(name)
                self.sup.stop(name)
            e.spec.with_mode(mode)
            with self.cond:
                self.ready_s[name] = self.load_s[name] = e.spec.ready_s
            log.info(f"GPU queue: {name} is now {mode} (the owner's choice)")
            if on:
                ok, why = self.sup.ensure(name)
                if ok:
                    self._restore_slots(name)
                else:
                    log.warning(f"GPU queue: {name} didn't start again in {mode}: {why}")
                    with self.cond:
                        self.mode_problem[name] = f"It didn't start again in {mode}. The model server's log says why; the next " \
                                                  "call tries again."  # the owner's words: no exit codes
        finally:
            with self.cond:
                self.changing.pop(name, None)
                self.switching[card] = None
                self.cond.notify_all()

    def modes(self):
        """{engine: {mode, modes: {name: about}, models: {name: its model}, next}} for the engines that have modes:
        the model choices each offers (a mode's own model, else the engine's, else its own model file's name)."""
        with self.cond:
            return {n: {"mode": e.spec.mode, "modes": {m: v.get("about", "") for m, v in e.spec.modes.items()},
                        "models": {m: e.spec.model_name(m) for m in e.spec.modes},  # each its own (else its file's)
                        "next": self.pending_mode.get(n) or self.changing.get(n),
                        "problem": self.mode_problem.get(n)} for n, e in self.gpu.items()
                    if e.spec.modes}

    def snapshot(self):
        with self.cond:
            now = time.monotonic()
            out = {}
            for c, q in self.waiting.items():
                out[str(c)] = {
                    "holding": [n for n in self._holders(c, None)],
                    "pinned": self.pinned[c],
                    "switching": self.switching[c],
                    "running": {n: len(self.active[n]) for n in self.gpu if self.gpu[n].spec.card == c and self.active[n]},
                    "waiting": [{"engine": a.name, "priority": a.priority, "waited_s": round(now - a.arrived, 1)}
                                for a in self._ordered(c)],  # in the order they will go
                    "free_after_s": self.free_after_s,
                    "reserved_until": self._reserved(),  # None, 0 (until let go) or its end (a wall-clock time)
                    "freed": {n: w for n, w in self.freed_why.items() if self.gpu[n].spec.card == c  # still off
                              and self.gpu[n].state in ("stopped", "unloaded")},
                    "expect_s": {n: {"call": round(self.call_s[n], 1), "ready": round(self.ready_s[n], 1),
                                     "load": round(self.load_s[n], 1), "free": round(self.free_s[n], 1)} for n in self.gpu if self.gpu[n].spec.card == c},
                }
            return out

    # --- an idle card emptied (or a reserved one, as soon as its calls end) ---

    def _keep_free(self):
        while not self.closed.wait(IDLE_LOOK_S):
            try:
                self._drop_failed_pins()
                for card in list(self.waiting):
                    self._empty_if_idle(card)
            except Exception as err:  # never the end of emptying the card
                log.error(f"GPU queue: emptying an idle card: {type(err).__name__}: {err}")

    def _empty_if_idle(self, card):
        with self.cond:
            reserved = self._reserved() is not None
            after = 0.0 if reserved else self.free_after_s
            if after < 0 or self.sup.abort.is_set():
                return
            on = [n for n, e in self.gpu.items() if e.spec.card == card and e.state in ("ready", "unloaded")
                  and self.pinned[card] != n]
        for n in on:
            tries, not_before = self.idle_failed.get(n, (0, 0.0))
            if time.monotonic() < not_before:
                continue
            try:
                ok, _ = self.free_now(n, why="reserved" if reserved else "idle", idle_after=after)
            except Exception as err:  # it keeps failing (a stop that raises): tried less and less often, never 4 a second
                tries += 1
                gap = min(RETRY_AGAIN_S * 2 ** min(tries - 1, 6), IDLE_BACKOFF_MAX_S)
                self.idle_failed[n] = (tries, time.monotonic() + gap)
                log.error(f"GPU queue: emptying {n} failed: {type(err).__name__}: {err} (tried again in {gap:g} s)")
                continue
            self.idle_failed.pop(n, None)
            if ok:
                log.info(f"GPU queue: {n} stopped: " + ("the owner keeps the GPU free" if reserved
                                                        else f"the card was idle {after:g} s"))
