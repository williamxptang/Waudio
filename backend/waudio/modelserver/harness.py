"""The GPU queue's priority harness (owner 2026-12-12: "we need a better harness of priority"): the real GpuQueue
(gpuqueue.py) driven by a seeded, mixed day of calls on stand-in engines that take the model server's measured times
(the LLM's start 11 s, read-aloud's 0.5 s …), all of them scaled down (--scale) so minutes run in seconds, and the
queue's own clocks (AGE_S, IDLE_LOOK_S, RETRY_AGAIN_S) scaled with them. Nothing is started, nothing is on a GPU. The
clock is the real one, scaled: not a virtual clock, so a run's numbers move a little with the machine's load (compare
policies on the same run, as the summary does).

It runs the same calls twice, as the queue orders them now ("priority": by class, then arrival, a long wait moving a
call up) and first come, first served ("fifo", the queue before 2026-12-12), and says for each class how long its calls
waited (median, 95th percentile, longest, in the model server's seconds), how many were refused (their wait would have
been longer than their limit), how often the card was empty, and how many times an engine was started.

    python3 -m waudio.modelserver.harness [--minutes 10] [--scale 0.05] [--seed 1]
                                                             [--policy both|priority|fifo] [--free-after 60] [--json]

The workload (calls per minute and how long each holds its engine, in the model server's seconds) is WORKLOAD: the app's
own read-aloud and chat (live), another program's chat (normal) and a batch job's long calls (background).
"""
import argparse, json, math, random, statistics, threading, time
from types import SimpleNamespace

from . import gpuqueue
from .config import PRIORITIES

# (name, engine, class, calls a minute, seconds each call holds its engine, its wait limit): an assumed day, not a
# measured one. Measured: the LLM's typical answer (call_s 10 s, staging 11 s) and a read-aloud piece (call_s 5 s);
# the other program's and the batch job's lengths, and every rate, are assumptions to be replaced by the call log's
WORKLOAD = [
    ("read-aloud", "read-aloud", "live", 1.5, 5.0, 60.0),
    ("chat", "llm", "live", 1.0, 10.0, 60.0),
    ("program", "llm", "normal", 2.0, 15.0, 120.0),
    ("batch", "llm", "background", 4.0, 20.0, 900.0),
]
ENGINES = {  # name: (GPU MiB, slots, seconds to start, seconds to stop): measured on the model server (phase 1, 5)
    "llm": (7500, 4, 11.0, 1.1),
    "read-aloud": (4400, 1, 0.5, 0.5),
}
CARD_MIB = 8192


class _Engine:
    def __init__(self, name, mib, slots, start_s, stop_s, scale):
        self.spec = SimpleNamespace(name=name, device="gpu", card=0, slots=slots, call_s=10.0 * scale,
                                    ready_s=start_s * scale, keep_slots=False, unload="", port=0, modes={}, mode="",
                                    gpu_mib=mib, start_timeout_s=start_s * scale * 10, model_name=lambda mode=None: name)
        self.start_s, self.stop_s = start_s * scale, stop_s * scale
        self.state, self.reason, self.ending = "stopped", "", False


class _Server:
    """What the queue needs of its supervisor: engines that start and stop in their (scaled) times on one card."""

    def __init__(self, scale, free_after_s):
        self.engines = {n: _Engine(n, *v, scale=scale) for n, v in ENGINES.items()}
        self.loading, self.abort = set(), threading.Event()
        # no folder made: the harness never keeps an owner's choice (gpu.json), and reading one that isn't there is {}
        self.cfg = SimpleNamespace(status_file="/nonexistent-gpu-harness/status.json", gpu_free_after_s=free_after_s,
                                   gpu_home="")
        self.lock = threading.Lock()
        self.starts = 0

    def _held(self, but=None):
        return sum(e.spec.gpu_mib for n, e in self.engines.items()
                   if n != but and e.state in ("starting", "ready", "stopping"))

    def fits(self, name):
        with self.lock:
            ok = self._held(name) + self.engines[name].spec.gpu_mib <= CARD_MIB
        return ok, "" if ok else "no room"

    def ensure(self, name):
        e = self.engines[name]
        with self.lock:
            if e.state == "ready":
                return True, ""
            if self._held(name) + e.spec.gpu_mib > CARD_MIB:
                e.state = "refused"  # as the ledger leaves it: the queue then frees the card and asks again
                return False, "no room"
            e.state = "starting"
            self.starts += 1
        time.sleep(e.start_s)
        e.state = "ready"
        return True, ""

    def stop(self, name, reason=""):
        e = self.engines[name]
        if e.state == "stopped":
            return
        e.state = "stopping"
        time.sleep(e.stop_s)
        e.state, e.reason = "stopped", reason

    def unload(self, name):
        self.stop(name)
        return "stopped"


