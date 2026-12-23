#!/usr/bin/env python3
"""The model server's command line (backend/waudio/modelserver/__main__.py) and server lifetime: running starts the
engines marked to start and stopping leaves none behind (SIGHUP too); a second server on the same settings is refused;
status says running (exit 0), stopping, stopped, or ended without stopping (exit 3: not running, so a check that
breaks, exit 1, never reads as "no server"; a damaged status file is told, never a traceback) (by whether a server holds the lock; two
askers at once never fool each other; a running server without a status file is still running), and "stopping"
from the moment the server stops; a lock taken for an instant by someone asking doesn't make a new server refuse to
start; `check` refuses a bad settings file plainly; `wait` is ready only when every autostart engine of a server started
since --since is (without --since: any running server), fails at once on a failed or refused one, fails at once
when the server is gone, never takes an older server's status for the new one's, and gives up at once when a server it saw goes away.

  python3 backend/tests/test_modelserver_cli.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, signal, sys, threading, time
from modelserver_kit import (HERE, ROOT, SCRATCH, alive, cli, http_engine, made,
                             setup, timed, toml, wait_for)
import psutil
from waudio.modelserver import engine as engine_module
import waudio.modelserver.__main__ as main_module


def running_starts_the_marked_engines_and_stopping_leaves_none():
    cfg, sup, free, status = setup({"a": http_engine("--child"), "b": http_engine(), "c": http_engine(autostart=False)})
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == sup.engines["b"].state == "ready", within=5)
        assert sup.engines["c"].state == "stopped", "not marked to start"
        ps = [e.pid for e in sup.engines.values() if e.pid]
        ps += [c.pid for p in list(ps) for c in psutil.Process(p).children(recursive=True)]
        assert len(ps) >= 4, ps
    finally:
        stop.set()
        t.join(15)
    assert not t.is_alive()
    assert wait_for(lambda: not any(alive(p) for p in ps), within=3), ps
    st = json.load(open(status))
    assert all(e["state"] == "stopped" for e in st["engines"].values()), st
    assert st["server"]["pid"] == os.getpid() and st["server"]["version"]
    import socket
    assert st["server"]["host"] == socket.gethostname(), st["server"]  # its name: the hub shows it by this


def a_hangup_stops_the_server_and_its_engines_and_a_second_server_is_refused():
    engines = {"a": http_engine(), "b": http_engine()}
    status = SCRATCH / "status-cli.json"
    settings = toml(engines, status)
    server = cli("--config", str(settings), "run")
    try:
        assert wait_for(lambda: status.exists() and all(
            e["state"] == "ready" for e in json.load(open(status))["engines"].values()), within=8), server.stderr
        ps = [e["pid"] for e in json.load(open(status))["engines"].values()]
        r = cli("--config", str(settings), "status")
        out, err = r.communicate(timeout=10)
        assert r.returncode == 0 and "running (pid" in out and "a: ready" in out, (out, err)
        r = cli("--config", str(settings), "wait", "--timeout", "5")  # a plain health check of a running server
        out, err = r.communicate(timeout=10)
        assert r.returncode == 0 and "ready: a, b" in out, (r.returncode, out, err)
        second = cli("--config", str(settings), "run")
        out, err = second.communicate(timeout=10)
        assert second.returncode == 1 and "another model server" in err, (second.returncode, err)
        server.send_signal(signal.SIGHUP)
        server.wait(15)
    finally:
        if server.poll() is None:
            server.kill()
    assert server.returncode == 0
    assert wait_for(lambda: not any(alive(p) for p in ps), within=3), ps
    st = json.load(open(status))
    assert all(e["state"] == "stopped" for e in st["engines"].values()), st
    r = cli("--config", str(settings), "status")
    out, err = r.communicate(timeout=10)
    assert r.returncode == 3 and "is stopped" in out and "a: stopped" in out, (r.returncode, out)


def a_server_that_ended_without_stopping_is_called_not_running():
    """Its last status still says "running" and is seconds old, but no server holds the lock: it isn't running."""
    engines = {"a": http_engine()}
    status = SCRATCH / "status-ended.json"
    settings = toml(engines, status)
    now = time.time()
    status.write_text(json.dumps({"server": {"pid": 1, "version": "x", "state": "running", "started_at": now,
                                             "written_at": now, "check_every_s": 0.2},
                                  "engines": {"a": {"state": "ready", "reason": "", "since": "then"}}}))
    r = cli("--config", str(settings), "status")
    out, err = r.communicate(timeout=10)
    assert r.returncode == 3 and "isn't running" in out and "a: ready" in out, (r.returncode, out)


