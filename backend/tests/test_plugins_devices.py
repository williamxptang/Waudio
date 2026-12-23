#!/usr/bin/env python3
"""Devices and the plugins that ask for them (backend/waudio/plugins/devices.py, host.py; docs/plugins.md): a plugin
gets a lease only on a device its manifest declared; the mic alone (the measurement lease) needs the owner's yes,
asked late (always, this time only, or no: then not asked again), and is never granted while the app records; an exclusive lease keeps others off (the app's own dictation
asks before it records) and a higher priority asks the holder to let go; a lease ends with its holder or its time;
no sound device is leased in quiet hours; a mic that failed to start starts for the next reader; every mic reader
gets the guideline's frames (a header whose clock pair is the stream's own, then chunks with their
sequence, sample index, host time and flags), a new header after a wake, and a reader that falls behind is dropped
from, flagged, and never slows the capture; the mic stream ends with its lease (released, run out, the device gone), and only the plugin itself reads it.

  python3 backend/tests/test_plugins_devices.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, socket, tempfile, threading, time
from pathlib import Path
from modelserver_kit import timed, wait_for
from plugin_kit import SCRATCH, host, plugin, root, small_hub, stop_all
from waudio.plugins import devices as dev
from waudio.plugins import host as host_module


def a_plugin_gets_only_the_devices_it_declared():
    cases = [  # (devices declared, the one asked for, granted?)
        (["speaker"], "speaker", True),
        ([], "speaker", False),
        (["mic"], "speaker", False),
    ]
    assert cases
    for declared, asked, granted in cases:
        r = root()
        plugin(r, flags=("--lease", asked), devices=declared)
        h = host(r)
        h.approve("tests.standin")
        out = h.run("tests.standin", "lease")
        assert out["ok"] == granted, (declared, asked, out)
        assert (h.devices.holder_of(asked) == "plugin.tests.standin") == granted


def an_exclusive_lease_keeps_others_off_until_its_holder_ends():
    d = dev.Devices()
    d.add("mic", "mic", "the Mac's mic")
    asked = []
    d.on_release_request = lambda holder, device, by: asked.append((holder, device, by))
    d.lease("mic", "plugin.a", exclusive=True, priority=1)
    assert not d.may_use("mic", "waudio") and d.may_use("mic", "plugin.a"), "the app's dictation waits"
    try:
        d.lease("mic", "plugin.b")
        raise AssertionError("shared a mic held exclusively")
    except dev.Busy as e:
        assert e.holder == "plugin.a"
    try:
        d.lease("mic", "plugin.c", exclusive=True, priority=5)
        raise AssertionError("took the mic from its holder")
    except dev.Busy:
        pass
    assert wait_for(lambda: asked == [("plugin.a", "mic", "plugin.c")], within=2), asked  # asked to let go, not taken
    d.release_all("plugin.a")
    assert d.may_use("mic", "waudio") and d.lease("mic", "plugin.b")


def the_mic_alone_needs_the_owners_yes_asked_late():
    r = root()
    plugin(r, flags=("--lease", "mic"), devices=["mic"])
    hub = small_hub()
    h = host(r, hub=hub)
    pid = "tests.standin"
    h.approve(pid)
    out = h.run(pid, "lease")
    assert not out["ok"] and "yes" in out["message"], out
    assert f"plugin-{pid}-mic-exclusive" in {i["key"] for i in hub.attention.list()}, "asked late, on the owner's list"


def the_owners_answer_to_the_mic_alone_holds():
    cases = [  # (the owner's answer, the next two asks granted?, on the owner's list after them?)
        ("always", [True, True], False),
        ("once", [True, False], True),  # this time only: the next ask is put to the owner again
        ("no", [False, False], False),  # no: refused, and never asked again
    ]
    assert cases
    for answer, granted, listed in cases:
        r = root()
        plugin(r, flags=("--lease", "mic"), devices=["mic"])
        hub = small_hub()
        h = host(r, hub=hub)
        pid = "tests.standin"
        h.approve(pid)
        h.grant(pid, "mic-exclusive", answer)
        got = []
        for _ in granted:
            got.append(h.run(pid, "lease")["ok"])
            h._request(pid, {"request": "release", "device": "mic"})
        assert got == granted, (answer, got)
        assert (f"plugin-{pid}-mic-exclusive" in {i["key"] for i in hub.attention.list()}) == listed, answer


def no_sound_device_in_quiet_hours():
    cases = [  # (the device, quiet hours now?, granted?)
        ("speaker", True, False),
        ("speaker", False, True),
        ("mic", True, True),  # listening makes no sound
    ]
    assert cases
    for device, quiet, granted in cases:
        r = root()
        plugin(r, flags=("--lease", device), devices=[device])
        h = host(r, quiet="00:00-23:59" if quiet else "00:00-00:00")
        pid = "tests.standin"
        h.approve(pid)
        h.grant(pid, "mic-exclusive", "always") if device == "mic" else None
        assert h.run(pid, "lease")["ok"] == granted, (device, quiet)


def a_mic_that_failed_to_start_starts_for_the_next_reader():
    class Flaky(dev.FakeMic):
        fails = 1

        def start(self, on_block):
            if Flaky.fails:
                Flaky.fails -= 1
                raise OSError("the input device went away")
            super().start(on_block)

    stream = dev.MicStream(Flaky(gap=0.02))
    a, a_far = socket.socketpair()
    try:
        stream.add(a)
        raise AssertionError("started on a failing device")
    except OSError:
        pass
    b, b_far = socket.socketpair()
    stream.add(b)
    frames = dev.read_frames(b_far)
    assert next(frames)[0] == "header" and next(frames)[0] == "chunk", "the capture runs for the next reader"
    stream.remove(b)
    for s in (a, a_far, b_far):
        s.close()


def a_timed_lease_ends_on_time():
    d = dev.Devices()
    d.add("speaker", "speaker", "the Mac's speakers")
    ended = []
    d.on_end = lambda holder, device: ended.append((holder, device))
    d.lease("speaker", "plugin.a", seconds=0.3)
    assert wait_for(lambda: ended == [("plugin.a", "speaker")], within=1.5), "ended only at the next housekeeping"


def the_owners_cancel_of_a_job_ends_the_plugins_leases():
    r = root()
    plugin(r, flags=("--lease", "speaker", "--slow-job"), devices=["speaker"])
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    assert h.run(pid, "lease")["ok"]
    jid = h.run(pid, "quiet")["job"]
    h.cancel(jid)
    assert h.devices.holder_of("speaker") is None, "a lease ends on cancel"


def a_plugin_not_ready_gets_no_lease():
    r = root()
    plugin(r, devices=["speaker"])
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    h.turn_off(pid)
    got = h._request(pid, {"request": "lease", "device": "speaker"})
    assert got["error"]["kind"] == "denied" and h.devices.holder_of("speaker") is None, got


def a_plugins_priority_stays_in_the_hosts_range():
    r = root()
    plugin(r, devices=["speaker"])
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    h._process(pid)
    got = h._request(pid, {"request": "lease", "device": "speaker", "priority": 10 ** 6})
    assert got["result"]["priority"] == host_module.PRIORITY_MOST, got


def a_release_request_reaches_the_holder_once_in_a_while():
    r = root()
    seen = SCRATCH / f"seen-{time.time_ns()}"
    plugin(r, flags=("--lease", "speaker", "--seen", str(seen)), devices=["speaker"])
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    assert h.run(pid, "lease")["ok"]
    for _ in range(3):  # asked three times in a row by someone with a higher priority
        try:
            h.devices.lease("speaker", "plugin.other", exclusive=True, priority=11)
        except dev.Busy:
            pass
    asked = lambda: [l for l in seen.read_text().splitlines() if "release_request" in l]
    assert wait_for(lambda: len(asked()) == 1, within=3), seen.read_text()
    time.sleep(0.3)
    assert len(asked()) == 1, "asked once, not three times"


def a_no_to_the_mic_alone_leaves_a_shared_listen():
    d = dev.Devices()
    d.add("mic", "mic", "the Mac's mic")
    d.lease("mic", "plugin.a")  # shared
    d.release("mic", "plugin.a", exclusive_only=True)
    assert d.holds("mic", "plugin.a")


def no_mic_alone_while_the_app_records():
    d = dev.Devices()
    d.add("mic", "mic", "the Mac's mic")
    d.app_busy = lambda device: "the app's own recording" if device == "mic" else None
    try:
        d.lease("mic", "plugin.a", exclusive=True)
        raise AssertionError("took the mic from the app's own recording")
    except dev.Busy as e:
        assert "recording" in str(e)
    assert d.lease("mic", "plugin.a"), "a shared reader may still listen"


def a_lease_runs_out_at_its_time():
    now = [100.0]
    d = dev.Devices(clock=lambda: now[0])
    d.add("speaker", "speaker", "the Mac's speakers")
    d.lease("speaker", "plugin.a", exclusive=True, seconds=10)
    now[0] += 9
    assert d.holder_of("speaker") == "plugin.a"
    now[0] += 2
    assert d.holder_of("speaker") is None and d.lease("speaker", "plugin.b", exclusive=True)


def every_mic_reader_gets_the_guidelines_frames():
    stream = dev.MicStream(dev.FakeMic(gap=0.02))
    a, a_far = socket.socketpair()
    stream.add(a)
    frames = dev.read_frames(a_far)
    kind, head = next(frames)
    assert kind == "header" and {"sample_rate", "channels", "format", "timebase", "latency_frames",
                                 "safety_offset_frames", "buffer_frames", "host_time", "wall_time"} <= set(head), head
    chunks = [next(frames)[1] for _ in range(5)]
    assert [c["seq"] for c in chunks] == list(range(chunks[0]["seq"], chunks[0]["seq"] + 5))
    assert all(c["frames"] == 1600 and len(c["pcm"]) == 3200 and c["flags"] == 0 for c in chunks)
    assert all(b["sample_index"] - a["sample_index"] == 1600 for a, b in zip(chunks, chunks[1:]))
    assert all(b["host_time"] > a["host_time"] for a, b in zip(chunks, chunks[1:]))
    stream.remove(a)
    a_far.close()


def the_headers_clock_pair_is_the_streams_own():
    stream = dev.MicStream(dev.FakeMic(gap=0.02))
    a, a_far = socket.socketpair()
    stream.add(a)
    frames = dev.read_frames(a_far)
    _, head = next(frames)
    _, first = next(frames)
    seen_at = time.time()
    offset = head["wall_time"] - head["host_time"]  # wall clock minus the stream's, as the header says
    assert abs((seen_at - first["host_time"]) - offset) < 0.5, (offset, seen_at - first["host_time"])
    stream.remove(a)
    a_far.close()


def after_a_wake_every_reader_gets_a_new_header():
    mic = dev.FakeMic(gap=0.02)
    stream = dev.MicStream(mic)
    a, a_far = socket.socketpair()
    stream.add(a)
    frames = dev.read_frames(a_far)
    next(frames), next(frames)
    mic.slept = 5.0  # the computer slept 5 s: the stream's clock stood still
    got = [next(frames) for _ in range(5)]
    kinds = [k for k, _ in got]
    assert "header" in kinds, kinds
    after = got[kinds.index("header") + 1][1]
    assert after["flags"] & dev.FLAG_DISCONTINUITY, after["flags"]
    stream.remove(a)
    a_far.close()


def the_hosts_mic_sockets_leave_no_folder_behind():
    """The host's folder for its mic sockets is made when a plugin first reads the mic, and is gone once the host
    closes: an app that starts and stops leaves nothing in the temp folder, whether a plugin read the mic or not."""
    sockets = lambda: set(Path(tempfile.gettempdir()).glob("wp-*"))
    cases = [False, True]  # a plugin read the mic?
    assert cases
    for reads in cases:
        before = sockets()
        r = root()
        heard = SCRATCH / f"heard-{time.time_ns()}"
        plugin(r, devices=["mic"], flags=("--listen", str(heard)))
        h = host(r)
        pid = "tests.standin"
        h.approve(pid)
        if reads:
            h.grant(pid, "mic-exclusive", "always")
            assert h.run(pid, "lease")["ok"]
            assert wait_for(lambda: heard.exists() and "chunk" in heard.read_text(), within=5)
            assert len(sockets() - before) == 1, "made when the mic was first read"
        else:
            assert h.page(pid) and sockets() == before, "none made for a host whose plugins never read the mic"
        h.close()
        assert sockets() == before, (reads, sockets() - before)
        late = h._request(pid, {"request": "lease", "device": "mic", "stream": True})  # a stream asked for as it closes
        assert "error" in late and sockets() == before, (reads, late, sockets() - before)  # refused: nothing made again


def the_mic_stream_ends_with_its_lease():
    cases = ["released", "ran out", "the device went"]
    assert cases
    for how in cases:
        r = root()
        heard = SCRATCH / f"heard-{time.time_ns()}"
        plugin(r, devices=["mic"], flags=("--listen", str(heard), *(("--listen-for", "0.8") if how == "ran out" else ())))
        h = host(r)
        pid = "tests.standin"
        h.approve(pid)
        h.grant(pid, "mic-exclusive", "always")
        assert h.run(pid, "lease")["ok"]
        assert wait_for(lambda: heard.exists() and "chunk" in heard.read_text(), within=5), how
        if how == "released":
            h._request(pid, {"request": "release", "device": "mic"})
        elif how == "ran out":
            time.sleep(0.9)
            h.devices.expire()  # the host's housekeeping
        else:
            h.devices.remove("mic")
        assert wait_for(lambda: heard.read_text().endswith("end\n"), within=3), f"{how}: the stream went on"


def only_the_plugin_itself_reads_its_mic_stream():
    r = root()
    plugin(r, devices=["mic"])
    h = host(r)
    pid = "tests.standin"
    h.approve(pid)
    h.grant(pid, "mic-exclusive", "always")
    h._process(pid)
    got = h._request(pid, {"request": "lease", "device": "mic", "exclusive": True, "stream": True})
    other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # this check's own process: not the plugin's
    other.connect(got["result"]["stream"])
    other.settimeout(3)
    assert other.recv(1) == b"", "another process heard the plugin's mic"
    other.close()


def a_reader_that_falls_behind_is_flagged_and_never_slows_capture():
    mic = dev.FakeMic(gap=0.002)
    stream = dev.MicStream(mic)
    slow, slow_far = socket.socketpair()
    slow_far.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    slow.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    stream.add(slow)
    # the reader reads nothing, and the capture goes on: well past what the reader could hold (a capture it held up would
    # stop there for good, so waiting for the count misses nothing; how fast it counts is this machine's own)
    assert wait_for(lambda: mic.index >= 150 * 1600, within=5), mic.index
    frames = dev.read_frames(slow_far)
    next(frames)
    flagged = [c for _, c in (next(frames) for _ in range(200)) if c["flags"] & dev.FLAG_GAP]
    assert flagged, "the chunk after a drop says so"
    stream.remove(slow)
    slow_far.close()


try:
    timed(a_plugin_gets_only_the_devices_it_declared)
    timed(an_exclusive_lease_keeps_others_off_until_its_holder_ends)
    timed(the_mic_alone_needs_the_owners_yes_asked_late)
    timed(the_owners_answer_to_the_mic_alone_holds)
    timed(no_sound_device_in_quiet_hours)
    timed(a_mic_that_failed_to_start_starts_for_the_next_reader)
    timed(no_mic_alone_while_the_app_records)
    timed(a_timed_lease_ends_on_time)
    timed(the_owners_cancel_of_a_job_ends_the_plugins_leases)
    timed(a_plugin_not_ready_gets_no_lease)
    timed(a_plugins_priority_stays_in_the_hosts_range)
    timed(a_release_request_reaches_the_holder_once_in_a_while)
    timed(a_no_to_the_mic_alone_leaves_a_shared_listen)
    timed(a_lease_runs_out_at_its_time)
    timed(the_headers_clock_pair_is_the_streams_own)
    timed(after_a_wake_every_reader_gets_a_new_header)
    timed(the_hosts_mic_sockets_leave_no_folder_behind)
    timed(the_mic_stream_ends_with_its_lease)
    timed(only_the_plugin_itself_reads_its_mic_stream)
    timed(every_mic_reader_gets_the_guidelines_frames)
    timed(a_reader_that_falls_behind_is_flagged_and_never_slows_capture)
finally:
    stop_all()
print("plugin device checks: ok")
