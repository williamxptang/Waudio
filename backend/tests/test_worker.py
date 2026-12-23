#!/usr/bin/env python3
"""Model workers (backend/waudio/worker): real worker processes speaking the real protocol, with a
stand-in model (Fake below, run by this file as the worker). Calls carry their arguments and audio
both ways, raw on a pipe and packed (16-bit sound, PNG pictures) for a far link; events run in the
engine without the worker waiting, and a cancel stops the call with nothing after it handled; an error
in the model or in an event's handler comes back without ending the worker; a crash, a hang (its
heartbeats don't hide it), a failed load and an engine that goes away (even mid-call) each end the
process; close ends it and leaves nothing behind; what a model prints never gets into the messages.

  python3 backend/tests/test_worker.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import SLOW, wait_until
import numpy as np
import psutil
from waudio.worker import client, protocol
from waudio.worker.client import Worker, WorkerDied, WorkerError


class Fake:
    """A stand-in model: what each method does is in its name."""
    methods = ("echo", "count", "deaf", "hang", "crash", "fail", "netfail", "noisy")

    def __init__(self, start):
        if start.get("fail_load"):
            raise FileNotFoundError("no weights in that folder")
        self.info = {"pid": os.getpid()}

    def echo(self, args, arrays, call):
        if args.get("back") == "numpy":
            return {"n": np.int64(1)}, []  # a model's result with a numpy number in it
        return args, [a * 2 for a in arrays]

    def count(self, args, arrays, call):  # like a model making speech: a chunk at a time until stopped
        n = 0
        for n in range(1, args["upto"] + 1):
            if call.stopped():
                break
            time.sleep(0.01)
            call.emit("chunk", {"n": n}, [np.full(3, n, np.float32)])
        return n, []

    def deaf(self, args, arrays, call):  # never looks whether it should stop
        n = 0
        while True:
            time.sleep(0.01)
            n += 1
            call.emit("chunk", {"n": n})

    def hang(self, args, arrays, call):
        time.sleep(3600)

    def crash(self, args, arrays, call):
        os._exit(3)

    def fail(self, args, arrays, call):
        raise ValueError("bad input")

    def netfail(self, args, arrays, call):  # a model's own download dropping: its error, not a gone engine
        raise ConnectionResetError("the weights' download was cut off")

    def noisy(self, args, arrays, call):
        print("a model library talking")
        os.write(1, b"\x00\x00\x00\x05junk!")  # C code writing straight to fd 1
        return "still fine", []


CMD = ([sys.executable, str(Path(__file__).resolve()), "--worker"], {})


def start(over_network=False, **extra):
    return Worker({"kind": "fake", **extra}, cmd=CMD, timeout=30, over_network=over_network)


def children():
    return [p for p in psutil.Process().children() if p.status() != psutil.STATUS_ZOMBIE]


def a_call_carries_its_arguments_and_audio_both_ways():
    w = start()
    try:
        audio = np.random.default_rng(0).normal(size=16000).astype(np.float32)
        stereo = np.arange(12, dtype=np.int16).reshape(2, 6)
        value, (a, s) = w.call("echo", {"language": "English", "prefix": "你好"}, [audio, stereo])
        assert value == {"language": "English", "prefix": "你好"}, value
        assert a.dtype == np.float32 and np.array_equal(a, audio * 2)
        assert s.dtype == np.int16 and s.shape == (2, 6) and np.array_equal(s, stereo * 2)
        assert w.info["pid"] == w.pid != os.getpid()  # the model runs in its own process
    finally:
        w.close()


def a_far_worker_gets_sound_as_16_bit_and_pictures_as_png():
    from waudio.worker import protocol as p
    w = start(over_network=True)
    try:
        audio = np.random.default_rng(0).uniform(-0.4, 0.4, 16000).astype(np.float32)
        audio[5] = np.nan  # a model's bad sample: silence on the way, not noise
        page = np.random.default_rng(1).integers(0, 256, (40, 30, 3), dtype=np.uint8)
        ints = np.arange(6, dtype=np.int16)
        value, (a, img, i, one) = w.call("echo", {"x": 1}, [p.audio(audio), p.image(page), ints, np.float32(0.25)])
        assert one.shape == () and one == 0.5  # a single number keeps its shape
        assert a[5] == 0 and not np.isnan(a).any()
        a[5] = audio[5] = 0
        assert a.dtype == np.float32 and np.abs(a - audio * 2).max() <= 2 / 32767  # 16-bit on the way there
        assert img.dtype == np.uint8 and img.shape == page.shape and np.array_equal(img, page * 2)  # PNG: exact
        assert np.array_equal(i, ints * 2)  # what isn't marked goes raw
        tall = np.arange(2 ** 20, dtype=np.uint8).reshape(-1, 1, 1)  # a picture PNG won't take: it goes raw
        _, (t,) = w.call("echo", {}, [p.image(tall)])
        assert np.array_equal(t, tall * 2)
        assert w.peer["protocol"] == p.PROTOCOL and w.peer["kinds"] == ["fake"]
    finally:
        w.close()
    near = start()  # on a pipe nothing is packed: the very same floats
    try:
        _, (a,) = near.call("echo", {}, [p.audio(audio)])
        assert np.array_equal(a, audio * 2)
    finally:
        near.close()


class Boom(BaseException):
    """Not an Exception: what a KeyboardInterrupt in the middle of a call looks like."""


def a_bad_sample_is_packed_as_silence_without_a_warning():
    """NaN in sound for a far link: silence, and no "invalid value" from the cast (what a NaN gives as an
    integer depends on the processor)."""
    import io, warnings
    from waudio.worker import protocol as p
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        p.send(buf, {"op": "x"}, [p.audio(np.array([0.5, np.nan, -0.5], np.float32))], pack=True)
    buf.seek(0)
    _, (a,) = p.recv(buf)
    assert a[1] == 0 and abs(a[0] - 0.5) < 1e-4 and abs(a[2] + 0.5) < 1e-4, a


def a_call_given_up_midway_leaves_nothing_for_the_next_one():
    w = start()
    try:
        def on_chunk(args, arrays):
            if args["n"] == 1:
                raise Boom()
        try:
            w.call("count", {"upto": 500}, events={"chunk": on_chunk})  # 5 s if nobody stops it
            raise AssertionError("no error")
        except Boom:
            pass
        t = time.monotonic()
        value, _ = w.call("echo", {"mine": True})  # count's chunks and answer still come: none is taken for this
        assert value == {"mine": True}, value
        assert time.monotonic() - t < 1.5, time.monotonic() - t  # the given-up call was told to stop, not waited out
    finally:
        w.close()


def a_model_that_ignores_a_stop_is_ended():
    real = client.CANCEL_WAIT_S
    client.CANCEL_WAIT_S = 1.0
    w = start()
    try:
        t = time.monotonic()
        try:
            w.call("deaf", events={"chunk": lambda a, b: None}, should_cancel=lambda: True)
            raise AssertionError("no error")
        except WorkerDied as e:
            assert "didn't stop within" in str(e), e
        assert time.monotonic() - t < 1.0 + 1.0 and not w.alive, time.monotonic() - t  # its chunks don't keep it going
    finally:
        client.CANCEL_WAIT_S = real
        w.close()
    assert not children()


def a_message_cut_off_midway_ends_the_worker():
    """Ctrl-C in the middle of writing a message: half of it is on the stream, and anything sent after it
    would land inside it. The worker is ended instead; nothing is misread and nothing hangs."""
    w = start()
    stream = w.writer.stream
    class CutOff:  # writes the first piece, then the interrupt comes
        def __init__(self): self.n = 0
        def write(self, b):
            self.n += 1
            if self.n == 2:
                raise Boom()
            return stream.write(b)
        def flush(self): stream.flush()
    w.writer.stream = CutOff()
    try:
        w.call("echo", {}, [np.zeros(100_000, np.float32)])
        raise AssertionError("no error")
    except Boom:
        pass
    assert not w.alive  # ended at once: whoever looks next sees it gone, not a worker that seems loaded
    t = time.monotonic()
    try:
        w.call("echo", {"after": True}, timeout=30)
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert time.monotonic() - t < 2, time.monotonic() - t
    w.close()
    assert not children()


def a_picture_unpacked_to_another_size_is_not_a_message():
    import io
    from waudio.worker import protocol as p
    import json, struct
    buf = io.BytesIO()
    p.send(buf, {"op": "x"}, [p.image(np.zeros((40, 30, 3), np.uint8))], pack=True)
    raw = buf.getvalue()
    n = struct.unpack(">I", raw[:4])[0]
    head = json.loads(raw[4:4 + n])
    head["arrays"][0]["shape"] = [4, 30, 3]  # says it is smaller than it decodes to
    new = json.dumps(head).encode()
    try:
        p.recv(io.BytesIO(struct.pack(">I", len(new)) + new + raw[4 + n:]))
        raise AssertionError("no error")
    except ValueError as e:
        assert "said to be" in str(e), e


def a_models_own_connection_error_comes_back_named():
    w = start()
    try:
        try:
            w.call("netfail")
            raise AssertionError("no error")
        except WorkerError as e:
            assert type(e).__name__ == "ConnectionResetError" and "download" in str(e), repr(e)
        assert w.alive and w.call("echo", {"x": 3})[0] == {"x": 3}
    finally:
        w.close()


def a_value_json_cant_carry_is_an_error_and_both_sides_carry_on():
    """A numpy number in a call's args, or in what the model returns: refused before a byte is written, so
    the stream is whole and the worker goes on."""
    w = start()
    try:
        try:
            w.call("echo", {"x": np.int64(1)})
            raise AssertionError("no error")
        except TypeError:
            pass
        looped = {}
        looped["self"] = looped
        try:
            w.call("echo", looped)  # JSON refuses it with a ValueError: the caller's error too, not a dead worker
            raise AssertionError("no error")
        except ValueError:
            pass
        assert w.alive
        value, _ = w.call("echo", {"x": 1, "back": "numpy"})  # the worker's answer can't go: its error comes instead
        raise AssertionError(f"no error: {value}")
    except WorkerError as e:
        assert type(e).__name__ == "TypeError", repr(e)
        assert w.alive and w.call("echo", {"x": 2})[0] == {"x": 2}
    finally:
        w.close()


def a_chatty_old_call_does_not_keep_the_next_one_waiting():
    """An old call given up midway that ignores its stop and goes on talking: the next call's own answer is
    due within its timeout all the same (the old call's events don't count as its word)."""
    w = start()
    try:
        def on_chunk(args, arrays):
            raise Boom()
        try:
            w.call("deaf", events={"chunk": on_chunk})
            raise AssertionError("no error")
        except Boom:
            pass
        t = time.monotonic()
        try:
            w.call("echo", {"x": 1}, timeout=1)  # the worker is still busy with the deaf call: no answer comes
            raise AssertionError("no error")
        except WorkerDied:
            pass
        assert time.monotonic() - t < 1 + 1, time.monotonic() - t
    finally:
        w.close()
    assert not children()


SERVES_HERE = """
import io, sys, time
sys.path.insert(0, ".")
from waudio.worker import __main__ as worker, protocol
inp = io.BytesIO()
protocol.send(inp, {"op": "start", "kind": "x", "protocol": protocol.PROTOCOL})
inp.seek(0)
class X:
    methods = ()
    def __init__(self, start): self.info = {}