def the_status_says_stopping_from_the_moment_the_server_stops():
    engines = {"a": http_engine("--child")}  # its stubborn child makes the stop take the 2 s grace
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == "ready", within=5)
        stop.set()
        time.sleep(0.5)
        st = json.load(open(status))
        r = cli("--config", str(settings), "status")
        out, err = r.communicate(timeout=10)
    finally:
        stop.set()
        t.join(20)
    assert st["server"]["state"] == "stopping" and st["engines"]["a"]["state"] == "stopping", st
    assert "stopping" in out.splitlines()[0], out  # the server's own line
    assert json.load(open(status))["server"]["state"] == "stopped"


def a_momentary_lock_check_doesnt_stop_a_server_starting():
    """Someone asking whether a server runs holds the lock for an instant; a server starting just then waits it out."""
    import fcntl
    engines = {"a": http_engine()}
    cfg, sup, free, status = setup(engines)
    lock = status.with_suffix(".lock")
    f = open(lock, "a+")
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)  # "asking", held a moment
    threading.Timer(0.3, f.close).start()
    stop = threading.Event()
    failed = []

    def run():
        try:
            sup.run(stop)
        except Exception as e:
            failed.append(e)
    t = threading.Thread(target=run)
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == "ready" or failed, within=5)
    finally:
        stop.set()
        t.join(20)
    assert not failed, failed


def the_command_line_checks_settings():
    r = cli("--config", str(ROOT / "packaging" / "linux" / "modelserver.example.toml"), "check")
    out, err = r.communicate(timeout=20)
    assert r.returncode == 0 and "llm" in out and "read-aloud" in out, (out, err)
    bad = SCRATCH / "bad.toml"
    bad.write_text('[server]\nstatus_file = "x.json"\n[engines.x]\nkind = "http"\ncmd = ["a", "--host", "127.0.0.1"]\nport = 1\n'
                   'device = "gpu"\nram_mib = 1\nstart_timeout_s = 1\n')  # a GPU engine without gpu_mib
    r = cli("--config", str(bad), "check")
    out, err = r.communicate(timeout=20)
    assert r.returncode != 0 and "gpu_mib" in out + err and "Traceback" not in err, (out, err)


def wait_is_ready_only_for_a_fresh_server_with_every_started_engine_ready():
    cases = [  # (flags of engine b, b's start limit, exit code, words in the output, at most this many seconds)
        (("--start-s", "0.5"), 3, 0, "ready", 10),
        (("--die-starting", "0.3"), 3, 1, "code 3", 5),
        (("--hang",), 20, 1, "refused", 3),  # refused: fails at once, not after b's 20 s start limit
    ]
    assert cases
    for flags, limit, want_rc, want, most in cases:
        engines = {"a": http_engine(), "b": http_engine(*flags, start_timeout_s=limit),
                   "later": http_engine("--hang", autostart=False)}
        cfg, sup, free, status = setup(engines)
        settings = toml(engines, status)
        status.write_text(json.dumps({"server": {"started_at": 0, "written_at": time.time(), "pid": 1, "version": "x"},
                                      "engines": {n: {"state": "ready", "reason": ""} for n in engines}}))  # an old server's
        if want == "refused":  # the ledger turns b away (RAM short), so it never starts
            sup.ledger.ram_free = lambda: cfg.margin_ram_mib + 5  # a (5 MiB) still fits; b (10 MiB) doesn't
            sup.engines["a"].spec.ram_mib = 5
        since = time.time()
        waiter = cli("--config", str(settings), "wait", "--timeout", "15", "--since", str(since))
        time.sleep(0.5)
        stop = threading.Event()
        t = threading.Thread(target=sup.run, args=(stop,))
        t0 = time.monotonic()
        t.start()
        try:
            out, err = waiter.communicate(timeout=20)
            took = time.monotonic() - t0
        finally:
            stop.set()
            t.join(20)
        assert waiter.returncode == want_rc and want in out + err, (flags, waiter.returncode, out, err)
        assert took < most, (flags, took)
        assert "later" not in out, "an engine started on demand isn't waited for"
        if want == "refused":
            assert "b refused" in err and "a refused" not in err, err


