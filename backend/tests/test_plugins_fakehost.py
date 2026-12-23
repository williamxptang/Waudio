#!/usr/bin/env python3
"""The fake host a plugin's own tests use (backend/waudio/plugins/fakehost.py; docs/plugins.md, "Testing a plugin"):
it runs the public example plugin (examples/hello-hub) whole, its page, check, actions and job, against the fake hub
(which knows the example's token and uses, and answers the voice list the guideline sends a plugin to), with no
hardware and no running app; its command line answers a page; it runs its plugin alone, whatever sits beside it; it
has a fake of every device kind.

  python3 backend/tests/test_plugins_fakehost.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import contextlib, io, json
from modelserver_kit import timed, wait_for
from plugin_kit import EXAMPLE
from waudio.plugins import devices as dev
from waudio.plugins.fakehost import FakeHost, main


def the_fake_host_runs_the_example_plugin_whole():
    with FakeHost(EXAMPLE) as h:
        assert h.host.page(h.id)["rows"][0]["tone"] == "ok"
        assert all(r["tone"] == "ok" for r in h.host.check(h.id)["rows"])
        cases = [("ask", False), ("read-page", False), ("speak", False), ("save-note", True)]
        assert cases
        for action, yes in cases:
            assert h.host.run(h.id, action, confirmed=yes)["ok"], action
        jid = h.host.run(h.id, "round-trip")["job"]
        assert wait_for(lambda: h.host.job(jid)["done"], within=20)
        assert h.host.job(jid)["result"] == {"ok": True, "message": "heard: a fake dictation"}, h.host.job(jid)
        assert {s for _, s, code in h.hub.calls if code == 200} >= {"llm", "ocr", "speak", "tts", "asr"}, h.hub.calls


def it_leaves_nothing_behind_once_closed():
    """Its scratch state (approvals, the fake hub's records) is gone once it closes; what the plugin asked the hub
    stays readable (h.hub.calls)."""
    with FakeHost(EXAMPLE) as h:
        assert h.host.run(h.id, "ask")["ok"] and h.state.exists()
    assert not h.state.exists(), h.state
    assert h.hub.calls, "what it asked the hub is still there to read"


def its_command_line_answers_a_page():
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main([str(EXAMPLE), "status"])
    assert code == 0 and json.loads(out.getvalue())["title"] == "Hello, hub", out.getvalue()


def it_runs_its_plugin_alone_whatever_sits_beside_it():
    import shutil, tempfile
    from pathlib import Path
    side = Path(tempfile.mkdtemp())
    mine = side / "hello-hub"
    shutil.copytree(EXAMPLE, mine)
    (side / "twin").mkdir()
    (side / "twin" / "waudio-plugin.json").write_text((EXAMPLE / "waudio-plugin.json").read_text())  # the same id
    with FakeHost(mine) as h:
        assert h.host.page(h.id)["title"] == "Hello, hub" and h.host.problems == []


def it_has_a_fake_of_every_device_kind():
    with FakeHost(EXAMPLE) as h:
        kinds = {d["kind"] for d in h.host.devices.snapshot().values()}
    assert kinds == set(dev.KINDS), kinds


timed(the_fake_host_runs_the_example_plugin_whole)
timed(it_leaves_nothing_behind_once_closed)
timed(its_command_line_answers_a_page)
timed(it_runs_its_plugin_alone_whatever_sits_beside_it)
timed(it_has_a_fake_of_every_device_kind)
print("fake host checks: ok")
