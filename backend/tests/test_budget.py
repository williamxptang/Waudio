#!/usr/bin/env python3
"""The memory budget (budget.py): the limit and the really free memory both refuse, idle models make room (least
recently used first, never one in use, none when it wouldn't help), two loads can't take the same room, no release()
waits for a lock, memory pressure and a lowered limit unload, and a start loads dictation then the voice without
unloading or failing. Stand-ins: the computer's numbers, the models, the model runner and the voice worker.

  python3 backend/tests/test_budget.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, shutil, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waits import nothing_more_for, wait_until
from waudio import budget as B, config
tmp = Path(tempfile.mkdtemp()) / "config.toml"; shutil.copy(config.EXAMPLE, tmp); config.PATH = tmp
from waudio import app as A
from waudio.engine import Engine, models
from waudio.hub.app import AppModels
from waudio.mac_driver.llm import LocalLlm
from waudio.worker import remote
A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)  # never your real history
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)  # nor your real logs


class Mac:
    """The computer's numbers: 128 GiB, what is free (GiB) and its memory pressure."""
    def __init__(self, free=1000.0, pressure=1):
        self.free, self.level = free, pressure

    def budget(self, percent=60):
        return B.Budget({"limit_percent": percent}, total=lambda: 128 * B.GIB, free=lambda: self.free * B.GIB / 1e9,
                        pressure=lambda: self.level)


class Fake:
    """A registered model; its release() frees `size` on the Mac given."""
    order = []

    def __init__(self, budget, key, size, used=0.0, busy=False, refuses=False, mac=None, late=0.0):
        self.key, self.size, self.used, self.busy, self.refuses, self.mac, self.late = key, size, used, busy, refuses, mac, late
        self.loaded = True
        budget.add(key, f"the {key}", lambda: self.loaded, lambda: self.size, lambda: self.used, lambda: not self.busy,
                   self.release)

    def release(self):
        if self.busy or self.refuses or not self.loaded:
            return False
        self.loaded = False
        Fake.order.append(self.key)
        if self.mac:
            def back():
                self.mac.free += self.size
            threading.Timer(self.late, back).start() if self.late else back()
        return True


def refused(budget, key, need, name="the voice"):
    try:
        budget.done(budget.take(key, need, name))
    except B.NoRoom as e:
        return e
    return None


def the_limit_refuses_with_the_numbers():
    b = Mac().budget()
    Fake(b, "a", 70, busy=True)
    e = refused(b, "tts", 10)
    assert e and e.reason == "limit" and str(e) == (f"Not enough memory for the voice: it needs about 10 GB; {A.NAME} may use "
        "76.8 GB and 70 GB is in use. Raise Memory for models in Settings → General, or unload a model."), e
    assert not refused(b, "tts", 6), "6 more fits"
    assert not refused(b, "a", 76), "a model being replaced counts as gone"


def free_memory_refuses_and_keeps_a_reserve():
    b = Mac(free=10).budget()
    e = refused(b, "tts", 5)  # 8 GB (a sixteenth) stays for the Mac
    assert e and e.reason == "free" and "only 10 GB is free on this Mac, and 8 GB of that is left for the Mac" in str(e), e
    assert str(e).endswith("Quit other apps."), e
    assert "only 3 GB is free on this Mac. Quit" in str(refused(Mac(free=3).budget(), "tts", 5))
    assert not refused(Mac(free=14).budget(), "tts", 5)


def the_least_recently_used_idle_model_goes_first():
    Fake.order.clear()
    b = Mac().budget()
    for key, used in (("a", 3), ("b", 1), ("c", 2)):
        Fake(b, key, 20, used)
    assert not refused(b, "new", 30) and Fake.order == ["b"], Fake.order
    Fake.order.clear()
    assert not refused(b, "new", 50) and Fake.order == ["c"], Fake.order


def a_model_in_use_never_goes():
    for how in ("busy", "refuses"):  # it says so beforehand, or only when asked to go
        Fake.order.clear()
        b = Mac().budget()
        Fake(b, "a", 30, 1, **{how: True}), Fake(b, "b", 30, 2)
        assert not refused(b, "new", 40) and Fake.order == ["b"], (how, Fake.order)