worker.serve({"x": X}, inp, io.BytesIO())  # its input ends at once: as an engine gone
time.sleep(worker.ENGINE_GONE_GRACE_S + 1)
print("still here")
"""


def serve_run_in_a_process_of_its_own_never_ends_that_process():
    """Only the worker process itself ends after its engine goes: a test (or tool) running serve() goes on."""
    out = subprocess.run([sys.executable, "-c", SERVES_HERE], cwd=client.BACKEND, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and "still here" in out.stdout, (out.returncode, out.stdout, out.stderr[-500:])


def a_kind_the_worker_has_not_is_refused_by_name():
    try:
        Worker({"kind": "nope"}, cmd=CMD, timeout=30)
        raise AssertionError("no error")
    except WorkerError as e:
        assert "'nope'" in str(e) and "fake" in str(e), e
    assert not children()


def events_run_here_without_the_worker_waiting_and_a_cancel_stops_it():
    w = start()
    try:
        chunks = []
        on_chunk = lambda args, arrays: chunks.append((args["n"], arrays[0].tolist()))
        value, _ = w.call("count", {"upto": 10_000}, events={"chunk": on_chunk}, should_cancel=lambda: len(chunks) >= 4)
        assert [n for n, _ in chunks] == [1, 2, 3, 4], chunks  # nothing handled after the stop
        assert 4 <= value < 10_000, value  # it stopped soon after (chunks on their way are dropped)
        assert chunks[2][1] == [3.0, 3.0, 3.0]
        value, _ = w.call("count", {"upto": 5}, events={"chunk": lambda a, b: None})
        assert value == 5  # a stop is for its own call only
    finally:
        w.close()


def an_error_in_the_model_comes_back_named_and_the_worker_carries_on():
    w = start()
    try:
        try:
            w.call("fail")
            raise AssertionError("no error")
        except WorkerError as e:
            assert type(e).__name__ == "ValueError" and str(e) == "bad input", repr(e)
        assert w.alive and w.call("echo", {"x": 1})[0] == {"x": 1}
    finally:
        w.close()


def an_error_in_an_event_handler_stops_the_call_and_is_raised_here():
    w = start()
    try:
        def on_chunk(args, arrays):
            if args["n"] == 2:
                raise KeyError("the player is gone")
        try:
            w.call("count", {"upto": 10_000}, events={"chunk": on_chunk})
            raise AssertionError("no error")
        except KeyError:
            pass
        assert w.alive and w.call("echo", {"x": 2})[0] == {"x": 2}  # the next call is answered as usual
    finally:
        w.close()


def a_crash_raises_worker_died_and_leaves_no_process():
    w = start()
    try:
        w.call("crash")
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert not w.alive and w.proc.returncode == 3
    try:
        w.call("echo")
        raise AssertionError("a dead worker answered")
    except WorkerDied:
        pass
    w.close()
    assert not children()


def a_hung_worker_is_stopped_after_the_quiet_timeout():
    """Its heartbeats go on (the process is there): they don't hide that the model never answers."""
    w = start()
    t = time.monotonic()
    try:
        w.call("hang", timeout=1)
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert time.monotonic() - t < 5 and not w.alive
    w.close()
    assert not children()


