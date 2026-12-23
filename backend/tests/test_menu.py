#!/usr/bin/env python3
"""The menu-bar menu (app.py menu): what is used from the menu bar, the rest in Settings. Idle it has the
status line, dictation, Settings, Restart and Quit — no History, Troubleshoot or Load model; Unload all
models shows only while a model is loaded, says how much it frees, and unloads dictation and voice both, even a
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


def shown(a):
    return [str(i.text) for i in a.menu().items if i.visible and i is not A.pystray.Menu.SEPARATOR]


def idle_menu_has_only_what_is_used_from_the_menu_bar():
    a = app()
    labels = shown(a)
    assert labels[1:] == ["● Start dictation", "Settings…", f"Restart (v{A.__version__})", f"Quit {A.NAME}"], labels
    assert not any(w in l for l in labels for w in ("History", "Troubleshoot", "Load model", "Unload")), labels
    a.server.stop(); a.reader.close()


def unload_all_shows_while_a_model_is_loaded_and_unloads_them_all():
    for asr, tts in ((True, False), (False, True), (True, True)):
        a = app(asr, tts)
        a.model_memory = lambda: {"asr": 1.25 if asr else None, "tts": 0.5 if tts else None}
        item = next(i for i in a.menu().items if str(i.text).startswith("Unload all models"))
        assert item.visible and str(item.text) == f"Unload all models (free {1.25 * asr + 0.5 * tts:.1f} GB)", str(item.text)
        item(None)
        end = time.time() + 5
        while (a.engine.loaded or a.reader.engine.loaded) and time.time() < end:
            time.sleep(0.05)
        assert not a.engine.loaded and not a.reader.engine.loaded, (asr, tts)
        assert not item.visible  # nothing left to unload
        a.server.stop(); a.reader.close()
    a = app(True)
    a.model_memory = lambda: {"asr": None, "tts": None}  # memory unknown: no number made up
    assert any(str(i.text) == "Unload all models" for i in a.menu().items if i.visible)
    a.server.stop(); a.reader.close()


def the_owners_unload_frees_a_model_used_a_moment_ago():
    a = app(True)
    a.cfg["engine"]["unload_after_minutes"] = 10
    a.last_used = time.monotonic()  # dictation used just now
    item = next(i for i in a.menu().items if str(i.text).startswith("Unload all models"))
    item(None)
    end = time.time() + 5
    while a.engine.loaded and time.time() < end:
        time.sleep(0.05)
    assert not a.engine.loaded, "the owner asked: unloaded, used a moment ago or not"
    a.server.stop(); a.reader.close()


def the_idle_unload_waits_for_a_use_since():
    cases = [  # (used how long ago, s; unloaded?)
        (0, False),  # a hub call began after the idle check queued its unload: kept
        (1200, True),
    ]
    assert cases
    for ago, unloaded in cases:
        a = app(True)
        a.cfg["engine"]["unload_after_minutes"] = 10
        a.last_used = time.monotonic() - ago
        a.jobs.put(("unload", "idle"))  # the idle check's job, queued a moment before
        end = time.time() + 2
        while a.engine.unloads == 0 and time.time() < end:
            time.sleep(0.05)
        assert a.engine.unloads == int(unloaded), (ago, a.engine.unloads)
        a.server.stop(); a.reader.close()


def the_hubs_page_reader_is_unloaded_with_the_rest():
    a = app()
    freed = []
    a.hub = type("Hub", (), {})()
    a.hub.attention = type("Attention", (), {"list": lambda self: []})()  # nothing on its list
    a.hub.adapter = type("Pages", (), {"ocr_loaded": True, "unload_ocr": lambda self, idle_s=None: freed.append(idle_s)})()
    item = next(i for i in a.menu().items if str(i.text).startswith("Unload all models"))
    assert item.visible, "the page reader a hub call started is a model too"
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


idle_menu_has_only_what_is_used_from_the_menu_bar()
the_idle_unload_waits_for_a_use_since()
the_hubs_page_reader_is_unloaded_with_the_rest()
the_owners_unload_frees_a_model_used_a_moment_ago()
unload_all_shows_while_a_model_is_loaded_and_unloads_them_all()
the_icon_is_shown_and_redrawn_on_the_main_thread_only()
print("menu checks: ok")