def nothing_is_unloaded_when_it_would_not_help():
    for mac in (Mac(), Mac(free=9)):
        Fake.order.clear()
        b = mac.budget()
        Fake(b, "a", 60, busy=True), Fake(b, "b", 5, mac=mac)
        assert refused(b, "new", 30) and Fake.order == [], Fake.order


def two_loads_cannot_take_the_same_room():
    for mac, need in ((Mac(free=30), 15), (Mac(), 40)):  # free memory; the limit
        b = mac.budget()
        got, hold, inside = [], threading.Event(), threading.Barrier(2)

        def load(key):
            inside.wait(5)
            try:
                with b.admit(key, need, key):
                    got.append("in")
                    hold.wait(5)
            except B.NoRoom:
                got.append("no")
        threads = [threading.Thread(target=load, args=(k,), daemon=True) for k in ("x", "y")]
        for t in threads:
            t.start()
        wait_until(lambda: len(got) == 2, what="both loads decided")
        hold.set()
        for t in threads:
            t.join(5)
        assert sorted(got) == ["in", "no"], (need, got)
        assert not b.loads


def a_load_that_already_holds_its_memory_is_not_counted_twice():
    mac = Mac(free=40)
    b = mac.budget()
    first = b.take("x", 20, "x")
    mac.free = 20  # its worker has taken it all, and it isn't finished
    second = b.take("y", 10, "y")
    b.done(first), b.done(second)


def what_is_unloaded_during_a_load_is_free_again():
    mac = Mac(free=30)
    b = mac.budget()
    first = b.take("x", 20, "x")
    Fake(b, "a", 15, mac=mac)
    Fake.order.clear()
    second = b.take("y", 12, "y")
    assert Fake.order == ["a"], Fake.order
    b.done(first), b.done(second)


def memory_that_comes_back_late_is_waited_for():
    Fake.order.clear()
    mac = Mac(free=10)
    b = mac.budget()
    Fake(b, "a", 10, 1, mac=mac, late=0.5), Fake(b, "b", 10, 2, mac=mac)
    assert not refused(b, "new", 8) and Fake.order == ["a"], Fake.order


def a_starts_load_unloads_nothing_and_waits_for_calm():
    Fake.order.clear()
    mac = Mac()
    b = mac.budget()
    Fake(b, "a", 70)
    with b.background():
        assert refused(b, "new", 10) and Fake.order == []
    mac.level = 2
    with b.background():
        assert refused(b, "new", 1).reason == "pressure"
    assert not refused(b, "new", 1), "only a start's load minds the pressure"


def memory_pressure_unloads_the_largest_idle_one_per_check():
    Fake.order.clear()
    mac = Mac(pressure=2)
    b = mac.budget()
    Fake(b, "a", 5), Fake(b, "b", 20), Fake(b, "c", 10), Fake(b, "d", 30, busy=True)
    b.housekeeping()
    assert Fake.order == ["b"], Fake.order
    mac.level = 4
    b.housekeeping()
    assert Fake.order == ["b", "c"], Fake.order
    mac.level = 1
    b.housekeeping()
    assert Fake.order == ["b", "c"], Fake.order


def a_lowered_limit_unloads_idle_models_until_it_fits():
    Fake.order.clear()
    b = Mac().budget()
    Fake(b, "a", 20, 2), Fake(b, "b", 20, 1), Fake(b, "c", 20, 0, busy=True), Fake(b, "d", 5, 3)
    b.housekeeping()
    assert Fake.order == []
    b.cfg["limit_percent"] = 20  # 25.6 GB: what is in use stays
    b.housekeeping()
    assert Fake.order == ["b", "a"], Fake.order


def the_numbers_and_their_defaults():
    b = Mac(free=50.4).budget()
    Fake(b, "a", 2.6)
    assert b.status() == {"total": 128, "limit": 77, "used": 3, "free": 50}, b.status()
    for value, percent in ((None, 60), ("x", 60), (99, 75), (1, 10), (45, 45)):
        b.cfg["limit_percent"] = value
        assert b.percent() == percent, value
    unknown = B.Budget({}, total=lambda: None, free=lambda: None, pressure=lambda: 1)
    assert not refused(unknown, "x", 999) and unknown.status() == {"total": None, "limit": None, "used": 0, "free": None}
    d = Path(tempfile.mkdtemp()); (d / "sub").mkdir()
    (d / "a.safetensors").write_bytes(b"\0" * 1000); (d / "sub" / "b.safetensors").write_bytes(b"\0" * 500)
    assert B.estimate(d) == 1500 * 1.27 / 2**30 and B.estimate("") == 0 == B.estimate(d / "gone")


