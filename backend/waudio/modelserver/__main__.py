"""The model server's command line:

  python -m waudio.modelserver --config FILE check [--need-front]
                                                     read the settings; list the engines, or say what's wrong
                                                     (--need-front: settings without a front door and an engine
                                                     with role "llm" are wrong too: a deploy's check)
  python -m waudio.modelserver --config FILE run      start the engines marked autostart and watch them until stopped
                                                     (SIGTERM, SIGINT or SIGHUP stop it and every engine); with
                                                     [server] listen set, the front door answers there (front.py)
  python -m waudio.modelserver --config FILE status   what the server last wrote, and whether it is running: exit 0
                                                     running, 3 not running (as an init script's status says it),
                                                     anything else = the check itself broke; a server runs while it
                                                     holds its lock file
  python -m waudio.modelserver --config FILE wait [--timeout S] [--since EPOCH]
                                                     a health check: until a running server (started after --since,
                                                     if given: a deploy passes the moment before it started the server)
                                                     has every autostart engine ready and, with [server] listen set,
                                                     its front door answering in https with the certificate its
                                                     settings name (exit 0), or one failed or was
                                                     refused, the server isn't running (none came up within
                                                     NO_SERVER_S, or it exited), or the time ran out (exit 1, with
                                                     the reason). The default time is every autostart engine's start
                                                     limit, plus 60 s.
"""
import argparse, json, logging, os, signal, sys, threading, time

from .identity import NAME
from .procname import name_process
from . import config, tls
from .supervisor import AlreadyRunning, Supervisor, server_pid, server_running

NO_SERVER_S = 20.0  # wait: no server holding the lock this long after the wait began = it didn't come up


def read_status(cfg):
    return json.loads(open(cfg.status_file, encoding="utf-8").read())


def main(argv=None):
    a = argparse.ArgumentParser(prog="python -m waudio.modelserver")
    a.add_argument("--config", required=True, help="the settings file (TOML)")
    a.add_argument("command", choices=("check", "run", "status", "wait"))
    a.add_argument("--timeout", type=float, help="wait: how long, in seconds")
    a.add_argument("--since", type=float, help="wait: only a server started at or after this time (seconds since 1970)")
    a.add_argument("--need-front", action="store_true", help="check: refuse settings without a front door and an LLM")
    args = a.parse_args(argv)
    try:
        cfg = config.load(args.config)
    except config.ConfigError as e:
        print(f"settings: {e}", file=sys.stderr)
        return 2
    if args.command == "check":
        if args.need_front and not (cfg.listen and cfg.role("llm")):  # a deploy needs the one way in
            print(f"settings: {args.config} has no front door ([server] listen) or no engine with role = \"llm\": "
                  f"add them (see packaging/linux/modelserver.example.toml)", file=sys.stderr)
            return 2
        for name, e in cfg.engines.items():
            mem = f"GPU {e.card}: {e.gpu_mib} MiB, RAM {e.ram_mib} MiB" if e.device == "gpu" else f"CPU, RAM {e.ram_mib} MiB"
            start = "starts with the server" if e.autostart else "started on demand"
            print(f"{name}: {e.kind}, {mem}, ready within {e.start_timeout_s:g} s, {start}")
        print(f"settings ok: {len(cfg.engines)} engines")
        return 0
    if args.command == "status":
        return status(cfg)
    if args.command == "wait":
        default = sum(e.start_timeout_s for e in cfg.engines.values() if e.autostart) + 60
        return wait(cfg, args.timeout if args.timeout is not None else default, args.since)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s model server: %(message)s")
    name_process(f"{NAME.lower()}-server")  # what ps and top call it on the model server's machine
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    from .front import FrontDoorError
    try:
        Supervisor(cfg).run(stop)
    except (AlreadyRunning, FrontDoorError) as e:
        print(f"not started: {e}", file=sys.stderr)
        return 1
    return 0


NOT_RUNNING = 3  # status's exit when no server runs: 1 (a Python error, a broken install) never reads as "not running"


