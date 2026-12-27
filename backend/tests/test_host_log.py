#!/usr/bin/env python3
"""The macOS host (packaging/macos/Host.swift): a settings URL's token never reaches host.log (the WAUDIO_URL= and
WAUDIO_SETTINGS= lines are kept with the token hidden, every other line as it is), every line it logs goes
through that rule, and host.log is the owner's only (0600). And its end: an engine whose app is gone quits by itself
(macos.py `_read_host`: stdin closed → `host_gone`, app.py's quit; the process ended 10 s later if still alive, at once
with nothing registered), and the host ends the app on SIGTERM, SIGINT and SIGHUP like Quit (read from its source).

  python3 backend/tests/test_host_log.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: swiftc
import io, logging, os, re, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from modelserver_kit import timed

ROOT = Path(__file__).resolve().parents[2]
HOST = (ROOT / "packaging" / "macos" / "Host.swift").read_text()
sys.path.insert(0, str(ROOT / "backend"))
from waits import wait_until
from waudio.platforms import macos as mac


def a_settings_token_never_reaches_the_log():
    rule = re.search(r"    static func redacted\(.*?\n    }\n", HOST, re.S)
    assert rule, "Host.swift has no redacted(_:)"
    cases = [  # (a backend line, what host.log keeps)
        ("WAUDIO_URL=http://127.0.0.1:51234/?t=abcDEF123_-x", "WAUDIO_URL=http://127.0.0.1:51234/?t=(hidden)"),
        ("WAUDIO_SETTINGS=http://127.0.0.1:51234/?t=abc#model/llm", "WAUDIO_SETTINGS=http://127.0.0.1:51234/?t=(hidden)#model/llm"),
        ("WAUDIO_SETTINGS=http://127.0.0.1:9/?x=1&t=abc", "WAUDIO_SETTINGS=http://127.0.0.1:9/?x=1&t=(hidden)"),
        ("plugins: 1 found (examples.hello-hub)", "plugins: 1 found (examples.hello-hub)"),  # every other line as it is
        ("a line about ?t=not-a-url", "a line about ?t=not-a-url"),
    ]
    assert cases
    checks = "\n".join(f'check(AppDelegate.redacted({swift(a)}), {swift(b)})' for a, b in cases)
    src = ("import Foundation\nvar failed = false\nfunc check(_ got: String, _ want: String) {\n"
           "    if got != want { print(\"got \\(got), want \\(want)\"); failed = true }\n}\n"
           "enum AppDelegate {\n" + rule.group(0) + "}\n" + checks + "\nprint(failed ? \"failed\" : \"ok\")\n")
    work = Path(tempfile.mkdtemp())
    (work / "log.swift").write_text(src)
    built = subprocess.run(["nice", "-n", "10", "swiftc", "-o", str(work / "log"), str(work / "log.swift")],
                           capture_output=True, text=True, timeout=240)
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(work / "log")], capture_output=True, text=True, timeout=20)
    assert ran.stdout.strip() == "ok", ran.stdout


def every_line_it_logs_goes_through_the_rule():
    writes = [line for line in HOST.splitlines() if "logHandle?.write(" in line]  # every write, however it ends
    assert writes, "the host logs no line"
    assert all("AppDelegate.redacted(" in w or "kept.joined" in w for w in writes), writes
    assert "kept = text.split" in HOST and "map { AppDelegate.redacted(String($0)) }" in HOST, "stderr through the rule too"


def the_log_is_the_owners_only():
    assert re.search(r"createFile\(atPath: file\.path, contents: nil, attributes: \[\.posixPermissions: 0o600\]\)", HOST)
    assert re.search(r"setAttributes\(\[\.posixPermissions: 0o600\], ofItemAtPath: file\.path\)", HOST), \
        "an older host.log (0644) is made the owner's only too"


def swift(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Stage:
    """Stdin and os._exit stood in for; HOST_COMMANDS as given. Puts everything back."""
    def __init__(self, commands, text="", delay=10):
        self.commands, self.text, self.delay = commands, text, delay
        self.exits, self.lines = [], []

    def __enter__(self):
        self.saved = (sys.stdin, os._exit, dict(mac.HOST_COMMANDS), mac.HOST_GONE_EXIT_S)
        sys.stdin = io.StringIO(self.text)
        os._exit = lambda code=0: self.exits.append(code)
        mac.HOST_COMMANDS.clear(); mac.HOST_COMMANDS.update(self.commands)
        mac.HOST_GONE_EXIT_S = self.delay
        self.handler = logging.Handler()
        self.handler.emit = lambda r: self.lines.append(r.getMessage())
        logging.getLogger("waudio").addHandler(self.handler)
        logging.getLogger("waudio").setLevel(logging.INFO)
        return self

    def __exit__(self, *a):
        logging.getLogger("waudio").removeHandler(self.handler)
        sys.stdin, os._exit, commands, mac.HOST_GONE_EXIT_S = self.saved
        mac.HOST_COMMANDS.clear(); mac.HOST_COMMANDS.update(commands)


def a_closed_stdin_runs_the_engines_quit():
    quit_calls = []
    with Stage({"host_gone": lambda: quit_calls.append(1)}, text="WAUDIO_DO nothing_known\n") as s:
        mac._read_host()
        assert quit_calls == [1], quit_calls
        assert s.exits == [], "it waits 10 s before it ends the process itself"
        assert s.lines == ["host gone: quitting"], s.lines


def a_pipe_closed_by_the_other_end_is_the_same():
    quit_calls = []
    r, w = os.pipe()
    with Stage({"host_gone": lambda: quit_calls.append(1)}):
        sys.stdin = os.fdopen(r)
        os.write(w, b"WAUDIO_PERMISSIONS {}\n"); os.close(w)  # the app ends: its end of the pipe closes
        mac._read_host()
        assert quit_calls == [1], quit_calls
        sys.stdin.close()


def with_nothing_registered_it_exits_at_once():
    with Stage({}) as s:
        mac._read_host()
        assert s.exits == [0], s.exits
        assert s.lines == ["host gone: quitting"], s.lines


def a_quit_that_does_not_end_the_process_is_followed_by_an_exit():
    quit_calls = []
    with Stage({"host_gone": lambda: quit_calls.append(1)}, delay=0.2) as s:
        mac._read_host()
        assert wait_until(lambda: s.exits == [0], 5), s.exits  # the stand-in quit left the process alive
        assert quit_calls == [1]


def a_quit_that_fails_is_followed_by_an_exit_too():
    def broken():
        raise RuntimeError("quit failed")
    with Stage({"host_gone": broken}, delay=0.2) as s:
        mac._read_host()
        assert wait_until(lambda: s.exits == [0], 5), s.exits


def an_open_stdin_quits_nothing():
    quit_calls = []
    r, w = os.pipe()
    with Stage({"host_gone": lambda: quit_calls.append(1)}):
        sys.stdin = os.fdopen(r)
        t = threading.Thread(target=mac._read_host, daemon=True); t.start()
        t.join(0.5)
        assert t.is_alive() and quit_calls == [], quit_calls
        os.close(w); t.join(5)
        assert not t.is_alive() and quit_calls == [1]
        sys.stdin.close()


def the_app_registers_the_command_and_the_host_ends_on_signals():
    app = (ROOT / "backend" / "waudio" / "app.py").read_text()
    assert re.search(r"HOST_COMMANDS\.update\([^)]*host_gone=lambda: osd\.run_on_main\(self\.quit\)", app, re.S), \
        "app.py registers host_gone as its quit, run on the main thread (AppKit's)"
    host = HOST
    assert "for sig in [SIGTERM, SIGINT, SIGHUP] {" in host, "all three signals"
    loop = host.split("for sig in [SIGTERM, SIGINT, SIGHUP] {")[1].split("\n}\n")[0]
    assert loop.index("signal(sig, SIG_IGN)") < loop.index("makeSignalSource"), "ignored first, then the source"
    assert "NSApp.terminate(nil)" in loop and "source.resume()" in loop


def build_swift(name, source):
    work = Path(tempfile.mkdtemp())
    (work / f"{name}.swift").write_text(source)
    built = subprocess.run(["nice", "-n", "10", "swiftc", "-o", str(work / name), str(work / f"{name}.swift")],
                           capture_output=True, text=True, timeout=240)
    assert built.returncode == 0, built.stderr
    return work, work / name


def the_host_ends_the_app_on_each_signal_and_quits_the_engine_in_order():
    """The host's real signal block and applicationWillTerminate, cut out of Host.swift and run: each of SIGTERM, SIGINT
    and SIGHUP reaches the terminate path; at the quit the engine's stdin is closed first (it quits by itself on that),
    SIGTERM only after 4 s, so an engine that ends on EOF is not sent a signal and one that ignores EOF still ends; what
    mac-driver left in other apps is put back once, after the engine has ended (it can't ask for more by then)."""
    signals = HOST.split("var signalSources")[1].split("app.setActivationPolicy")[0]
    quit_fn = re.search(r"    func applicationWillTerminate\(.*?\n    }\n", HOST, re.S)
    assert signals and quit_fn, "Host.swift has no signal block or no applicationWillTerminate"
    src = ("import AppKit\nimport Foundation\n"
           "class Eyes { var ends: [Bool] = []; var engine: Process?; func end() { ends.append(engine!.isRunning) } }\n"
           "class Stub: NSObject, NSApplicationDelegate {\n    let driver = Eyes()\n"
           "    var backend: Process?\n    var toChild: FileHandle?\n    var quitting = false\n    var logHandle: FileHandle?\n"
           + quit_fn.group(0) +
           "}\nlet args = CommandLine.arguments\n"
           "if args[1] == \"quit\" {\n"  # the quit on its own: a child that reads its stdin and ends, or keeps running after EOF
           "    let stub = Stub(); let p = Process(); let pipe = Pipe()\n"
           "    p.executableURL = URL(fileURLWithPath: args[2]); p.arguments = [\"-c\", args[3]]; p.standardInput = pipe\n"
           "    try! p.run(); stub.backend = p; stub.driver.engine = p; stub.toChild = pipe.fileHandleForWriting\n"
           "    let t0 = Date(); stub.applicationWillTerminate(Notification(name: Notification.Name(\"x\")))\n"
           "    print(String(format: \"%.1f %@ %@\", Date().timeIntervalSince(t0), p.isRunning ? \"running\" : \"ended\", stub.driver.ends == [false] ? \"tidied\" : \"left\"))\n"
           "    exit(0)\n}\n"
           "class Terminate: NSObject, NSApplicationDelegate {\n"
           "    func applicationWillTerminate(_ n: Notification) { print(\"terminate path ran\"); fflush(stdout) }\n}\n"
           "let app = NSApplication.shared\nlet delegate = Terminate()\napp.delegate = delegate\n"
           "var signalSources" + signals +
           "app.setActivationPolicy(.prohibited)\n"
           "let sig = Int32(args[2])!\n"
           "DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { kill(getpid(), sig) }\n"
           "DispatchQueue.main.asyncAfter(deadline: .now() + 8) { print(\"not ended\"); exit(3) }\n"
           "app.run()\n")
    work, binary = build_swift("hostsig", src)  # one program, two modes: "quit" runs applicationWillTerminate on a child, "signal" the block
    for name, sig in (("SIGTERM", signal.SIGTERM), ("SIGINT", signal.SIGINT), ("SIGHUP", signal.SIGHUP)):
        ran = subprocess.run([str(binary), "signal", str(int(sig))], capture_output=True, text=True, timeout=30)
        assert "terminate path ran" in ran.stdout and ran.returncode == 0, (name, ran.stdout, ran.stderr, ran.returncode)
    marker = work / "eof"
    reads = f"import sys; sys.stdin.read(); open({str(marker)!r}, 'w').write('eof')"
    ran = subprocess.run([str(binary), "quit", sys.executable, reads], capture_output=True, text=True, timeout=30)
    took, state, eyes = ran.stdout.split()
    assert eyes == "tidied" and state == "ended" and float(took) < 3.5 and marker.read_text() == "eof", (ran.stdout, ran.stderr)  # EOF was enough: no 4 s wait
    marker.unlink()
    stubborn = reads + "; import time; time.sleep(60)"  # ignores the EOF: SIGTERM after 4 s
    ran = subprocess.run([str(binary), "quit", sys.executable, stubborn], capture_output=True, text=True, timeout=30)
    took, state, eyes = ran.stdout.split()
    assert eyes == "tidied" and state == "ended" and 3.5 < float(took) < 8 and marker.read_text() == "eof", (ran.stdout, ran.stderr)


def an_engine_whose_stdin_closes_runs_its_quit_and_ends():
    """A real child (the engine's _read_host over a real pipe), its stdin closed from here: its quit ran, it ended."""
    marker = Path(tempfile.mkdtemp()) / "quit"
    code = ("import sys, time; sys.path.insert(0, %r)\n"
            "from waudio.platforms import macos as mac\n"
            "mac.HOST_COMMANDS['host_gone'] = lambda: open(%r, 'w').write('quit')\n"
            "mac._read_host()\ntime.sleep(0.2)\n" % (str(ROOT / "backend"), str(marker)))
    child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(0.5)
        assert child.poll() is None and not marker.exists(), "an open stdin quits nothing"
        child.stdin.close()  # what the host's quit does first
        assert child.wait(timeout=20) == 0, child.stderr.read()[-1000:]
        assert marker.read_text() == "quit"
    finally:
        if child.poll() is None:
            child.kill()


timed(a_settings_token_never_reaches_the_log)
timed(every_line_it_logs_goes_through_the_rule)
timed(the_log_is_the_owners_only)
timed(a_closed_stdin_runs_the_engines_quit)
timed(a_pipe_closed_by_the_other_end_is_the_same)
timed(with_nothing_registered_it_exits_at_once)
timed(a_quit_that_does_not_end_the_process_is_followed_by_an_exit)
timed(a_quit_that_fails_is_followed_by_an_exit_too)
timed(an_open_stdin_quits_nothing)
timed(the_app_registers_the_command_and_the_host_ends_on_signals)
timed(the_host_ends_the_app_on_each_signal_and_quits_the_engine_in_order)
timed(an_engine_whose_stdin_closes_runs_its_quit_and_ends)
print("host log checks: ok")
