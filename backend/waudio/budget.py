"""The most memory the app's models may use ([memory] limit_percent, Settings → General), and what is really free.

The App owns one Budget and registers its models with it (add). Every model load asks first (admit): what is loaded,
being loaded and this one must be within the limit, and this one must fit in the memory free now, with a reserve (a
sixteenth of the Mac's RAM) left for the Mac. When it doesn't, idle models go, least recently used first, until it
does — none, if even all of them would not be enough; if it still doesn't fit, NoRoom says so in a sentence the owner
is shown. All sizes are GiB (what macOS calls GB); a model's is its weight files' size × FACTOR, the same figure for
every decision and for the page's "In use".

A load under way holds a reservation, so two loads can't both take the same free memory. Its worker may already hold
part of that memory, which must not count twice: a reservation keeps the free memory expected once its model is in
(free when admitted, less its size), and a later load may count on no more than the smallest of that and what is free
now — not on free now less every reservation. A model unloaded meanwhile gives its size back to what is expected.

release() of a registered model is "unload if idle": atomic, True when it did, from any thread, and it never waits for
a lock (a model that is busy, loading or being replaced says no), so loads on several threads can't deadlock. idle() is
the same question without doing it: what would be there to unload.
"""
import contextlib, logging, threading, time
from dataclasses import dataclass
from pathlib import Path

from . import NAME

GIB = 2**30
FACTOR = 1.27     # loaded memory / weight files, measured: 2.3 -> 2.9, 4.6 -> 5.7, 45 -> 57.1 GiB
SETTLE_S = 3.0    # an ended worker's memory may take a moment to come back
STALE_S = 5.0     # the page's "free" is this old at most (vm_stat is not run for every look)
PERCENT = 60      # [memory] limit_percent's usual value,
PERCENTS = 10, 75  # and its range

log = logging.getLogger("waudio")


def estimate(folder):
    """What the model in this folder takes once loaded (GiB); 0.0 when there is nothing to go by (no check then)."""
    if not folder:
        return 0.0
    try:
        return sum(p.stat().st_size for p in Path(folder).expanduser().rglob("*.safetensors")) * FACTOR / GIB
    except OSError:
        return 0.0


def room(budget, key, need, unloaded=False):
    """Around a model load. budget None (an engine made bare: tests, tools): no check. need() -> GiB. unloaded: a model
    has just gone to make way, so its memory may still be on its way."""
    return budget.admit(key, need(), unloaded=unloaded) if budget is not None else contextlib.nullcontext()


def refusal(error):
    """The budget's sentence behind this error (or behind its cause), else None: its words quote nothing of the
    owner's, so they may be shown and logged."""
    while error is not None:
        if isinstance(error, NoRoom):
            return str(error)
        error = error.__cause__
    return None


class NoRoom(Exception):
    """A model that doesn't fit. detail: the numbers alone; reason: "limit", "free" or "pressure"."""

    def __init__(self, name, detail, advice, reason):
        super().__init__(f"Not enough memory for {name}: {detail}.{' ' + advice if advice else ''}")
        self.detail, self.reason = detail, reason


@dataclass
class Model:
    name: str          # as a sentence says it: "the voice"
    loaded: object     # () -> bool
    size: object       # () -> GiB, of the one loaded
    used: object       # () -> time.monotonic() of its last use
    idle: object       # () -> bool
    release: object    # () -> bool: unload if idle


@dataclass(eq=False)
class Load:
    key: str
    need: float
    expected: float | None  # free memory once it is in


def _say(gib):
    return f"{round(gib, 1):g}"


def _platform(name, unknown):
    from . import platforms as osd  # here: a model worker imports the engine, and needs none of it
    return getattr(osd, name, lambda: unknown)()


