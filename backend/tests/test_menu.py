#!/usr/bin/env python3
"""The menu-bar menu (app.py menu): what is used from the menu bar, the rest in Settings. Its rows stay where they are
and change their words: dictation, reading the selection, mac-driver (when it is switched on), each with its shortcut;
then the last dictation to copy, History, and Models: each model loaded or unloaded by its row, with the memory it
uses, and Unload all, which says how much it frees and unloads every one of them, even a
model used a moment ago (the idle unload's wait is not the owner's), and the page reader a hub call started; the
idle unload waits for a use since it was queued. The menu-bar icon itself is shown and redrawn on the main thread
only: pystray calls app.py's _icon_ready on a thread of its own, where macOS drops drawing changes (a blank icon).

  python3 backend/tests/test_menu.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
tmp.write_text(config.EXAMPLE.read_text())
config.PATH = tmp
from waudio import app as A  # noqa: E402  (after PATH is redirected)

A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.permissions = lambda: {"microphone": True, "accessibility": True}


class Model:
    """A model holder: loaded or not; unload() records the call."""
    def __init__(self, loaded): self.loaded, self.unloads, self.loaded_model, self.runner = loaded, 0, None, None
    def load(self): self.loaded = True
    def unload(self): self.loaded = False; self.unloads += 1


def app(asr=False, tts=False):
    a = A.App()
    a.engine = Model(asr); a.refresh = lambda: None
    voice = Model(tts)
    a.reader.engine = voice
    a.reader.unload = voice.unload  # the reader's own job queue would do this on its thread
    threading.Thread(target=a.worker, daemon=True).start()
    return a


def rows(menu):
    return [i for i in menu.items if i.visible and i is not A.pystray.Menu.SEPARATOR]


def shown(a):
    return [str(i.text) for i in rows(a.menu())]


def row(a, starts, menu=None):
    return next(i for i in (menu or a.menu()).items if str(i.text).startswith(starts))


def models(a):
    return row(a, "Models").submenu


def soon(done, what, within=5):
    end = time.time() + within
    while not done():
        assert time.time() < end, what
        time.sleep(0.02)


def closed(a):
    a.server.stop(); a.reader.close()


def shortcuts(a):
    a.cfg["shortcut"]["keys"], a.cfg["read"]["keys"], a.cfg["mac_driver"]["keys"] = "double:fn", "double:alt", "alt+g"


def idle_menu_is_short_and_shows_each_shortcut():
    a = app(); shortcuts(a)
    osd_mac, A.osd.MAC = A.osd.MAC, True
    try:
        rest = ["Copy last dictation", "History…", "Models", "Settings…", "Restart", f"Quit {A.NAME}"]
        a.cfg["mac_driver"]["on"] = False
        assert shown(a)[1:] == ["Start dictation  (Fn ×2)", "Read selected text  (Option ×2)", *rest], shown(a)
        a.cfg["mac_driver"]["on"] = True
        assert shown(a)[3] == "Start mac-driver  (⌥G)" and shown(a)[4:] == rest, shown(a)
        a.cfg["read"]["keys"] = ""  # no shortcut set: none shown
        assert "Read selected text" in shown(a), shown(a)
    finally:
        A.osd.MAC = osd_mac
        closed(a)


def the_first_line_says_ready_or_what_is_loading():
    a = app(True)
    real, A.health.problems = A.health.problems, lambda app, perms=None: []
    try:
        for loaded in (True, False):
            a.engine.loaded = loaded
            assert shown(a)[0] == "Ready" and a.status_text() != "Ready", shown(a)  # the page's own text says more
        a.loading = True
        assert shown(a)[0] == "Loading the dictation model…"
        a.loading, a.llm = False, Llm(loading=True)
        assert shown(a)[0] == "Loading mac-driver's language model…"
        A.health.problems = lambda app, perms=None: [{"text": "Broken"}]
        assert shown(a)[0] == "Loading mac-driver's language model…" and not a.menu().items[0].enabled, "no fix for it"
        a.llm.loading = False
        assert shown(a)[0] == "Broken — fix…" and a.menu().items[0].enabled
    finally:
        A.health.problems = real
        closed(a)


class Llm:
    """A stand-in for the language model this Mac runs itself."""
    memory_gb = 46.0
    def __init__(self, loaded=False, loading=False, wrong=""):
        self.loaded, self.loading, self.wrong, self.calls = loaded, loading, wrong, []
    def load(self):
        self.calls.append(("load", threading.current_thread()))
        if self.wrong: raise ValueError(self.wrong)
        self.loaded = True
    def unload(self): self.calls.append(("unload", threading.current_thread())); self.loaded = self.loading = False


def each_model_is_loaded_and_unloaded_by_its_own_row():
    a = app(); a.llm, a.cfg["read"]["model"], a.cfg["llm"]["model"] = Llm(), "/a/voice", "/a/model"
    a.reader.load = a.reader.engine.load
    a.model_memory = lambda: {"asr": 1.25, "tts": 0.5, "ocr": None, "llm": 46.0}
    try:
        cases = [("Dictation", lambda: a.engine.loaded, "1.2 GB"), ("Reading aloud", lambda: a.reader.engine.loaded, "0.5 GB"),
                 ("Language model for mac-driver", lambda: a.llm.loaded, "46.0 GB")]
        assert cases
        for name, loaded, gb in cases:
            item = row(a, name, models(a))
            assert item.enabled and not item.checked and str(item.text) == name, (name, str(item.text))
            item(None); soon(loaded, f"{name} loaded")
            assert item.checked and str(item.text) == f"{name}: {gb}", str(item.text)
            item(None); soon(lambda: not loaded(), f"{name} unloaded")
        assert [c for c, _ in a.llm.calls] == ["load", "unload"], a.llm.calls
        assert all(t is not threading.main_thread() for _, t in a.llm.calls), "a load on the menu's thread stops the app"
        assert not any(l.startswith("Reading pages") for l in map(str, (i.text for i in rows(models(a))))), "no hub: no row"
        assert str(rows(models(a))[-1].text) == f"{A.NAME} v{A.__version__}" and not rows(models(a))[-1].enabled
    finally:
        closed(a)


def a_model_in_use_or_not_chosen_is_not_clicked_away():
    a = app(True, True); a.llm = Llm(loaded=True)
    a.cfg["read"]["model"], a.cfg["llm"]["model"] = "/a/voice", "/a/model"
    names = lambda: [n for n in ("Dictation", "Reading aloud", "Language model for mac-driver") if row(a, n, models(a)).enabled]
    try:
        assert len(names()) == 3, names()
        a.pending = 1; assert "Dictation" not in names(); a.pending = 0
        a.driver.run = object()  # a session: the model it talks to stays
        item = row(a, "Language model", models(a))
        assert not item.enabled; item(None); time.sleep(0.1); assert a.llm.calls == [], "clicked as it began"
        assert "Dictation" not in names(), "mac-driver hears through it"
        a.driver.run = None
        a.cfg["read"]["model"] = a.cfg["llm"]["model"] = ""
        assert len(names()) == 3, "loaded, though no longer chosen: it can still go"
        a.llm.loaded, a.cfg["llm"]["model"] = False, ""  # nothing to load
        assert "Language model for mac-driver" not in names(), names()
    finally:
        a.driver.run = None
        closed(a)


def a_model_another_program_uses_is_left_alone():
    from waudio.hub.app import AppModels
    a = app(True, True); a.cfg["read"]["model"] = "/a/voice"
    pages = AppModels(a); pages._ocr = type("Ocr", (), {"alive": True})()
    a._hub_pages = lambda: pages
    usable = lambda: [n for n in ("Dictation", "Reading aloud", "Reading pages") if row(a, n, models(a)).enabled]
    during = []
    a.engine.transcribe = lambda audio, **kw: during.append(usable()) or type("R", (), dict(text="", language="", raw="", capped=False, cut=False))()
    a.reader.engine.sample_rate, a.reader.engine.streams = 24000, True
    a.reader.engine.speak = lambda text, **kw: during.append(usable())
    try:
        assert len(usable()) == 3, usable()
        pages.transcribe(None, None, None, None, False, None)
        pages.speak("Hi.", "v", None, None, None, threading.Event(), lambda rate: None)
        with pages.ocr_lock: during.append(usable())
        assert during == [["Reading aloud", "Reading pages"], ["Dictation", "Reading pages"], ["Dictation", "Reading aloud"]], during
        assert len(usable()) == 3, "free again after each"
    finally:
        closed(a)


def the_three_rows_never_move():
    a = app(); a.recorder = type("Recorder", (), {"active": True})(); osd_mac, A.osd.MAC = A.osd.MAC, True
    a.cfg["mac_driver"]["on"], a.reader.last_text = True, "words"
    try:
        assert [l.split("  ")[0] for l in shown(a)[1:4]] == ["Stop dictation", "Read selected text", "Start mac-driver"], shown(a)
        assert shown(a)[4:6] == ["Cancel dictation: type nothing more", "Read again"], shown(a)
    finally:
        A.osd.MAC = osd_mac
        closed(a)


def nothing_is_redrawn_while_quitting():
    a = app(); del a.refresh
    icon, queued, real = Icon(), [], A.osd.run_on_main
    a.icon, a._quitting, A.osd.run_on_main = icon, True, queued.append
    a.icon_ready.set()
    try:
        a.refresh()
        assert queued, "the redraw waits for the main thread"
        queued.pop()()
        assert not icon.touched, icon.touched
    finally:
        A.osd.run_on_main = real
        closed(a)


def a_model_that_does_not_load_says_why():
    a = app(); a.llm = Llm(wrong="Not enough free memory"); a.cfg["llm"]["model"] = "/a/model"
    told, a.notify, a._sound = [], lambda text, **kw: told.append(text), lambda kind: None
    row(a, "Language model", models(a))(None)
    soon(lambda: told, "why it didn't load")
    assert told == ["Not enough free memory"], told
    closed(a)


def the_menu_hears_of_the_language_models_changes():
    from waudio.mac_driver.llm import LocalLlm
    heard, llm = [], LocalLlm({"model": ""})
    llm.changed = lambda: heard.append(llm.loading)
    try:
        llm.load()
    except Exception as e:  # no model chosen, or no engine on this machine
        assert str(e), e
    assert heard == [True, False], heard  # as it begins to load, and when that ended
    a = app(); del a.refresh
    assert a.llm.changed == a.refresh, "the app draws the menu again"
    closed(a)


def reading_has_one_row_that_changes():
    a = app(); shortcuts(a); did = []
    reader = type("Reader", (), {"active": False, "paused": False, "loading": False, "resident": False, "last_text": "", "engine": Model(False),
                                 "pause": lambda s: did.append("pause"), "resume": lambda s: did.append("resume"),
                                 "stop": lambda s: did.append("stop"), "load": None, "unload": None})()
    real, a.reader, a.on_read = a.reader, reader, lambda: did.append(("read", threading.current_thread() is threading.main_thread()))
    wait, A.MENU_GONE_S = A.MENU_GONE_S, 0.01
    try:
        row(a, "Read selected text")(None); soon(lambda: did, "the selection read")
        assert did == [("read", False)], did  # it waits for the menu to close, on a thread of its own
        reader.active = True; did.clear()
        assert "Stop reading  (Esc)" in shown(a) and not any(l.startswith("Read ") for l in shown(a)), shown(a)
        row(a, "Pause reading  (Option ×2)")(None); reader.paused = True
        row(a, "Go on reading  (Option ×2)")(None); row(a, "Stop reading")(None)
        assert did == ["pause", "resume", "stop"], did
        reader.active, reader.last_text = False, "words"
        assert "Read again" in shown(a) and "Stop reading  (Esc)" not in shown(a), shown(a)
    finally:
        a.reader, A.MENU_GONE_S = real, wait
        closed(a)


def the_last_dictation_is_copied():
    a = app(); copied, told = [], []
    real, A.osd.copy_text = A.osd.copy_text, copied.append
    a.notify = lambda text, **kw: told.append(text)
    try:
        cases = [([], ""), (["one", "two"], "two"), (["one", A.FAILED_TEXT], "one"), (["one", A.UNTRANSCRIBED], "one"),
                 (["one", f"so far {A.FAILED_TEXT}"], "so far")]
        assert cases
        for texts, last in cases:
            a.history.clear(); a.history.extend({"text": t} for t in texts); copied.clear()
            item = row(a, "Copy last dictation")
            assert item.enabled is bool(last), (texts, item.enabled)
            item(None)
            assert copied == ([last] if last else []), (texts, copied)
        assert len(told) == 4 and all(t.startswith("Copied") for t in told), told
    finally:
        A.osd.copy_text = real
        closed(a)


def unload_all_is_there_while_a_model_is_loaded_and_unloads_them_all():
    for asr, tts, llm in ((True, False, False), (False, True, False), (False, False, True), (True, True, True)):
        a = app(asr, tts); a.llm = Llm(loaded=llm)
        a.model_memory = lambda: {"asr": 1.25 if asr else None, "tts": 0.5 if tts else None, "ocr": None, "llm": 46.0 if llm else None}
        item = row(a, "Unload all", models(a))
        assert item.enabled and str(item.text) == f"Unload all (free {1.25 * asr + 0.5 * tts + 46.0 * llm:.1f} GB)", str(item.text)
        item(None)
        soon(lambda: not (a.engine.loaded or a.reader.engine.loaded or a.llm.loaded), f"unloaded {(asr, tts, llm)}")
        assert not item.enabled  # nothing left to unload
        closed(a)
    a = app(True)
    a.model_memory = lambda: {"asr": None, "tts": None}  # memory unknown: no number made up
    item = row(a, "Unload all", models(a))
    assert item.enabled and str(item.text) == "Unload all", str(item.text)
    closed(a)


def the_owners_unload_frees_a_model_used_a_moment_ago():
    a = app(True)
    a.last_used = time.monotonic()  # dictation used just now
    item = row(a, "Unload all", models(a))
    item(None)
    end = time.time() + 5
    while a.engine.loaded and time.time() < end:
        time.sleep(0.05)
    assert not a.engine.loaded, "the owner asked: unloaded, used a moment ago or not"
    a.server.stop(); a.reader.close()


def the_hubs_page_reader_is_unloaded_with_the_rest():
    a = app()
    freed = []
    a.hub = type("Hub", (), {})()
    a.hub.attention = type("Attention", (), {"list": lambda self: []})()  # nothing on its list
    a.hub.adapter = type("Pages", (), {"ocr_loaded": True, "unload_ocr": lambda self: freed.append(None)})()
    item = row(a, "Unload all", models(a))
    assert item.enabled, "the page reader a hub call started is a model too"
    assert row(a, "Reading pages", models(a)).visible and row(a, "Reading pages", models(a)).checked
    item(None)
    assert freed == [None], freed
    a.hub = None
    a.server.stop(); a.reader.close()


class Icon:
    """A stand-in for pystray's icon: notes what is touched, and on which thread. `broken`: it can't be shown."""
    def __init__(self, broken=False):
        self.__dict__.update(touched=[], broken=broken)

    def note(self, name):
        self.touched.append((name, threading.current_thread()))

    def __setattr__(self, name, value):
        self.note(name)
        if self.broken: raise ValueError("cannot show icon")
        self.__dict__[name] = value

    def update_menu(self): self.note("update_menu")


def started(icon, quitting=False):
    """An app whose icon's setup hook ran as pystray runs it (its own thread): the app, and what waits for the
    main thread's loop."""
    a, queued = app(), []
    del a.refresh  # the real one
    a.icon, a._quitting = icon, quitting
    A.osd.run_on_main = queued.append
    hook = threading.Thread(target=a._icon_ready, args=(icon,))
    hook.start(); hook.join(10)
    assert not hook.is_alive(), "the setup hook never ended"
    assert not icon.touched, f"the setup hook's own thread touched the icon: {[n for n, _ in icon.touched]}"
    assert a.icon_running.is_set() and not a.icon_ready.is_set()  # quit may stop it; nothing may redraw it yet
    return a, queued