def wait_fails_at_once_when_the_server_is_gone():
    engines = {"a": http_engine(), "b": http_engine("--hang", start_timeout_s=20)}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    # a fresh status that says ready, but no server holds the lock: it ended without stopping
    now = time.time()
    status.write_text(json.dumps({"server": {"started_at": now, "written_at": now, "pid": 1, "version": "x",
                                             "state": "running"},
                                  "engines": {n: {"state": "ready", "reason": ""} for n in engines}}))
    r = cli("--config", str(settings), "wait", "--timeout", "15", "--since", str(now - 1))
    out, err = r.communicate(timeout=20)
    assert r.returncode == 1 and "exited" in err, (r.returncode, out, err)
    # a server that stops while b still starts (b's limit is 20 s): wait fails when it goes, not at its timeout
    since = time.time()
    waiter = cli("--config", str(settings), "wait", "--timeout", "15", "--since", str(since))
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["b"].state == "starting", within=5)
        stop.set()
        t0 = time.monotonic()
        out, err = waiter.communicate(timeout=20)
    finally:
        stop.set()
        t.join(20)
    assert waiter.returncode == 1 and ("exited" in err or "stopping" in err), (waiter.returncode, out, err)
    assert time.monotonic() - t0 < 5
    # no server comes up at all (its allowance, shortened for the check)
    usual = main_module.NO_SERVER_S
    main_module.NO_SERVER_S = 1.0
    try:
        status.write_text(json.dumps({"server": {"started_at": 0, "written_at": 0, "pid": 1, "version": "x"},
                                      "engines": {}}))
        t0 = time.monotonic()
        assert main_module.wait(cfg, 15, since=time.time()) == 1  # an old status: this wait is for a new server
        assert time.monotonic() - t0 < 4
    finally:
        main_module.NO_SERVER_S = usual


def wait_never_takes_an_older_servers_status_for_the_new_ones():
    """A server killed outright left its status ("running", every engine "ready"); a new server has taken the lock but
    written nothing yet: wait doesn't say ready on the old file's word. And a server writes its own status at once."""
    import fcntl
    engines = {"a": http_engine("--start-s", "2", start_timeout_s=5)}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    now = time.time()
    status.write_text(json.dumps({"server": {"pid": 1, "version": "old", "state": "running", "started_at": now,
                                             "written_at": now}, "engines": {"a": {"state": "ready", "reason": ""}}}))
    with open(status.with_suffix(".lock"), "a+") as f:  # "the new server": holds the lock, its pid written, no status yet
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
        r = cli("--config", str(settings), "wait", "--timeout", "2")
        out, err = r.communicate(timeout=10)
    assert r.returncode == 1 and "ready" not in out, (r.returncode, out, err)
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,))
    t.start()
    try:
        assert wait_for(lambda: sup.engines["a"].state == "starting", within=2)
        st = json.load(open(status))
        assert st["server"]["pid"] == os.getpid() and st["server"]["version"] != "old", st["server"]
        assert st["engines"]["a"]["state"] == "starting", st
    finally:
        stop.set()
        t.join(20)


def wait_gives_up_when_a_server_it_saw_goes_away_without_a_word():
    """A server takes the lock, then dies before it writes any status of its own: wait says so at once, not after its
    whole timeout."""
    import fcntl
    engines = {"a": http_engine()}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    status.write_text(json.dumps({"server": {"pid": 1, "version": "old", "state": "stopped", "started_at": 0,
                                             "written_at": 0}, "engines": {"a": {"state": "stopped", "reason": ""}}}))
    f = open(status.with_suffix(".lock"), "a+")
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
    threading.Timer(1.0, f.close).start()  # "it dies" a second in
    t = time.monotonic()
    r = cli("--config", str(settings), "wait", "--timeout", "15", "--since", str(time.time()))
    out, err = r.communicate(timeout=20)
    assert r.returncode == 1 and "went away" in err, (r.returncode, out, err)
    assert time.monotonic() - t < 5


