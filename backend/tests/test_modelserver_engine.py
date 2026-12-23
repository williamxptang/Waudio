#!/usr/bin/env python3
"""One engine under the model server (backend/waudio/modelserver/engine.py), real processes, the stand-in engine
(standin_engine.py): it starts and is ready; a slow start within its deadline still starts; a hung start, a start that
exits, a crash (idle or in the middle of a request) and a wedged health check each end as "failed" within their
deadline, with a plain reason, and leave no process of the engine's group behind; a stop reaches the whole group, the
polite way first; an engine whose port already answers isn't started; a start gives up when the server stops; health
checks never go through a proxy; a broken reply (cut off, or not HTTP) is an unhealthy check, never an error, and a reply that never ends is cut off at its time limit; a failing
engine says "failed" while it is still being ended; an unloading engine says so; a load gives up when the server stops; a port in use by anything isn't taken; a log that can't be opened fails the
start plainly; a crash or a refused request during an unload or load is seen at once; unload
and load work; an engine that ignores an unload is stopped instead, and says so.

  python3 backend/tests/test_modelserver_engine.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, signal, socket as socket_module, subprocess, sys, tempfile, threading, time, urllib.request
import waits
from waits import in_time, realtime
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import psutil
from waudio.modelserver import config
from waudio.modelserver.engine import Engine

STANDIN = str(HERE / "standin_engine.py")
SCRATCH = Path(tempfile.mkdtemp(prefix="modelserver-engine-"))
made = []  # every engine made here, stopped at the end whatever happens


from scratch import free_port  # noqa: E402  (a port of this file's own block in a run: scratch.py)


def engine(*flags, start_timeout_s=3.0, port=None, **over):
    port = port or free_port()
    pidfile = str(SCRATCH / f"{port}-{len(made)}.pid")
    e = {"kind": "http", "cmd": [sys.executable, STANDIN, "--host", "127.0.0.1", "--port", str(port), "--pidfile", pidfile, *flags],
         "port": port, "device": "cpu", "ram_mib": 10, "start_timeout_s": start_timeout_s, "health_timeout_s": 0.5,
         "stop_grace_s": 2, "unload_timeout_s": 1, "unload": "/v1/unload", "load": "/v1/load", **over}
    cfg = config.parse({"server": {"status_file": str(SCRATCH / "status.json"), "check_every_s": 0.2,
                                   "health_failures": 2}, "engines": {"e": e}})
    eng = Engine(cfg.engines["e"], cfg)
    made.append(eng)
    return cfg, eng, pidfile


def pids(pidfile):
    for _ in range(int(100 * waits.SLOW)):  # 5 s, stretched on a busy machine
        if os.path.exists(pidfile) and open(pidfile).read().strip():
            return [int(p) for p in open(pidfile).read().split()]
        time.sleep(0.05)
    raise AssertionError(f"the stand-in never wrote {pidfile}")


def exits(e):
    waits.wait_until(lambda: e.proc.poll() is not None, what="the stand-in to exit")


def alive(p):
    try:
        return psutil.Process(p).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def gone(ps, within=3.0):
    assert ps, "no processes to check"
    end = time.monotonic() + within
    while time.monotonic() < end:
        if not any(alive(p) for p in ps):
            return True
        time.sleep(0.05)
    return False


def it_starts_is_ready_and_stops_with_its_whole_group():
    mark = SCRATCH / "mark"
    cfg, e, pf = engine("--child", "--mark", str(mark))
    t = time.monotonic()
    assert e.start() == "ready", e.reason
    in_time(time.monotonic() - t, 2.5, "a start within its limit")
    ps = pids(pf)
    assert len(ps) == 3, ps  # the engine and its two children
    assert e.check() == "ready"
    e.stop()
    assert e.state == "stopped" and gone(ps), "a stop leaves nothing of the engine's group"
    assert mark.exists() and mark.read_text() == "term", "the polite stop (SIGTERM) reached the whole group"


def a_slow_start_within_its_deadline_still_starts():
    cfg, e, pf = engine("--start-s", "1.2", start_timeout_s=3)
    assert e.start() == "ready", e.reason
    e.stop()


def a_hung_start_fails_within_its_deadline_and_leaves_nothing():
    cfg, e, pf = engine("--hang", start_timeout_s=1.5)
    t = time.monotonic()
    assert e.start() == "failed"
    took = time.monotonic() - t
    assert took >= 1.4, took  # never before its deadline
    if realtime("a hung start ended by its deadline plus the stop's grace"):
        assert took < 1.5 + 2 + 1, took
    assert "1.5 s" in e.reason and "ready" in e.reason, e.reason
    assert gone(pids(pf))


def a_start_that_exits_fails_with_its_exit_code():
    cfg, e, pf = engine("--die-starting", "0.3", start_timeout_s=5)
    t = time.monotonic()
    assert e.start() == "failed"
    in_time(time.monotonic() - t, 2, "a start that exits seen when it exits, not at the deadline")
    assert "code 3" in e.reason, e.reason


def a_crash_mid_run_is_seen_at_the_next_check():
    cfg, e, pf = engine("--crash-after", "0.5")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    exits(e)
    t = time.monotonic()
    assert e.check() == "failed"
    in_time(time.monotonic() - t, 1.0, "within a second")
    assert "exit code 3" in e.reason, e.reason
    assert gone(ps)
    e.stop()  # stopped by hand afterwards: the failure's reason stays
    assert e.state == "stopped" and "exit code 3" in e.reason, e.reason


def a_crash_in_the_middle_of_a_request_is_seen():
    cfg, e, pf = engine("--crash-in-request")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    answer = {}

    def ask():
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{e.spec.port}/slow", b"{}"), timeout=5)
            answer["ok"] = True
        except Exception as x:
            answer["error"] = type(x).__name__
    t = threading.Thread(target=ask)
    t.start()
    exits(e)  # with the request in flight
    assert e.check() == "failed" and "exit code 3" in e.reason, (e.state, e.reason)
    t.join(5)
    assert "error" in answer, answer  # the caller learns its request died, it doesn't hang
    assert gone(ps)


def a_wedged_health_check_fails_after_its_count_and_is_stopped():
    cfg, e, pf = engine("--deaf-after", "0.3", "--child")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    waits.wait_until(lambda: not e._health()[0], what="the stand-in to go deaf")
    t = time.monotonic()
    states = [e.check() for _ in range(cfg.health_failures)]
    assert states[-1] == "failed" and all(x == "ready" for x in states[:-1]), states
    in_time(time.monotonic() - t, cfg.health_failures * (e.spec.health_timeout_s + 0.3) + e.spec.stop_grace_s + 0.5, "failed health checks end it in time")
    assert "health" in e.reason, e.reason
    assert gone(ps), "a wedged engine is stopped so its memory comes back"


def an_engine_whose_port_already_answers_isnt_started():
    cfg, first, pf = engine()
    assert first.start() == "ready", first.reason
    cfg2, second, pf2 = engine(port=first.spec.port)  # a second engine set up on the same port
    assert second.start() == "failed" and "in use" in second.reason, second.reason
    assert not os.path.exists(pf2), "nothing was launched"
    assert first.check() == "ready", "the first engine is untouched"
    first.stop()


def a_start_gives_up_when_the_server_stops():
    cfg, e, pf = engine("--hang", start_timeout_s=10)
    abort = threading.Event()
    threading.Timer(0.5, abort.set).start()
    t = time.monotonic()
    assert e.start(abort=abort) == "stopped" and "while starting" in e.reason, (e.state, e.reason)
    in_time(time.monotonic() - t, 0.5 + e.spec.stop_grace_s + 1, "ended within its grace")
    assert gone(pids(pf))


def health_checks_never_go_through_a_proxy():
    """In a fresh process whose environment names a proxy from the start (Python builds its default opener once, so
    the proxy has to be there before any request), the engine still reaches its own server on 127.0.0.1."""
    port = free_port()
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "from waudio.modelserver import config\nfrom waudio.modelserver.engine import Engine\n"
        "cfg = config.parse({'server': {'status_file': %r}, 'engines': {'e': {'kind': 'http', 'cmd': [sys.executable, %r, '--host', '127.0.0.1',"
        " '--port', '%d'], 'port': %d, 'device': 'cpu', 'ram_mib': 10, 'start_timeout_s': 3, 'health_timeout_s': 0.5,"
        " 'stop_grace_s': 2}}})\n"
        "e = Engine(cfg.engines['e'], cfg)\nstate = e.start()\nchecked = e.check() if state == 'ready' else state\n"
        "e.stop()\nprint(state, checked)\n") % (str(HERE.parent), str(SCRATCH / "status-proxy.json"), STANDIN, port, port)
    env = {**os.environ, "http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
    env.pop("no_proxy", None); env.pop("NO_PROXY", None)
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=20)
    assert r.stdout.split() == ["ready", "ready"], (r.stdout, r.stderr[-500:])


def a_broken_reply_counts_as_unhealthy_never_as_an_error():
    """A reply cut off mid-body, or a status line that isn't HTTP, is a failed health check like any other: the start
    fails within its deadline, the watch fails the engine after its count, and nothing raises."""
    cfg, e, pf = engine("--bad-status", start_timeout_s=1.5)
    t = time.monotonic()
    assert e.start() == "failed" and "ready within" in e.reason, (e.state, e.reason)
    in_time(time.monotonic() - t, 1.5 + e.spec.health_timeout_s + 1, "noticed within a health check")
    cfg, e, pf = engine("--garble-after", "0.2")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    assert ps
    time.sleep(0.4)
    states = [e.check() for _ in range(cfg.health_failures + 1)]
    assert states[-1] == "failed" and "health" in e.reason, (states, e.reason)
    assert gone(ps), "a failed engine is stopped"


def a_failing_engine_says_failed_while_it_is_still_being_ended():
    """Its leader crashed, a child that ignores SIGTERM keeps the group alive for the 2 s grace: during that time the
    engine already says "failed", so nobody counts on it."""
    cfg, e, pf = engine("--crash-after", "0.3", "--child")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    assert len(ps) == 3
    exits(e)  # the leader; its children live on
    t = threading.Thread(target=e.check)
    t.start()
    time.sleep(0.5)
    mid_stop = alive(ps[2])  # the stubborn child, before the SIGKILL
    state = e.state
    t.join(10)
    assert mid_stop and state == "failed", (mid_stop, state)
    assert gone(ps)


def a_reply_that_never_ends_is_cut_off_at_its_time_limit():
    """A 200 that trickles one byte at a time: each check still ends within health_timeout_s, and after the count the
    engine is failed and stopped."""
    cfg, e, pf = engine("--trickle-after", "0.2")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    waits.wait_until(lambda: not e._health()[0], what="the stand-in to trickle")
    took = []
    for _ in range(cfg.health_failures):
        t = time.monotonic()
        state = e.check()
        took.append(time.monotonic() - t)
    assert state == "failed" and "health" in e.reason, (state, e.reason)
    in_time(max(took[:-1] or took), e.spec.health_timeout_s + 0.5, "each health check within its timeout")  # the last one also ends the engine
    assert gone(ps)


def an_engine_says_unloading_while_it_frees_its_memory():
    cfg, e, pf = engine("--unload-s", "2", unload_timeout_s=15)  # wide: a slow machine's delay isn't the engine's
    assert e.start() == "ready", e.reason
    t = threading.Thread(target=e.unload)
    t.start()
    time.sleep(0.3)
    mid = e.state
    t.join(20)
    assert mid == "unloading" and e.state == "unloaded", (mid, e.state)
    e.stop()


def a_load_gives_up_when_the_server_stops():
    cfg, e, pf = engine("--load-s", "10", start_timeout_s=15)
    assert e.start() == "ready", e.reason
    assert e.unload() == "unloaded"
    abort = threading.Event()
    threading.Timer(0.3, abort.set).start()
    t = time.monotonic()
    e.load(abort=abort)
    in_time(time.monotonic() - t, 1.5, "within 1.5 s")
    e.stop()
    assert e.state == "stopped"


def a_log_that_cant_be_opened_fails_the_start_plainly():
    """Its log folder can't be made (a file stands in its way): the start fails with the reason, launches nothing,
    and nothing is left "starting"."""
    blocker = SCRATCH / f"not-a-folder-{time.time_ns()}"
    blocker.write_text("")
    cfg, e, pf = engine()
    cfg.log_dir = str(blocker / "logs")
    assert e.start() == "failed" and "log" in e.reason, (e.state, e.reason)
    assert not os.path.exists(pf), "nothing was started"


def a_crash_or_refusal_during_an_unload_or_load_is_seen_at_once():
    """Not at the deadline (10 s here) and not as "didn't unload": the reason says what happened."""
    cases = [  # (flags, other settings, step, state, words in the reason)
        (("--crash-in-unload",), {}, "unload", "failed", "exited with code 3 while unloading"),
        (("--die-on-unload",), {}, "unload", "failed", "exited with code 3 while unloading"),  # during the request
        (("--crash-in-load",), {}, "load", "failed", "exited with code 3 while loading"),
        ((), {"unload": "/v1/nope", "load": "/v1/load"}, "unload", "stopped", "unload request failed"),
        ((), {"load": "/v1/nope"}, "load", "failed", "load request failed"),
    ]
    assert cases
    for flags, over, step, want, words in cases:
        cfg, e, pf = engine(*flags, start_timeout_s=10, unload_timeout_s=10, **over)
        assert e.start() == "ready", e.reason
        ps = pids(pf)
        if step == "load":
            if over.get("load") == "/v1/nope":
                e.spec.unload = "/v1/unload"
            assert e.unload() == "unloaded", e.reason
        t = time.monotonic()
        state = getattr(e, step)()
        assert state == want and words in e.reason, (flags, over, state, e.reason)
        in_time(time.monotonic() - t, 3, f"{flags} within 3 s")
        assert gone(ps)


def a_port_in_use_by_anything_isnt_taken():
    """Something listens on the port but never answers (not HTTP at all): still not started."""
    import socket as socket_module
    cfg, e, pf = engine()
    with socket_module.socket() as s:
        s.bind(("127.0.0.1", e.spec.port))
        s.listen()
        assert e.start() == "failed" and "in use" in e.reason, (e.state, e.reason)
    assert not os.path.exists(pf), "nothing was started"


def unload_and_load_work():
    cfg, e, pf = engine()
    assert e.start() == "ready", e.reason
    assert e.unload() == "unloaded" and e.check() == "unloaded"
    assert e.load() == "ready" and e.check() == "ready"
    e.stop()


def an_engine_that_ignores_an_unload_is_stopped_and_says_so():
    cfg, e, pf = engine("--ignore-unload")
    assert e.start() == "ready", e.reason
    ps = pids(pf)
    t = time.monotonic()
    assert e.unload() == "stopped"
    in_time(time.monotonic() - t, e.spec.unload_timeout_s + e.spec.stop_grace_s + 1, "an unload within its timeout and grace")
    assert "didn't unload" in e.reason, e.reason
    assert gone(ps)


def the_stand_ins_children_are_ready_before_it_listens():
    """The stand-in engine with --child: from the moment its port answers, both its children run with their SIGTERM
    handlers set (the polite one leaves on SIGTERM, the stubborn one stays), however slowly they start (a busy
    machine; here each child's Python takes half a second more to start, through a sitecustomize of its own)."""
    slow = Path(tempfile.mkdtemp())
    (slow / "sitecustomize.py").write_text("import sys, time\nif sys.argv[:1] == ['-c']:\n    time.sleep(0.5)\n")
    port = free_port()
    p = subprocess.Popen([sys.executable, STANDIN, "--host", "127.0.0.1", "--port", str(port), "--child"],
                         start_new_session=True, env={**os.environ, "PYTHONPATH": str(slow)})
    try:
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                socket_module.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.01)
        children = psutil.Process(p.pid).children()
        assert len(children) == 2, children  # (both there when it first answers)
        for child in children:
            child.terminate()
        running = lambda: [c for c in children if c.is_running() and c.status() != psutil.STATUS_ZOMBIE]  # (a child
        end = time.monotonic() + 2                                    # that left stays a zombie: its parent never reaps it)
        while len(running()) > 1 and time.monotonic() < end:
            time.sleep(0.05)
        assert len(running()) == 1, running()  # the polite one left, the stubborn one ignored it
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:  # (it had ended already: what failed is said above, not hidden by this)
            pass
        p.wait()