def the_icon_is_shown_and_redrawn_on_the_main_thread_only():
    real_main, real_tint, real_log = A.osd.run_on_main, A.osd.tray_tint, A.log.exception
    A.osd.tray_tint = lambda icon, on: icon.note("tray_tint")
    said = []; A.log.exception = lambda text, *args: said.append(text)
    try:
        for broken, quitting in ((False, False), (True, False), (False, True)):
            icon = Icon(broken); said.clear()
            a, queued = started(icon, quitting)
            while queued: queued.pop(0)()
            names = [n for n, _ in icon.touched]
            if quitting: assert names == [], names  # quit came first: left alone
            elif broken: assert names == ["visible"] and said and not a.icon_ready.is_set(), (names, said)  # and said
            else:
                assert names[0] == "visible" and {"title", "update_menu"} <= set(names), names  # shown, then its state
                assert icon.visible is True and a.icon_ready.is_set() and not said, said
            a.server.stop(); a.reader.close()
    finally:
        A.osd.run_on_main, A.osd.tray_tint, A.log.exception = real_main, real_tint, real_log


idle_menu_is_short_and_shows_each_shortcut()
the_first_line_says_ready_or_what_is_loading()
each_model_is_loaded_and_unloaded_by_its_own_row()
a_model_in_use_or_not_chosen_is_not_clicked_away()
a_model_another_program_uses_is_left_alone()
the_three_rows_never_move()
nothing_is_redrawn_while_quitting()
a_model_that_does_not_load_says_why()
the_menu_hears_of_the_language_models_changes()
reading_has_one_row_that_changes()
the_last_dictation_is_copied()
the_hubs_page_reader_is_unloaded_with_the_rest()
the_owners_unload_frees_a_model_used_a_moment_ago()
unload_all_is_there_while_a_model_is_loaded_and_unloads_them_all()
the_icon_is_shown_and_redrawn_on_the_main_thread_only()
print("menu checks: ok")