# ---------- the real models' release(): never waits, never while in use ----------
class Runner:
    log = []
    hold = None

    def __init__(s, path): s.path = path; Runner.log.append("asr")
    def transcribe(s, *a, **k):
        if Runner.hold: Runner.hold.wait(5)
        return "English", "hello there", "hello there"
    def close(s): pass


class VoiceWorker:
    hold = None
    alive, info = True, {"sample_rate": 24000, "is_breeze": False}

    def __init__(s, start, **kw): Runner.log.append("tts")
    def call(s, *a, **k):
        if VoiceWorker.hold: VoiceWorker.hold.wait(5)
        return None, (__import__("numpy").zeros(2400, "float32"),)
    def close(s): pass


models.load = lambda backend, path: Runner(path)
remote.Worker = VoiceWorker


def held_elsewhere(lock, release):
    """release() while another thread holds its lock -> what it said, or "waited"."""
    have, let_go, said = threading.Event(), threading.Event(), []

    def hold():
        with lock:
            have.set()
            let_go.wait(10)
    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert have.wait(5)
    t = threading.Thread(target=lambda: said.append(release()), daemon=True)
    t.start()
    t.join(2)
    let_go.set()
    holder.join(5)
    return said[0] if said else "waited"


def no_release_waits_for_a_lock():
    engine = Engine({"model": "/m", "backend": "x"})
    engine.load()
    tts = remote.RemoteTts({"model": "/v"})
    tts.load()
    llm = LocalLlm({})
    llm.worker = type("W", (), {"alive": True, "close": lambda s: None})()
    pages = AppModels(type("App", (), {"cfg": {"ocr": {}}})())
    pages._ocr = type("Ocr", (), {"alive": True, "close": lambda s: None})()
    cases = [(engine.load_lock, engine.release), (tts.lock, tts.release), (llm.lock, llm.release), (pages.ocr_lock, pages.release_ocr)]
    assert cases
    for lock, release in cases:
        assert held_elsewhere(lock, release) is False, release
        assert release() is True and release() is False, release  # idle: it goes, once


def a_model_in_use_says_no():
    engine = Engine({"model": "/m", "backend": "x"})
    tts = remote.RemoteTts({"model": "/v"})
    cases = [(Runner, lambda: engine.transcribe(__import__("numpy").zeros(1600, "float32")), engine.release),
             (VoiceWorker, lambda: tts.speak("hi"), tts.release)]
    assert cases
    for fake, use, release in cases:
        fake.hold, before = threading.Event(), None
        t = threading.Thread(target=use, daemon=True)
        t.start()
        wait_until(lambda: engine.runner if fake is Runner else tts.worker, what="the model in use")
        assert release() is False, release
        fake.hold.set()
        t.join(5)
        fake.hold = None
        assert release() is True, release
    llm = LocalLlm({})
    llm.worker = type("W", (), {"alive": True, "close": lambda s: None})()
    llm.keep_awake = True  # a mac-driver session
    assert llm.release() is False and llm.idling is False and llm.loaded
    llm.keep_awake = False
    assert llm.idling and llm.release() is True


def the_page_reader_asks_before_it_loads():
    closed = []

    class Pages:
        alive = True
        def __init__(s, *a, **k): pass
        def read(s, image, route=None): return {"blocks": []}
        def close(s): closed.append(1)
    usual, remote.RemoteOcr = remote.RemoteOcr, Pages
    try:
        mac = Mac(free=9)
        pages = AppModels(type("App", (), {"cfg": {"ocr": {"level": "high"}}, "budget": mac.budget()})())
        pages.app.budget.add("ocr", "the page reader", lambda: pages.ocr_loaded, lambda: pages.ocr_size, lambda: 0,
                             lambda: True, pages.release_ocr)
        try:
            pages.ocr(None)
            raise AssertionError("read without room")
        except B.NoRoom as e:
            assert "the page reader" in str(e) and "3 GB" in str(e), e
        assert not pages.ocr_loaded and not pages.ocr_lock.locked()
        mac.free = 20
        pages.ocr(None)
        assert pages.ocr_loaded and pages.ocr_size == 3.0
    finally:
        remote.RemoteOcr = usual