def two_askers_at_once_never_see_a_server_that_isnt_there():
    """The lock file still names a dead server's pid; another asker holds the lock (shared) at that moment: status
    still says no server runs."""
    import fcntl
    engines = {"a": http_engine()}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    now = time.time()
    status.write_text(json.dumps({"server": {"pid": 99999, "version": "x", "state": "running", "started_at": now,
                                             "written_at": now}, "engines": {"a": {"state": "ready", "reason": ""}}}))
    with open(status.with_suffix(".lock"), "a+") as f:
        f.seek(0); f.truncate(); f.write("99999"); f.flush()
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)  # another asker, right now
        r = cli("--config", str(settings), "status")
        out, err = r.communicate(timeout=10)
    assert r.returncode == 3 and "isn't running" in out, (r.returncode, out, err)


def a_damaged_status_file_is_told_never_a_traceback():
    """An engine entry that isn't a table, a failed one without a reason: status still answers, "not running" (3)."""
    engines = {"a": http_engine()}
    status = SCRATCH / "status-damaged.json"
    settings = toml(engines, status)
    status.write_text(json.dumps({"server": {"pid": 1, "version": "x", "state": "stopped"},
                                  "engines": {"a": "junk", "b": {"state": "failed"}}}))
    r = cli("--config", str(settings), "status")
    out, err = r.communicate(timeout=10)
    assert r.returncode == 3 and "a: unreadable" in out and "b: failed" in out and "Traceback" not in err, (out, err)


def wait_tells_a_damaged_status_never_a_traceback():
    """A running server's fresh status whose engine entry isn't a table: wait says plainly it isn't ready."""
    import fcntl
    engines = {"a": http_engine()}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    now = time.time()
    status.write_text(json.dumps({"server": {"pid": os.getpid(), "version": "x", "state": "running", "started_at": now,
                                             "written_at": now, "check_every_s": 0.2}, "engines": {"a": "junk"}}))
    with open(status.with_suffix(".lock"), "a+") as f:  # a server holds the lock: this process, by its pid
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
        r = cli("--config", str(settings), "wait", "--timeout", "1")
        out, err = r.communicate(timeout=15)
    assert r.returncode == 1 and "not ready" in err and "Traceback" not in err, (r.returncode, out, err)


def a_running_server_without_a_status_file_is_still_running():
    import fcntl
    engines = {"a": http_engine()}
    cfg, sup, free, status = setup(engines)
    settings = toml(engines, status)
    assert not status.exists()
    with open(status.with_suffix(".lock"), "a+") as f:  # a server holds the lock; its status file is gone
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
        r = cli("--config", str(settings), "status")
        out, err = r.communicate(timeout=10)
    assert r.returncode == 0 and "running" in out and "no status yet" in out, (r.returncode, out, err)


try:
    timed(running_starts_the_marked_engines_and_stopping_leaves_none)
    timed(a_hangup_stops_the_server_and_its_engines_and_a_second_server_is_refused)
    timed(a_server_that_ended_without_stopping_is_called_not_running)
    timed(the_status_says_stopping_from_the_moment_the_server_stops)
    timed(a_momentary_lock_check_doesnt_stop_a_server_starting)
    timed(the_command_line_checks_settings)
    timed(wait_is_ready_only_for_a_fresh_server_with_every_started_engine_ready)
    timed(wait_fails_at_once_when_the_server_is_gone)
    timed(wait_never_takes_an_older_servers_status_for_the_new_ones)
    timed(wait_gives_up_when_a_server_it_saw_goes_away_without_a_word)
    timed(two_askers_at_once_never_see_a_server_that_isnt_there)
    timed(a_running_server_without_a_status_file_is_still_running)
    timed(a_damaged_status_file_is_told_never_a_traceback)
    timed(wait_tells_a_damaged_status_never_a_traceback)
finally:
    for s in made:
        s.stop_all()
print("model server command line checks: ok")