class Budget:
    def __init__(self, cfg, total=None, free=None, pressure=None):
        """cfg: the live [memory] table. total() -> bytes, free() -> decimal GB, pressure() -> 1 normal / 2 warning /
        4 critical (None: this computer's own, platforms)."""
        self.cfg = cfg
        self._total = total or (lambda: _platform("total_memory_bytes", None))
        self._free_gb = free or (lambda: _platform("free_memory_gb", None))
        self.pressure = pressure or (lambda: _platform("memory_pressure", 1))
        self.models = {}  # key -> Model
        self.loads = []   # reservations under way
        self.lock = threading.Lock()  # one decision at a time
        self.here = threading.local()
        self.seen = (float("-inf"), None)  # (when, free) for the page

    def add(self, key, name, loaded, size, used, idle, release):
        self.models[key] = Model(name, loaded, size, used, idle, release)

    # ---------- the numbers ----------
    def total(self):
        total = self._total()
        return total / GIB if total else None

    def free(self):
        free = self._free_gb()
        return None if free is None else free * 1e9 / GIB

    def percent(self):
        try:  # a hand-edited config.toml can hold anything
            return min(max(int(self.cfg.get("limit_percent", PERCENT)), PERCENTS[0]), PERCENTS[1])
        except (TypeError, ValueError, OverflowError):
            return PERCENT

    def limit(self):
        total = self.total()
        return None if total is None else total * self.percent() / 100

    def reserve(self):
        total = self.total()
        return 0.0 if total is None else total / 16

    def held(self, without=None):
        """{key: GiB} of the models loaded or being loaded; `without`: one being replaced counts as gone."""
        held = {k: m.size() for k, m in list(self.models.items()) if k != without and m.loaded()}
        for load in list(self.loads):
            if load.key != without:
                held[load.key] = max(held.get(load.key, 0.0), load.need)
        return held

    def status(self):
        """For the settings page, in whole GB: {"total", "limit", "used", "free"} (None: not known)."""
        if time.monotonic() - self.seen[0] > STALE_S:
            self.seen = (time.monotonic(), self.free())
        whole = lambda x: None if x is None else round(x)
        return {"total": whole(self.total()), "limit": whole(self.limit()), "used": whole(sum(self.held().values())),
                "free": whole(self.seen[1])}

    # ---------- decisions ----------
    def _available(self, free):
        """Free memory a new load may count on: what is free now, or less when loads under way still have to take theirs."""
        return None if free is None else min([free] + [l.expected for l in list(self.loads) if l.expected is not None])

    def _lacks(self, key, need, free, freed=0.0):
        """-> None (it fits), "limit" or "free"; freed: as if that much were unloaded."""
        limit = self.limit()
        if limit is not None and sum(self.held(key).values()) - freed + need > limit:
            return "limit"
        available = self._available(free)
        if available is not None and need > available + freed - self.reserve():
            return "free"
        return None

    def _refuse(self, key, need, name, free, reason):
        if reason == "limit":
            return NoRoom(name, f"it needs about {_say(need)} GB; {NAME} may use {_say(self.limit())} GB and "
                          f"{_say(sum(self.held(key).values()))} GB is in use",
                          "Raise Memory for models in Settings → General, or unload a model.", reason)
        available = self._available(free)
        kept = "" if need > available else f", and {_say(self.reserve())} GB of that is left for the Mac"
        return NoRoom(name, f"it needs about {_say(need)} GB; only {_say(available)} GB is free on this Mac{kept}",
                      "Quit other apps.", reason)

    def _idle(self, without=None, keep=()):
        """The models that could be unloaded now, [(key, Model)], least recently used first."""
        loading = {l.key for l in list(self.loads)}
        found = [(k, m) for k, m in list(self.models.items())
                 if k != without and k not in keep and k not in loading and m.loaded() and m.idle()]
        return sorted(found, key=lambda km: km[1].used())

    def _release(self, key, model, why):
        """-> the GiB it gave back (0.0: it turned out to be in use)."""
        size = model.size()
        if not model.release():
            return 0.0
        log.info(f"memory: {model.name} unloaded ({why}, about {_say(size)} GB)")
        for load in list(self.loads):
            if load.expected is not None:
                load.expected += size
        return size

    def _settled(self, key, need, free, want):
        """free, measured again until it is `want` or more, or nothing more is missing, or SETTLE_S is over."""
        end = time.monotonic() + SETTLE_S
        while free is not None and free < want and self._lacks(key, need, free) == "free" and time.monotonic() < end:
            time.sleep(0.1)
            free = self.free()
        return free

    def check(self, key, need, name=None):
        """NoRoom when it wouldn't fit even with every idle model unloaded; nothing is unloaded."""
        with self.lock:
            if not need:
                return
            free = self.free()
            if reason := self._lacks(key, need, free, sum(m.size() for _, m in self._idle(key))):
                raise self._refuse(key, need, name or self.models[key].name, free, reason)

    def take(self, key, need, name=None, keep=(), unloaded=False):
        """Room for this load, unloading idle models as needed -> its reservation (give it to done()). keep: models
        that must stay; unloaded: the caller has just unloaded something, so free memory may still be on its way."""
        background = getattr(self.here, "background", False)
        name = name or self.models[key].name
        if background and self.pressure() > 1:
            raise NoRoom(name, "the Mac is short of memory", "", "pressure")
        with self.lock:
            expected = None
            if need:
                free = self.free()
                if unloaded:
                    free = self._settled(key, need, free, float("inf"))
                if self._lacks(key, need, free):
                    idle = [] if background else self._idle(key, keep)  # a start's load never unloads another
                    if reason := self._lacks(key, need, free, sum(m.size() for _, m in idle)):
                        raise self._refuse(key, need, name, free, reason)  # nothing unloaded: it wouldn't help
                    for k, model in idle:
                        if not self._lacks(key, need, free):
                            break
                        if size := self._release(k, model, f"room for {name}"):
                            free = self._settled(key, need, self.free(), free + 0.8 * size if free is not None else 0.0)
                    if reason := self._lacks(key, need, free):
                        raise self._refuse(key, need, name, free, reason)
                if free is not None:
                    expected = self._available(free) - need
            load = Load(key, need, expected)
            self.loads.append(load)
        return load

    def done(self, load):
        """The load has finished, or failed."""
        self.loads.remove(load)

    @contextlib.contextmanager
    def admit(self, key, need, name=None, unloaded=False):
        load = self.take(key, need, name, unloaded=unloaded)
        try:
            yield
        finally:
            self.done(load)

    @contextlib.contextmanager
    def background(self):
        """Loads on this thread meanwhile are a start's: they unload nothing, and don't happen under memory pressure."""
        self.here.background = True
        try:
            yield
        finally:
            self.here.background = False

    def housekeeping(self):
        """Every few seconds: under memory pressure the largest idle model goes (one a time: each loads again at its
        next use); over the limit (it was lowered), idle ones until it fits."""
        with self.lock:
            if self.pressure() >= 2:
                for key, model in sorted(self._idle(), key=lambda km: km[1].size(), reverse=True):
                    if self._release(key, model, "the Mac is short of memory"):
                        break
            limit = self.limit()
            if limit is None:
                return
            for key, model in self._idle():
                if sum(self.held().values()) <= limit:
                    break
                self._release(key, model, "over the memory limit")