try:
    the_stand_ins_children_are_ready_before_it_listens()
    it_starts_is_ready_and_stops_with_its_whole_group()
    a_slow_start_within_its_deadline_still_starts()
    a_hung_start_fails_within_its_deadline_and_leaves_nothing()
    a_start_that_exits_fails_with_its_exit_code()
    a_crash_mid_run_is_seen_at_the_next_check()
    a_crash_in_the_middle_of_a_request_is_seen()
    a_wedged_health_check_fails_after_its_count_and_is_stopped()
    an_engine_whose_port_already_answers_isnt_started()
    a_start_gives_up_when_the_server_stops()
    health_checks_never_go_through_a_proxy()
    a_broken_reply_counts_as_unhealthy_never_as_an_error()
    a_load_gives_up_when_the_server_stops()
    a_port_in_use_by_anything_isnt_taken()
    a_crash_or_refusal_during_an_unload_or_load_is_seen_at_once()
    a_log_that_cant_be_opened_fails_the_start_plainly()
    a_failing_engine_says_failed_while_it_is_still_being_ended()
    a_reply_that_never_ends_is_cut_off_at_its_time_limit()
    an_engine_says_unloading_while_it_frees_its_memory()
    unload_and_load_work()
    an_engine_that_ignores_an_unload_is_stopped_and_says_so()
finally:
    for eng in made:
        eng.stop()
print("model server engine checks: ok")
