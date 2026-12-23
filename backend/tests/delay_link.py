#!/usr/bin/env python3
"""A stand-in for the internet between the engine and a model worker, for tests: it starts the worker
command after "--" and passes the bytes both ways late, as a link far away would.

  delay_link.py [--delay-ms 40] [--jitter-ms 20] [--stall-p 0.01 | --stall-every 100] [--stall-ms 200] [--rate-mbps 0]
                [--silence-after S] [--close-after S] [--stats FILE] -- <worker command…>

  --delay-ms       one way (a round trip is twice this)
  --jitter-ms      each piece's delay varies by up to this much; bytes never overtake each other (as TCP)
  --stall-p/-ms    a piece now and then waits this much longer (a lost packet sent again)
  --stall-every N  every Nth piece each way waits --stall-ms longer: 1 % with N = 100, as often as random drops
                   but evenly spread (a piece is what one read takes in: up to 64 kB, heartbeats included), so
                   a measurement of fewer than N pieces meets at most one each way, or none
  --rate-mbps      the link's speed (0: no limit): a big message takes its time to cross
  --silence-after  after S seconds nothing more gets through either way, yet nothing closes (a cut
                   cable, a sleeping router): nothing more is read either, so a sender's buffers fill
                   and its writes block, as they do on a real cut; only a deadline can notice
  --close-after    after S seconds both ways close (the other end hung up)
  --stats FILE     at the end, the bytes that crossed each way: {"up": n, "down": n}

Ends when the worker does, or when its engine side closes.
"""
import argparse, json, os, random, subprocess, sys, threading, time


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--delay-ms", type=float, default=40)
    p.add_argument("--jitter-ms", type=float, default=20)
    p.add_argument("--stall-p", type=float, default=0.0)
    p.add_argument("--stall-ms", type=float, default=200)
    p.add_argument("--stall-every", type=int, default=0)
    p.add_argument("--rate-mbps", type=float, default=0)
    p.add_argument("--silence-after", type=float, default=None)
    p.add_argument("--close-after", type=float, default=None)
    p.add_argument("--stats", default=None)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    rng = random.Random(a.seed)
    began = time.monotonic()
    worker = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    counts = {"up": 0, "down": 0}
    lock = threading.Lock()

    def silent():
        return a.silence_after is not None and time.monotonic() - began >= a.silence_after

    def carry(src_fd, dst, name):
        """Read from src as it comes; write each piece to dst once its time has come, in order."""
        due_last = 0.0
        pieces = 0
        pending = []  # (due, bytes)
        cond = threading.Condition()
        done = [False]

        def writer():
            while True:
                with cond:
                    while not pending and not done[0]:
                        cond.wait()
                    if not pending:
                        break
                    due, data = pending[0]
                wait = due - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                with cond:
                    pending.pop(0)
                if silent():
                    continue  # lost on the way, and nobody is told
                try:
                    dst.write(data)
                    dst.flush()
                except (OSError, ValueError):
                    return
            try:
                dst.close()
            except OSError:
                pass

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        while True:
            if silent():  # nothing more is taken in: the sender's pipe fills and its writes block
                time.sleep(3600)
            try:
                data = os.read(src_fd, 8192 if a.rate_mbps else 65536)
            except OSError:
                data = b""
            if not data:
                break
            with lock:
                counts[name] += len(data)
            now = time.monotonic()
            delay = (a.delay_ms + rng.uniform(-a.jitter_ms, a.jitter_ms)) / 1000
            pieces += 1
            if (a.stall_p and rng.random() < a.stall_p) or (a.stall_every and pieces % a.stall_every == 0):
                delay += a.stall_ms / 1000
            send_time = len(data) * 8 / (a.rate_mbps * 1e6) if a.rate_mbps else 0.0
            due = max(due_last + send_time, now + delay + send_time)  # never before the piece in front of it
            due_last = due
            with cond:
                pending.append((due, data))
                cond.notify()
            if send_time:  # take no more than the link carries: a fast sender's pipe fills and its writes wait, as with TCP
                time.sleep(max(0.0, due - delay - time.monotonic()))
        if silent():
            return t  # a silent link never says it ended
        with cond:
            done[0] = True
            cond.notify()
        return t

    def close_later():
        time.sleep(a.close_after)
        for f in (worker.stdin, sys.stdout.buffer):
            try:
                f.close()
            except OSError:
                pass
        worker.kill()
        os._exit(0)

    if a.close_after is not None:
        threading.Thread(target=close_later, daemon=True).start()
    up = threading.Thread(target=lambda: carry(sys.stdin.buffer.fileno(), worker.stdin, "up"), daemon=True)
    up.start()
    down = carry(worker.stdout.fileno(), sys.stdout.buffer, "down")
    down.join()
    code = worker.wait()
    if a.stats:
        with lock:
            with open(a.stats, "w") as f:
                json.dump(counts, f)
    while silent():  # the link stays "up" and silent until the engine gives up on it and kills us
        time.sleep(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
