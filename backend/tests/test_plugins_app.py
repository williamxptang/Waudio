#!/usr/bin/env python3
"""Plugins inside the app (backend/waudio/plugins/app.py, app.py): with no plugin folder of the owner's set, the plugin
host reads the default one; a wrong [plugins] turns plugins off with a reason on the owner's list (the app still
starts); while a plugin holds the microphone alone, nothing of the app's own records (dictation, a voice recording,
the microphone check).

  python3 backend/tests/test_plugins_app.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys, tempfile, threading
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plugin_kit  # noqa: F401  (a check never uses the owner's Trash)
from waudio import config

tmp = Path(tempfile.mkdtemp()) / "config.toml"
tmp.write_text(config.EXAMPLE.read_text())
config.PATH = tmp
from waudio import app as A  # noqa: E402  (after PATH is redirected)
from waudio.hub.router import Attention  # noqa: E402
from waudio.plugins import app as plugin_app  # noqa: E402
from waudio.plugins import devices as dev  # noqa: E402
from modelserver_kit import timed  # noqa: E402

A.osd.data_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.log_dir = (lambda d=Path(tempfile.mkdtemp()): d)
A.osd.permissions = lambda: {"microphone": True, "accessibility": True}


def an_app(plugins_table):
    return SimpleNamespace(cfg={"plugins": plugins_table}, hub=SimpleNamespace(attention=Attention(), port=0,
                                                                              settings=SimpleNamespace(tokens="required")),
                           recorder=SimpleNamespace(active=False))


def with_no_folder_set_the_default_folder_is_read():
    """No folder of the owner's set: the plugin host still runs, and a plugin put in the default folder
    (<data>/plugins/installed) is found; the owner's folders come after it."""
    import shutil
    default = A.osd.data_dir() / "plugins" / "installed"
    for table in ({}, {"dirs": []}):
        h = plugin_app.start(an_app(table))
        try:
            assert h is not None and h.folders()[0] == default and default.is_dir(), (table, h and h.folders())
        finally:
            h.close()
    shutil.copytree(plugin_kit.EXAMPLE, default / "hello-hub")
    mine = tempfile.mkdtemp()
    h = plugin_app.start(an_app({"dirs": [mine, str(default)]}))
    try:
        assert "examples.hello-hub" in h.plugins and h.folders() == [default, Path(mine)], h.folders()
    finally:
        h.close()
        shutil.move(default / "hello-hub", tempfile.mkdtemp())  # out of the default folder: the next check starts clean


def a_wrong_plugins_setting_turns_plugins_off_with_a_reason():
    app = an_app({"dirs": ["/nowhere"], "quiet_hours": "late"})
    assert plugin_app.start(app) is None
    assert [i["key"] for i in app.hub.attention.list()] == ["plugins-settings"], app.hub.attention.list()


def tokens_local_puts_unenforced_uses_on_the_owners_list():
    app = an_app({"dirs": [tempfile.mkdtemp()]})
    app.hub.settings.tokens = "local"
    app.hub.quiet = None
    h = plugin_app.start(app)
    try:
        assert "plugins-tokens-local" in {i["key"] for i in app.hub.attention.list()}
    finally:
        h.close()


def the_tokens_warning_follows_the_hub_the_host_is_pointed_at():
    app = an_app({"dirs": [tempfile.mkdtemp()]})
    app.hub.settings.tokens = "local"
    app.hub.quiet = None
    h = plugin_app.start(app)
    cases = [("local", True, True), ("required", True, False), ("local", False, False)]  # tokens, hub on, warned
    assert cases
    try:
        for tokens, on, warned in cases:
            new = SimpleNamespace(attention=Attention(), settings=SimpleNamespace(tokens=tokens, on=on), quiet=None)
            h.repoint(new)  # a [hub] change (the same port)
            assert ("plugins-tokens-local" in {i["key"] for i in new.attention.list()}) == warned, (tokens, on)
    finally:
        h.close()


def the_apps_own_recordings_wait_for_a_plugin_holding_the_mic_alone():
    a = A.App()
    a.refresh = lambda: None

    class NoMic:  # never the real microphone, even if a check were to let a recording through
        active = False

        def start(self):
            raise AssertionError("a recording started while a plugin held the mic alone")

        def stop(self):
            return None

    a.recorder = NoMic()
    devices = dev.Devices()
    devices.add("mic", "mic", "the Mac's mic")
    devices.lease("mic", "plugin.bench", exclusive=True)
    a.plugins = SimpleNamespace(devices=devices, name_of=lambda holder: "Bench" if holder == "plugin.bench" else holder)
    try:
        assert a.mic_taken() == "Bench", "named as the owner knows it"
        notes = []
        a.notify = notes.append
        a._sound = lambda *k: None
        a._start()
        assert not a.recorder.active and "Bench" in notes[-1], notes
        try:
            a.record_voice(4)
            raise AssertionError("recorded a voice while a plugin held the mic alone")
        except ValueError as e:
            assert "Bench" in str(e), e
        from waudio import checks
        from waudio.input import microphone

        def no_probe(seconds):  # never the real microphone, even if the check were to go ahead
            raise AssertionError("the microphone check opened the mic while a plugin held it alone")

        usual, microphone.probe = microphone.probe, no_probe
        try:
            row = checks.check_microphone(a)[0]
        finally:
            microphone.probe = usual
        assert row["level"] == "yellow" and "Bench" in row["text"], row  # the mic check stands aside too
    finally:
        a.plugins = None
        a.server.stop()
        a.reader.close()


timed(with_no_folder_set_the_default_folder_is_read)
timed(a_wrong_plugins_setting_turns_plugins_off_with_a_reason)
timed(tokens_local_puts_unenforced_uses_on_the_owners_list)
timed(the_tokens_warning_follows_the_hub_the_host_is_pointed_at)
timed(the_apps_own_recordings_wait_for_a_plugin_holding_the_mic_alone)
print("plugin app checks: ok")