def a_swap_waits_for_the_old_models_memory():
    """A model changed, or its worker dead: what the old one gives back may take a moment to show. A first load waits
    for nothing."""
    from waudio.engine.engine import Engine
    from waudio.worker.remote import RemoteTts
    gone = []  # when a model was closed

    def free():
        return (8.0 if gone and time.monotonic() < gone[-1] + 0.4 else 100.0) * B.GIB / 1e9  # 8 is the reserve

    class Pages:
        alive = True
        def __init__(s, *a, **k): pass
        def read(s, image, route=None): return {"blocks": []}
        def close(s): gone.append(time.monotonic())

    close = lambda s: gone.append(time.monotonic())
    usual = remote.RemoteOcr, Runner.close, VoiceWorker.close
    remote.RemoteOcr, Runner.close, VoiceWorker.close = Pages, close, close
    try:
        b = B.Budget({}, total=lambda: 128 * B.GIB, free=free, pressure=lambda: 1)
        engine = Engine({"model": model_folder("one"), "backend": "x"}, {})
        voice = RemoteTts({"model": model_folder("voice-one")})
        pages = AppModels(type("App", (), {"cfg": {"ocr": {"level": "high"}}, "budget": b})())
        for key, model in (("asr", engine), ("tts", voice), ("ocr", pages)):
            b.add(key, f"the {key}", lambda: False, lambda: 0.0, lambda: 0, lambda: False, lambda: False)
        engine.budget = voice.budget = b
        engine.load(); voice.load(); pages.ocr(None)
        engine.cfg["model"] = model_folder("two"); engine.load()
        assert engine.loaded_model == engine.cfg["model"]
        engine.runner.alive = False; engine.load()  # its worker is gone
        assert engine.loaded
        voice.cfg["model"] = model_folder("voice-two"); voice.load()
        assert voice.loaded_model == voice.cfg["model"]
        pages.app.cfg["ocr"]["level"] = "low"; pages.ocr(None)
        assert pages.ocr_loaded
        gone.clear(); engine.unload(); engine.load(unloaded=True)  # (the model test's way back)
        short = B.Budget({}, total=lambda: 128 * B.GIB, free=lambda: 8.0 * B.GIB / 1e9, pressure=lambda: 1)
        short.add("asr", "the asr", lambda: False, lambda: 0.0, lambda: 0, lambda: False, lambda: False)
        engine.unload(); engine.budget = short
        t = time.monotonic()
        try:
            engine.load()
            raise AssertionError("loaded without room")
        except B.NoRoom:
            assert time.monotonic() - t < 1.0, "a first load waited"
    finally:
        remote.RemoteOcr, Runner.close, VoiceWorker.close = usual


def the_language_models_size_is_its_own_word():
    a = app(Mac())
    a.llm = type("Llm", (), {"loaded": True, "size": lambda s: 7.5})()
    assert a.budget.held()["llm"] == 7.5, a.budget.held()
    closed(a)


# ---------- the app: what it registers, and what a start loads ----------
def model_folder(name, size=1_000_000):
    d = Path(tempfile.mkdtemp()) / name; d.mkdir()
    header = json.dumps({"__metadata__": {"format": "mlx"}}).encode()
    (d / "config.json").write_text(json.dumps({"model_type": "qwen3_asr"}))
    scratch.sized(d / "model.safetensors", len(header).to_bytes(8, "little") + header, size)
    return str(d)


def app(mac):
    A.osd.hud = lambda s, d="": None
    A.osd.play = lambda *a: None
    a = A.App()
    a.refresh = lambda: None
    a.budget._total, a.budget._free_gb = lambda: 128 * B.GIB, lambda: mac.free * B.GIB / 1e9
    a.budget.pressure = lambda: mac.level
    a.cfg["engine"].update(model=model_folder("asr"), backend="mlx_audio")
    a.cfg["read"].update(model=model_folder("voice"), voice="")
    threading.Thread(target=a.worker, daemon=True).start()
    return a