def a_failed_load_raises_and_leaves_no_process():
    try:
        start(fail_load=True)
        raise AssertionError("no error")
    except WorkerError as e:
        assert type(e).__name__ == "FileNotFoundError" and "no weights" in str(e)
    assert not children()


def close_ends_the_process_even_mid_call():
    w = start()
    w.close()
    assert not w.alive and w.proc.returncode == 0 and not children()  # it quit when asked, and was reaped
    w.close()  # twice is fine
    busy, got = start(), []
    threading.Thread(target=lambda: got.append(_raises(lambda: busy.call("hang")))).start()
    wait_until(busy.lock.locked, what="the call in progress")
    t = time.monotonic()
    busy.close()  # a call in progress on another thread: killed, not waited on
    wait_until(lambda: got, what="the call to end")
    assert time.monotonic() - t < 3 and not busy.alive and got == [WorkerDied], got
    assert not children()


def a_worker_whose_engine_is_gone_exits():
    w = start()
    w.proc.stdin.close()  # what the engine dying looks like from the worker
    w.proc.wait(5)
    assert w.proc.returncode == 0
    w.close()
    # gone in the middle of a call (its model never looks up: "hang"): it ends anyway
    p = subprocess.Popen(CMD[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=client.BACKEND)
    protocol.send(p.stdin, {"op": "start", "kind": "fake", "protocol": protocol.PROTOCOL})
    while (msg := protocol.recv(p.stdout))[0]["op"] == "alive":
        pass
    assert msg[0]["op"] == "ready"
    protocol.send(p.stdin, {"op": "call", "id": 1, "method": "hang", "args": {}})
    p.stdin.close()
    try:
        p.wait(5)
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    assert p.returncode == 0, p.returncode


GARBLED = """
import sys, time
sys.path.insert(0, ".")
from waudio.worker import protocol
inp, out = sys.stdin.buffer, sys.stdout.buffer
protocol.recv(inp)
protocol.send(out, {"op": "ready", "info": {}, "protocol": protocol.PROTOCOL})
protocol.recv(inp)
out.write(b"\\x00\\x00\\x00\\x03{{{")  # a header that isn't JSON, then it lives on
out.flush()
time.sleep(3600)
"""


def a_garbled_message_ends_the_worker_instead_of_waiting_on_it():
    w = Worker({"kind": "fake"}, cmd=([sys.executable, "-c", GARBLED], {}), timeout=30)
    t = time.monotonic()
    try:
        w.call("echo", timeout=30)
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert time.monotonic() - t < 5 and not w.alive, time.monotonic() - t
    w.close()
    assert not children()


BANNER = """
import sys, time
sys.stdout.write("SSH-2.0-OpenSSH_9.6\\r\\n")  # stray text where messages should be (a login banner on a link)
sys.stdout.flush()
time.sleep(3600)
"""


def stray_text_on_the_link_ends_the_worker_at_once():
    t = time.monotonic()
    try:
        Worker({"kind": "fake"}, cmd=([sys.executable, "-c", BANNER], {}), timeout=30)
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert time.monotonic() - t < 5, time.monotonic() - t  # not read as a 1.4 GB message, waited for until the deadline
    assert not children()


NOT_A_MESSAGE = """
import sys, time
sys.path.insert(0, ".")
from waudio.worker import protocol
inp, out = sys.stdin.buffer, sys.stdout.buffer
protocol.recv(inp)
protocol.send(out, {"op": "ready", "info": {}, "protocol": protocol.PROTOCOL})
protocol.recv(inp)
import json, struct
head = json.dumps({"op": "result", "id": 1, "value": None, "arrays": [{"shape": [1]}]}).encode()  # an array without its type
out.write(struct.pack(">I", len(head)) + head)
out.flush()
time.sleep(3600)
"""


def what_isnt_a_message_ends_the_worker_either_way():
    """A header that reads as JSON but not as a message (a field missing): from the worker, the engine ends
    it at once; from the engine, the worker ends itself."""
    w = Worker({"kind": "fake"}, cmd=([sys.executable, "-c", NOT_A_MESSAGE], {}), timeout=30)
    t = time.monotonic()
    try:
        w.call("echo", timeout=30)
        raise AssertionError("no error")
    except WorkerDied:
        pass
    assert time.monotonic() - t < 5, time.monotonic() - t
    w.close()
    p = subprocess.Popen(CMD[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=client.BACKEND)
    try:
        protocol.send(p.stdin, {"op": "start", "kind": "fake", "protocol": protocol.PROTOCOL})
        while protocol.recv(p.stdout)[0]["op"] != "ready":
            pass
        import json, struct
        head = json.dumps({"op": "call", "id": 1, "method": "echo", "args": {}, "arrays": [{"dtype": "<f4"}]}).encode()
        p.stdin.write(struct.pack(">I", len(head)) + head)
        p.stdin.flush()
        assert p.wait(5 * SLOW) == 0
    finally:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()
    assert not children()


STRAY = """
import sys, time
sys.path.insert(0, ".")
from waudio.worker import protocol
inp, out = sys.stdin.buffer, sys.stdout.buffer
protocol.recv(inp)
protocol.send(out, {"op": "ready", "info": {}, "protocol": protocol.PROTOCOL})
call = protocol.recv(inp)[0]
protocol.send(out, {"op": "error", "type": "Stray", "message": "not this call's"})  # no id: nobody's answer
protocol.send(out, {"op": "result", "id": call["id"], "value": "mine"})
time.sleep(3600)
"""


def a_message_without_the_calls_id_is_not_its_answer():
    w = Worker({"kind": "fake"}, cmd=([sys.executable, "-c", STRAY], {}), timeout=30)
    try:
        assert w.call("echo", timeout=30)[0] == "mine"
    finally:
        w.close()


def what_a_model_prints_never_gets_into_the_messages():
    w = start()
    try:
        assert w.call("noisy")[0] == "still fine"
        assert w.call("echo", {"after": True})[0] == {"after": True}
    finally:
        w.close()


def the_app_starts_workers_as_waudio_models():
    """Inside the app (launched as "<NAME> Engine"), the worker is "<NAME> Models" beside it."""
    helpers = Path(tempfile.mkdtemp()) / "Helpers"
    engine = helpers / f"{client.NAME} Engine.app/Contents/MacOS/{client.NAME} Engine"
    models = helpers / f"{client.NAME} Models.app/Contents/MacOS/{client.NAME} Models"
    for exe in (engine, models):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("")
        exe.chmod(0o755)
    real = sys.orig_argv
    try:
        sys.orig_argv = [str(engine), "-m", "waudio"]
        argv, env = client.command()
        assert argv == [str(models), "-m", "waudio.worker"] and env == {"__PYVENV_LAUNCHER__": sys.executable}
        models.chmod(0o644)  # no Models helper to run: this Python
        assert client.command() == ([sys.executable, "-m", "waudio.worker"], {})
    finally:
        sys.orig_argv = real
    assert client.command() == ([sys.executable, "-m", "waudio.worker"], {})  # not in the app


def _raises(fn):
    try:
        fn()
    except Exception as e:
        return type(e)


if sys.argv[1:] == ["--worker"]:
    from waudio.worker.__main__ import main
    main({"fake": Fake})
    sys.exit(0)

a_call_carries_its_arguments_and_audio_both_ways()
a_far_worker_gets_sound_as_16_bit_and_pictures_as_png()
a_bad_sample_is_packed_as_silence_without_a_warning()
a_call_given_up_midway_leaves_nothing_for_the_next_one()
a_kind_the_worker_has_not_is_refused_by_name()
a_chatty_old_call_does_not_keep_the_next_one_waiting()
serve_run_in_a_process_of_its_own_never_ends_that_process()
a_value_json_cant_carry_is_an_error_and_both_sides_carry_on()
a_models_own_connection_error_comes_back_named()
a_model_that_ignores_a_stop_is_ended()
a_message_cut_off_midway_ends_the_worker()
a_picture_unpacked_to_another_size_is_not_a_message()
events_run_here_without_the_worker_waiting_and_a_cancel_stops_it()
an_error_in_the_model_comes_back_named_and_the_worker_carries_on()
an_error_in_an_event_handler_stops_the_call_and_is_raised_here()
a_crash_raises_worker_died_and_leaves_no_process()
a_hung_worker_is_stopped_after_the_quiet_timeout()
a_failed_load_raises_and_leaves_no_process()
close_ends_the_process_even_mid_call()
a_worker_whose_engine_is_gone_exits()
what_a_model_prints_never_gets_into_the_messages()
a_garbled_message_ends_the_worker_instead_of_waiting_on_it()
stray_text_on_the_link_ends_the_worker_at_once()
what_isnt_a_message_ends_the_worker_either_way()
a_message_without_the_calls_id_is_not_its_answer()
the_app_starts_workers_as_waudio_models()
print("worker checks: ok")