def run(minutes=10.0, scale=0.05, seed=1, policy="priority", free_after_s=60.0, workload=None):
    """One run. -> its summary: per class {calls, refused, wait_p50, wait_p95, wait_max} (the model server's seconds),
    empty (the share of the time the card held nothing), starts."""
    workload = workload or WORKLOAD
    kept = gpuqueue.AGE_S, gpuqueue.IDLE_LOOK_S, gpuqueue.RETRY_AGAIN_S
    gpuqueue.AGE_S, gpuqueue.IDLE_LOOK_S, gpuqueue.RETRY_AGAIN_S = (kept[0] * scale, max(kept[1] * scale, 0.01),
                                                                     kept[2] * scale)
    srv = _Server(scale, free_after_s * scale if free_after_s >= 0 else -1.0)
    q = gpuqueue.GpuQueue(srv)
    if policy == "fifo":
        q._key = lambda t, now: (0, t.seq)  # the queue before classes: arrival order only
    rnd = random.Random(seed)
    calls = []  # (at, kind, engine, class, holds, limit), in the model server's seconds
    for kind, engine, cls, per_min, holds, limit in workload:
        at = 0.0
        while True:
            at += rnd.expovariate(per_min / 60.0)
            if at >= minutes * 60:
                break
            calls.append((at, kind, engine, cls, holds * rnd.uniform(0.6, 1.4), limit))
    calls.sort()
    results = []
    lock = threading.Lock()

    def one(kind, engine, cls, holds, limit):
        t0 = time.monotonic()
        try:
            t = q.enter(engine, limit * scale, priority=cls)
        except gpuqueue.Busy:
            with lock:
                results.append((cls, None))
            return
        waited = (time.monotonic() - t0) / scale
        time.sleep(holds * scale)
        q.leave(t)
        with lock:
            results.append((cls, waited))

    empty, samples, stop = [0], [0], threading.Event()

    def sample():
        while not stop.wait(0.01):
            samples[0] += 1
            if srv._held() == 0:
                empty[0] += 1

    threading.Thread(target=sample, daemon=True).start()
    start = time.monotonic()
    threads = []
    try:
        for at, kind, engine, cls, holds, limit in calls:
            delay = start + at * scale - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            th = threading.Thread(target=one, args=(kind, engine, cls, holds, limit), daemon=True)
            th.start()
            threads.append(th)
        for th in threads:
            th.join(max(limit for *_, limit in workload) * scale + 30)
    finally:
        stop.set()
        q.close()
        gpuqueue.AGE_S, gpuqueue.IDLE_LOOK_S, gpuqueue.RETRY_AGAIN_S = kept
    out = {"policy": policy, "minutes": minutes, "scale": scale, "seed": seed, "free_after_s": free_after_s,
           "empty": round(empty[0] / max(samples[0], 1), 3), "starts": srv.starts, "classes": {}}
    for cls in PRIORITIES:
        waits = sorted(w for c, w in results if c == cls and w is not None)
        out["classes"][cls] = {
            "calls": sum(1 for c, _ in results if c == cls),
            "refused": sum(1 for c, w in results if c == cls and w is None),
            "wait_p50": round(statistics.median(waits), 1) if waits else None,
            "wait_p95": round(waits[min(len(waits) - 1, math.ceil(0.95 * len(waits)) - 1)], 1) if waits else None,
            "wait_max": round(waits[-1], 1) if waits else None,
        }
    return out


def table(runs):
    lines = [f"{'policy':9} {'class':11} {'calls':>5} {'refused':>7} {'p50 s':>7} {'p95 s':>7} {'max s':>7}"]
    for r in runs:
        for cls, v in r["classes"].items():
            lines.append(f"{r['policy']:9} {cls:11} {v['calls']:>5} {v['refused']:>7} "
                         + " ".join(f"{'-' if v[k] is None else v[k]:>7}" for k in ("wait_p50", "wait_p95", "wait_max")))
        lines.append(f"{r['policy']:9} the card was empty {r['empty'] * 100:.0f} % of the time; {r['starts']} starts")
    return "\n".join(lines)


def main(argv=None):
    a = argparse.ArgumentParser(description="The GPU queue's priority harness (the real queue, scaled time).")
    a.add_argument("--minutes", type=float, default=10.0, help="the model server's minutes of calls")
    a.add_argument("--scale", type=float, default=0.05, help="real seconds per model-server second")
    a.add_argument("--seed", type=int, default=1)
    a.add_argument("--policy", choices=("both", "priority", "fifo"), default="both")
    a.add_argument("--free-after", type=float, default=60.0, help="an idle card emptied after (s); below 0: never")
    a.add_argument("--json", action="store_true", help="the summaries as JSON")
    args = a.parse_args(argv)
    runs = [run(args.minutes, args.scale, args.seed, p, args.free_after)
            for p in (("priority", "fifo") if args.policy == "both" else (args.policy,))]
    print(json.dumps(runs, indent=1) if args.json else table(runs))


if __name__ == "__main__":
    main()