def closed(a):
    a.jobs.put(None)
    a.reader.close()
    a.server.stop()


def a_start_loads_dictation_then_the_voice():
    Runner.log.clear()
    a = app(Mac())
    a.load_at_start()
    wait_until(lambda: a.engine.loaded and a.reader.resident and not a.reader.loading, what="both models, their loads over")
    assert Runner.log == ["asr", "tts"], Runner.log
    held = a.budget.held()
    assert set(held) == {"asr", "tts"} and held["asr"] == B.estimate(a.cfg["engine"]["model"]) > 0, held
    assert a.snapshot()["memory"]["total"] == 128
    closed(a)
    Runner.log.clear()
    a = app(Mac())
    a.cfg["memory"]["load_at_start"] = False
    a.load_at_start()
    nothing_more_for(0.3)
    assert Runner.log == [] and not a.engine.loaded
    closed(a)


def a_start_skips_quietly():
    def no_model(a): a.cfg["engine"]["model"] = a.cfg["read"]["model"] = ""
    def gone(a): a.cfg["engine"]["model"] = a.cfg["read"]["model"] = "/nowhere/model"
    def no_room(a): a.budget._free_gb = lambda: 0.0
    def pressure(a): a.budget.pressure = lambda: 2
    cases = [no_model, gone, no_room, pressure]
    assert cases
    for case in cases:
        a = app(Mac())
        Runner.log.clear()
        told = []
        a.notify = lambda text, **kw: told.append(text)
        a.reader.on_error = lambda *x: told.append(x)
        case(a)
        a.jobs.put(("load", "start"))
        nothing_more_for(0.5)
        assert Runner.log == [] and not told and not a.error and not a.loading, (case.__name__, Runner.log, told, a.error)
        closed(a)


def a_start_never_unloads_another():
    a = app(Mac())
    Fake.order.clear()
    Fake(a.budget, "other", 76.8)
    Runner.log.clear()
    a.jobs.put(("load", "start"))
    nothing_more_for(0.5)
    assert Runner.log == [] and Fake.order == [] and not a.error, (Runner.log, Fake.order)
    closed(a)


def the_apps_models_make_way_only_when_idle():
    a = app(Mac())
    a.load_at_start()
    wait_until(lambda: a.engine.loaded and a.reader.resident and not a.reader.loading, what="both models, their loads over")
    for busy, undo in ((lambda: setattr(a, "pending", 1), lambda: setattr(a, "pending", 0)),
                       (lambda: setattr(a, "starting", True), lambda: setattr(a, "starting", False)),
                       (lambda: setattr(a.driver, "run", object()), lambda: setattr(a.driver, "run", None))):
        busy()
        assert a._release_asr() is False and a.engine.loaded
        undo()
    a.reader.active = True  # reading, paused too
    assert a._release_voice() is False and a.reader.resident
    a.reader.active = False
    a.budget.pressure = lambda: 2
    a.budget.housekeeping(), a.budget.housekeeping()
    assert not a.engine.loaded and not a.reader.resident
    closed(a)


the_limit_refuses_with_the_numbers()
free_memory_refuses_and_keeps_a_reserve()
the_least_recently_used_idle_model_goes_first()
a_model_in_use_never_goes()
nothing_is_unloaded_when_it_would_not_help()
two_loads_cannot_take_the_same_room()
a_load_that_already_holds_its_memory_is_not_counted_twice()
what_is_unloaded_during_a_load_is_free_again()
memory_that_comes_back_late_is_waited_for()
a_starts_load_unloads_nothing_and_waits_for_calm()
memory_pressure_unloads_the_largest_idle_one_per_check()
a_lowered_limit_unloads_idle_models_until_it_fits()
the_numbers_and_their_defaults()
no_release_waits_for_a_lock()
a_model_in_use_says_no()
the_page_reader_asks_before_it_loads()
a_swap_waits_for_the_old_models_memory()
the_language_models_size_is_its_own_word()
a_start_loads_dictation_then_the_voice()
a_start_skips_quietly()
a_start_never_unloads_another()
the_apps_models_make_way_only_when_idle()
print("memory budget checks: ok")