def status(cfg):
    running = server_running(cfg)  # the lock first: a server with no status file yet is still a running server
    try:
        st = read_status(cfg)
    except (OSError, ValueError) as e:
        if running:
            print(f"a server is running (pid {server_pid(cfg) or '?'}) but has no status yet ({cfg.status_file}: {e})")
            return 0
        print(f"no status yet ({cfg.status_file}: {e})", file=sys.stderr)
        return NOT_RUNNING
    st = st if isinstance(st, dict) else {}
    srv = st.get("server") if isinstance(st.get("server"), dict) else {}
    if running and srv.get("state") == "stopping":
        print(f"server {srv.get('version')} stopping (pid {srv.get('pid')})")
    elif running:
        print(f"server {srv.get('version')} running (pid {srv.get('pid')})")
    elif srv.get("state") == "stopped":
        print(f"the server is stopped (it was {srv.get('version')}, pid {srv.get('pid')}); its engines when it stopped:")
    else:
        print(f"the server isn't running: it ended without stopping (pid {srv.get('pid')}); what it said last:")
    engines = st.get("engines") if isinstance(st.get("engines"), dict) else {}
    for name, e in engines.items():
        e = e if isinstance(e, dict) else {"state": "unreadable"}
        reason = e.get("reason") or ""
        print(f"{name}: {e.get('state', '?')}{' — ' + reason if reason else ''} (since {e.get('since', '?')})")
    return 0 if running else NOT_RUNNING


def wait(cfg, timeout, since=None):
    """Until a running server (started at or after since, if given) has every autostart engine ready and, with a front
    door, that door answers in https with the certificate its settings name. -> exit code."""
    begun, t0 = since or 0, time.monotonic()
    end = t0 + timeout
    want = [n for n, e in cfg.engines.items() if e.autostart]
    last, seen_running = "no status from a server started since then", False
    while time.monotonic() < end:
        try:  # the status first, then the lock: a server that starts in between is seen next round, never as gone
            st = read_status(cfg)
            fresh = st["server"]["started_at"] >= begun and isinstance(st.get("engines"), dict)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            st, fresh = None, False
        holder = server_pid(cfg)
        running = holder is not None
        seen_running = seen_running or running
        if running and fresh and st["server"].get("pid") != holder:  # an older server's file: this one hasn't written
            fresh = False
        if seen_running and not running and not fresh:  # it held the lock, then left without a word of its own
            print("not ready: the server went away before it wrote its status", file=sys.stderr)
            return 1
        if fresh and not running:
            print(f"not ready: the server exited (it was {st['server'].get('state')}, pid {st['server'].get('pid')})",
                  file=sys.stderr)
            return 1
        if fresh and st["server"].get("state") == "stopping":
            print(f"not ready: the server is stopping (pid {st['server'].get('pid')})", file=sys.stderr)
            return 1
        if not running and not seen_running and time.monotonic() - t0 > NO_SERVER_S:
            print(f"not ready: no server came up within {NO_SERVER_S:g} s", file=sys.stderr)
            return 1
        if fresh:
            eng = {n: e if isinstance(e, dict) else {"state": "unreadable"} for n, e in st["engines"].items()}
            bad = [f"{n} {eng[n].get('state')}: {eng[n].get('reason') or 'no reason given'}" for n in want
                   if eng.get(n, {}).get("state") in ("failed", "refused")]
            if bad:
                print("not ready: " + "; ".join(bad), file=sys.stderr)
                return 1
            waiting = [n for n in want if eng.get(n, {}).get("state") != "ready"]
            if cfg.listen and st["server"].get("front") != cfg.listen:  # its front door isn't answering yet
                waiting.append(f"the front door on {cfg.listen}")
            if not waiting and cfg.listen:  # it answers in https, as callers see it (OSError: its certificate too)
                try:
                    if tls.tls_context(cfg) is not None:
                        tls.answers(cfg, timeout=max(0.5, min(5, end - time.monotonic())))  # (about --timeout at most)
                except OSError as e:
                    waiting.append(f"the front door over https ({e})")
            if not waiting:
                print(f"ready: {', '.join(want)} (server {st['server'].get('version')}, pid {st['server'].get('pid')})")
                return 0
            last = "waiting for " + ", ".join(waiting)
        time.sleep(0.5)
    print(f"not ready within {timeout:g} s ({last})", file=sys.stderr)
    return 1

if __name__ == "__main__":
    sys.exit(main())
