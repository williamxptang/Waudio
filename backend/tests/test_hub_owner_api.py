#!/usr/bin/env python3
"""The settings page's calls for the hub and the model server (backend/waudio/server/hub_api.py), with a real hub and a stand-in
the model server (its LLM on the GPU, with Lite and Fast); this Mac's keychain stood in for (never the owner's own):
- the owner sees each backend's health and the full "needs attention" text, never a key or a token;
- a model server that can't be reached is said in plain words, with its address;
- Wbridge's key is saved and removed (shown only as saved or not), and the backend reads a new one at once; no provider keys;
- a caller is added (its token once), capped and removed; a cap that isn't a whole number is refused;
- the newest calls come from the log's end, never what was said;
- the owner's test question is answered by Wbridge through a profile and logged as the app's own call;
- the owner's preview says where a call would go and why a backend is passed over, calling and logging nothing;
- The model server's engines and modes are read, and its LLM mode set (at its next idle moment), a pin set and let go;
- a [hub] or [plugins] setting is checked whole before it is saved, and a table is saved as TOML.

  python3 backend/tests/test_hub_owner_api.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import json, tomllib
from types import SimpleNamespace
from modelserver_kit import timed, wait_for
from hub_kit import MacStandin, hub, server, stop_all
from waudio import platforms as osd
from waudio.config import toml_value
from waudio.hub.app import keep_name
from waudio.hub.backends import ModelServer
from waudio.hub.settings import Settings as HubSettings
from waudio.server.api import Api
from waudio import NAME

KEYCHAIN = {}
osd.secret = lambda name: KEYCHAIN.get(name)  # a stand-in keychain: the owner's own is never touched
osd.set_secret = lambda name, value: (KEYCHAIN.__setitem__(name, value) if value else KEYCHAIN.pop(name, None)) or True
osd.has_secret = lambda name: name in KEYCHAIN


def api_on(h, cfg=None):
    return Api(SimpleNamespace(hub=h, plugins=None, cfg=cfg or {"hub": {}, "plugins": {}}))


def the_owner_sees_health_and_problems_never_a_secret():
    p = server(llm_modes={"lite": (), "fast": ()})
    h = hub({"asr": ["server"]}, server_port=p["relay"].port)
    token = h.callers.add("notes-app")
    h.attention.set("server-down", "server hasn't answered for 3 min: 10.0.0.5:8080 refused", "Check the model server.")
    code, out = api_on(h).call("GET", "hub", {})
    assert code == 200 and [a["what"] for a in out["attention"] if a["key"] == "server-down"][0].endswith("refused"), out["attention"]  # the owner's: in full
    assert "server" in out["backends"] and out["callers"][0]["name"] == "notes-app"
    assert "profiles" not in out and "keys" not in out, "the hub keeps no LLM profiles or provider keys any more"
    text = json.dumps(out)
    assert token not in text and "token_sha256" not in text, "no token, not even its hash"


def an_unreachable_server_is_said_plainly():
    code, out = api_on(hub({})).call("POST", "hub/test", {"url": "http://127.0.0.1:9"})
    assert code == 400 and out["error"].startswith("Can't reach the model server at 127.0.0.1"), out
    assert "Errno" not in out["error"] and "isn't running" in out["error"], "plain words, never an error number"
    p = server()
    code, out = api_on(hub({})).call("POST", "hub/test", {"url": f"https://127.0.0.1:{p['relay'].port}"})  # TLS to plain
    assert code == 400 and out["error"].endswith("(no answer)"), out


def a_key_is_saved_and_removed_never_shown():
    h = hub({})  # keyless: Wbridge's key isn't saved yet
    api = api_on(h)
    assert api.call("POST", "hub/key", {"name": "wbridge", "value": "sk-test-new"}) == (200, {"saved": True})
    assert KEYCHAIN["wbridge"] == "sk-test-new"
    assert h.router.backends["wbridge"].key_saved() and h.router.backends["wbridge"]._key[1] == "sk-test-new", "counted at once"
    assert api.call("GET", "hub", {})[1]["wbridge_key"] is True
    assert "sk-test-new" not in json.dumps(api.call("GET", "hub", {})[1])
    assert api.call("POST", "hub/key", {"name": "wbridge", "value": ""}) == (200, {"saved": False})
    assert "wbridge" not in KEYCHAIN and api.call("GET", "hub", {})[1]["wbridge_key"] is False
    assert h.router.backends["wbridge"].key_saved() is False
    for name in ("server", "claude", "deepseek", "nobody"):  # no provider keys any more: none is saved, whatever the name
        assert api.call("POST", "hub/key", {"name": name, "value": "x"})[0] == 400, name
    assert not {"server", "claude", "deepseek", "nobody"} & set(KEYCHAIN), KEYCHAIN
    # an old provider's key is never deleted by the hub; the owner can remove one on request (an empty value), and only
    # one named like an old provider
    KEYCHAIN.update({"deepseek": "sk-old", "claude": "sk-old2", "wbridge-x": "keep"})
    assert api.call("POST", "hub/key", {"name": "deepseek", "value": ""}) == (200, {"saved": False})
    assert "deepseek" not in KEYCHAIN and KEYCHAIN["claude"] == "sk-old2", KEYCHAIN  # that one only
    for name in ("Bad Name", "../x", "x" * 40, "server"):
        assert api.call("POST", "hub/key", {"name": name, "value": ""})[0] == 400, name
    KEYCHAIN.pop("claude"), KEYCHAIN.pop("wbridge-x")


def old_providers_keys_still_in_the_keychain_are_named_once_at_start_and_never_deleted():
    from waudio.hub.settings import leftover_provider_keys_note
    KEYCHAIN.update({"deepseek": "sk-old-secret", "wbridge": "sk-w", "stranger": "sk-s"})
    try:
        table = {"providers": {"deepseek": {"url": "https://x.example/v1"}, "claude": {"kind": "claude"}, "server": {}, "Bad Name": {}},
                 "llm": ["deepseek:x"]}
        note = leftover_provider_keys_note(table, osd.has_secret)
        assert "deepseek" in note and "claude" not in note and "stranger" not in note and "sk-" not in note, note  # names only
        assert "wbridge" not in note.split("(")[1], note
        assert set(KEYCHAIN) == {"deepseek", "wbridge", "stranger"}, "nothing was deleted"
        for none in (None, {}, {"providers": [1]}, {"providers": "x"}, {"providers": {"claude": {}}}):
            assert leftover_provider_keys_note(none, osd.has_secret) is None, none
        assert leftover_provider_keys_note(table, lambda n: (_ for _ in ()).throw(OSError("keychain locked"))) is None
    finally:
        for n in ("deepseek", "wbridge", "stranger"):
            KEYCHAIN.pop(n, None)


def the_snapshot_says_whether_a_key_is_saved_without_asking_the_keychain_or_naming_it():
    from waudio.app import App
    usual = osd.secret
    h = hub({})
    KEYCHAIN["wbridge"] = "sk-snapshot-secret"
    try:
        import subprocess, threading
        readers = []
        osd.secret = lambda name: readers.append(threading.current_thread()) or None  # (a background read is allowed)
        real = subprocess.run
        subprocess.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError("a subprocess on the snapshot path"))
        try:
            snap = App.hub_snapshot(SimpleNamespace(hub=h, hub_problem=None, cfg={"hub": {}}))
        finally:
            subprocess.run = real
        assert snap["wbridge_key"] is False, "nothing read yet: false, never a wait"
        assert threading.current_thread() not in readers, "the keychain was read on the snapshot's own thread"
        osd.secret = usual
        h.router.backends["wbridge"].set_key(KEYCHAIN["wbridge"])
        snap = App.hub_snapshot(SimpleNamespace(hub=h, hub_problem=None, cfg={"hub": {}}))
        assert snap["settings"]["server_name"] == h.router.shown("server"), snap["settings"]
        assert snap["wbridge_key"] is True and "sk-snapshot-secret" not in json.dumps(snap)
    finally:
        osd.secret = usual
        KEYCHAIN.pop("wbridge", None)


def the_servers_own_name_goes_on_with_a_hub_started_again_for_the_same_server_only():
    def made(url="https://gpu-box.local:8080", pin="aa" * 32):
        return SimpleNamespace(router=SimpleNamespace(backends={"server": ModelServer(url, pin=pin)}))
    heard = made()
    heard.router.backends["server"].shown = "lab-box"  # as its status said
    name = lambda h: h.router.backends["server"].shown
    for again, want in ((made(), "lab-box"), (made(pin="bb" * 32), "gpu-box"), (made("https://other.local:8080"), "other")):
        assert name(again) != "lab-box", "a new hub knows only the address's name"
        keep_name(again, heard)
        assert name(again) == want == again.router.backends["server"].http.who, (name(again), want)
    keep_name(made(), None), keep_name(None, heard)  # the hub was off, or can't start
    none = SimpleNamespace(router=SimpleNamespace(backends={}))
    keep_name(none, heard), keep_name(made(), none)  # no server set
    assert "server_name" not in HubSettings.__dataclass_fields__, "a name is never a setting"


def search_goes_to_the_server_with_the_hubs_own_key_and_only_for_callers_allowed_it():
    """The model server's search through the hub: only a caller allowed "search" by name; the hub's own key goes with
    it (from the keychain, never the caller's token); the server's answer comes back as it is (MCP's session too);
    only the search paths, with a plain query on the list only; a key the server refuses, or one saved for a server
    trusted before, and nothing goes there; the owner's test lists the collections."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from hub_kit import ask
    seen = []  # (method, path, headers) of each call at the server

    class Search(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, code, obj, extra=()):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/status":
                return self.answer(200, {"server": {"version": "1", "host": "lab-02"}, "engines": {}})
            self.do_POST()

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, dict(self.headers.items()), body))
            if self.headers.get("Authorization") != "Bearer rk-test":
                return self.answer(401, {"error": {"message": "that key isn't one of this server's"}})
            if "/secret/" in self.path:  # a collection this key may not search: the server's own refusal
                return self.answer(403, {"error": {"message": "not one of this key's collections"}})
            if self.path.startswith("/v1/vector_stores") and self.command == "GET":
                return self.answer(200, {"object": "list", "data": [{"id": "notes", "name": "notes"}], "has_more": False})
            if self.path == "/mcp":
                return self.answer(200, {"jsonrpc": "2.0", "id": 1, "result": {}}, [("Mcp-Session-Id", "s-1")])
            return self.answer(200, {"object": "vector_store.search_results.page", "data": [{"filename": "a.md", "score": 0.9}]})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Search)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    KEYCHAIN.clear()
    try:
        h = hub({"server_url": f"http://127.0.0.1:{srv.server_address[1]}"}, keys={})
        h.secret = KEYCHAIN.get
        api = api_on(h)
        assert api.call("GET", "hub", {})[1]["search_key"] is None
        assert api.call("POST", "hub/search-test", {})[1]["ok"] is False
        assert api.call("POST", "hub/key", {"name": "server:search", "value": "rk test"})[0] == 400, "one plain line"
        assert api.call("POST", "hub/key", {"name": "server:search", "value": "rk-test"}) == (200, {"saved": True})
        assert api.call("GET", "hub", {})[1]["search_key"] == "saved"
        test = api.call("POST", "hub/search-test", {})[1]
        assert test["ok"] and test["collections"] == ["notes"], test
        plain = h.callers.add("plain")  # the default services: not search
        finder = h.callers.add("finder", services=["search"])
        before = len(seen)
        got = ask(h, "POST", "/v1/search", {"query": "pump"}, plain)
        assert got["status"] == 403 and len(seen) == before, (got["status"], "a caller not allowed search reached it")
        cases = [  # (method, path, body, extra headers, status, what the server saw)
            ("POST", "/v1/search", {"query": "pump"}, {}, 200, ("POST", "/v1/search")),
            ("GET", "/v1/vector_stores?limit=5", None, {}, 200, ("GET", "/v1/vector_stores?limit=5")),
            ("POST", "/v1/vector_stores/notes/search", {"query": "pump"}, {}, 200, ("POST", "/v1/vector_stores/notes/search")),
            ("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Mcp-Session-Id": "s-1"}, 200, ("POST", "/mcp")),
            ("POST", "/v1/vector_stores/secret/search", {"query": "pump"}, {}, 403, ("POST", "/v1/vector_stores/secret/search")),
            ("GET", "/v1/search", None, {}, 404, None),
            ("POST", "/v1/search?x=1", {"query": "pump"}, {}, 400, None),
            ("GET", "/v1/vector_stores?limit=5;rm", None, {}, 400, None),
            ("POST", "/v1/vector_stores/../search", {"query": "pump"}, {}, 404, None),
            ("POST", "/v1/vector_stores/notes/files", {}, {}, 404, None),
        ]
        assert cases
        for method, path, body, extra, status, at in cases:
            before = len(seen)
            got = ask(h, method, path, body, finder, headers=extra)
            assert got["status"] == status, (path, got["status"], got["body"][:200])
            if at is None:
                assert len(seen) == before, (path, "a call that isn't search reached the server")
                continue
            m, p, hs, sent = seen[-1]
            assert (m, p) == at and hs.get("Authorization") == "Bearer rk-test", (path, m, p)
            assert finder not in json.dumps(hs) and plain not in json.dumps(hs), "the caller's token never goes there"
            if body is not None:
                assert json.loads(sent) == body, (path, sent)
            assert got["headers"]["x-" + NAME.lower() + "-backend"] == "server"
            if status == 403:  # the server's own words come back, never "the hub's key"
                assert b"this key's collections" in got["body"] and b"search key" not in got["body"], got["body"]
            if path == "/mcp":
                assert hs.get("Mcp-Session-Id") == "s-1" and got["headers"].get("mcp-session-id") == "s-1", (hs, got["headers"])
        assert json.loads(ask(h, "POST", "/v1/search", {"query": "pump"}, finder)["body"])["data"][0]["filename"] == "a.md"
        KEYCHAIN["server:search"] = " rk-wrong"  # a key the server refuses: the owner is told it's the key
        h.forget_search_key()
        got = ask(h, "POST", "/v1/search", {"query": "pump"}, finder)
        assert got["status"] != 200 and "search key" in got["body"].decode(), got
        KEYCHAIN["server:search"] = "ab" * 32 + " rk-test"  # saved for a server trusted before this one
        h.forget_search_key()
        before = len(seen)
        got = ask(h, "POST", "/v1/search", {"query": "pump"}, finder)
        assert got["status"] != 200 and len(seen) == before, "a key saved for another server never goes to this one"
        assert api.call("GET", "hub", {})[1]["search_key"] == "elsewhere"
        assert api.call("POST", "hub/key", {"name": "server:search", "value": ""}) == (200, {"saved": False})
        assert "server:search" not in KEYCHAIN and api.call("GET", "hub", {})[1]["search_key"] is None
        https = hub({"server_url": "https://127.0.0.1:9"}, keys={})  # not trusted yet: no key is kept for it
        assert api_on(https).call("POST", "hub/key", {"name": "server:search", "value": "rk-test"})[0] == 400
        assert "server:search" not in KEYCHAIN
    finally:
        srv.shutdown()
        KEYCHAIN.clear()


def keys_are_known_without_reading_them():
    usual = osd.secret
    osd.secret = lambda name: (_ for _ in ()).throw(AssertionError("the key itself was read"))
    try:
        from waudio.server.hub_api import HubApi
        HubApi._keys_seen = (0.0, {})
        KEYCHAIN["wbridge"] = "sk-test"
        assert api_on(hub({})).call("GET", "hub", {})[1]["wbridge_key"] is True
    finally:
        osd.secret = usual
        KEYCHAIN.pop("wbridge", None)
        from waudio.server.hub_api import HubApi
        HubApi._keys_seen = (0.0, {})


# own test: callers, not keys
def a_caller_is_added_capped_and_removed():
    h = hub({})
    api = api_on(h)
    code, out = api.call("POST", "hub/callers/add", {"name": "opencode", "services": ["llm"], "daily_calls": 50})
    assert code == 200 and h.callers.who(out["token"]).name == "opencode"
    assert api.call("POST", "hub/callers/cap", {"name": "opencode", "daily_calls": 7})[0] == 200
    assert h.callers.who(out["token"]).daily_calls == 7
    assert api.call("POST", "hub/callers/cap", {"name": "opencode", "daily_calls": "7"})[0] == 400
    assert api.call("POST", "hub/callers/remove", {"name": "opencode"})[0] == 200 and h.callers.who(out["token"]) is None
    assert api.call("POST", "hub/callers/remove", {"name": "opencode"})[0] == 400


def the_owners_question_is_answered_and_logged_as_the_apps():
    h = hub({}, llm=True)
    api = api_on(h)
    code, out = api.call("POST", "hub/llm-test", {"profile": "fast", "prompt": "Say ready."})
    assert code == 200 and out["backend"].startswith("wbridge") and out["text"] == "from wbridge" and out["ms"] >= 0, out
    calls = api.call("GET", "hub/calls", {"limit": 5})[1]["calls"]
    assert calls and calls[0]["caller"] == "waudio" and calls[0]["service"] == "llm", calls[:1]
    assert "Say ready" not in json.dumps(calls), "never what was asked"
    assert api.call("POST", "hub/llm-test", {"profile": "default", "prompt": " "})[0] == 400


# own test: the model server's own engines and modes
def server_is_read_and_its_llm_mode_set():
    p = server(llm_modes={"lite": (), "fast": ()})
    h = hub({"asr": ["server"]}, server_port=p["relay"].port)
    api = api_on(h)
    code, st = api.call("GET", "server", {})
    assert code == 200 and st["engines"]["llm"]["state"] == "ready" and st["modes"]["llm"]["mode"] == "lite", st
    import socket
    from waudio.hub.settings import server_label
    assert h.router.backends["server"].probe()[0]
    h.settings.asr = ["server"]
    assert h.router.shown("server") == server_label("", socket.gethostname()) != "Model server"  # by the name it gives itself
    code, out = api.call("POST", "server/mode", {"mode": "fast"})
    assert code == 200 and out["when"] in ("next idle", "now"), out
    assert wait_for(lambda: p["sup"].queue.modes()["llm"]["mode"] == "fast", within=10)
    assert api.call("POST", "server/mode", {"mode": "turbo"})[0] == 400
    assert wait_for(lambda: p["sup"].engines["llm"].state == "ready", within=10)
    assert api.call("POST", "server/pin", {"engine": "llm"}) == (200, {"pinned": {"0": "llm"}})
    assert api.call("POST", "server/pin", {"engine": None})[0] == 200


def a_hub_or_plugins_setting_is_checked_whole_before_it_is_saved():
    api = api_on(hub({}), cfg={"hub": {"asr": ["mac"], "server_url": "https://10.0.0.5:8080"}, "plugins": {"dirs": []}})
    cases = [  # (section, key, value, saved?)
        ("hub", "asr", ["server", "mac"], True),
        ("hub", "asr", ["claude"], False),  # Claude doesn't take dictation
        ("hub", "asr", ["wbridge"], False),  # nor Wbridge
        ("hub", "nope", 1, False),
        ("plugins", "quiet_hours", "late", False),
        ("plugins", "dirs", ["/no/such/folder"], False),
        ("plugins", "daily_calls", 50, True),
        ("plugins", "dirs", "~/plugins", False),  # one folder written as text: never each of its letters
    ]
    assert cases
    for section, key, value, ok in cases:
        try:
            api.validate(section, key, value)
            saved = True
        except ValueError:
            saved = False
        assert saved == ok, (section, key, value)
    # two saved folders gone (a drive unplugged): either can still be removed, and another added beside them
    import tempfile
    from pathlib import Path
    gone = [str(Path(tempfile.mkdtemp()) / f"gone-{n}") for n in (1, 2)]
    here = tempfile.mkdtemp()
    try:
        api.validate("plugins", "dirs", [gone[1]])
        raise AssertionError("a new folder that isn't there is refused")
    except ValueError:
        pass
    api.app.cfg["plugins"]["dirs"] = gone
    api.validate("plugins", "dirs", [gone[1]])
    api.validate("plugins", "dirs", [*gone, here])


def a_value_over_several_lines_is_replaced_whole():
    import tempfile
    from pathlib import Path
    from waudio import config
    p = Path(tempfile.mkdtemp()) / "c.toml"
    p.write_text('[hub]\nllm = [\n  "server:qwen4",  # first\n  "claude:x",\n]\nport = 8686\n[other]\nllm = 1\n')
    config.set_value("hub", "llm", ["deepseek:deepseek-chat"], p)
    assert tomllib.loads(p.read_text()) == {"hub": {"llm": ["deepseek:deepseek-chat"], "port": 8686}, "other": {"llm": 1}}


def a_switched_off_hub_says_so_and_asks_no_one():
    api = api_on(hub({"on": False}))
    assert api.call("GET", "hub", {})[1]["on"] is False, "the hub state says it is off"
    status, body = api.call("POST", "hub/llm-test", {"profile": "default", "prompt": "Say ready."})
    assert status == 400 and "switched off" in body["error"], (status, body)


def a_table_is_saved_as_toml():
    cases = [{"fast": ["server:qwen4"], "two words": []}, {}, ["a", "b"], True, 3.5, 'say "hi"']
    assert cases
    for v in cases:
        assert tomllib.loads("k = " + toml_value(v))["k"] == v, v


try:
    timed(the_owner_sees_health_and_problems_never_a_secret)
    timed(an_unreachable_server_is_said_plainly)
    timed(a_key_is_saved_and_removed_never_shown)
    timed(a_caller_is_added_capped_and_removed)
    timed(the_owners_question_is_answered_and_logged_as_the_apps)
    timed(old_providers_keys_still_in_the_keychain_are_named_once_at_start_and_never_deleted)
    timed(the_snapshot_says_whether_a_key_is_saved_without_asking_the_keychain_or_naming_it)
    timed(server_is_read_and_its_llm_mode_set)
    timed(a_hub_or_plugins_setting_is_checked_whole_before_it_is_saved)
    timed(a_table_is_saved_as_toml)
    timed(a_switched_off_hub_says_so_and_asks_no_one)
    timed(keys_are_known_without_reading_them)
    timed(the_servers_own_name_goes_on_with_a_hub_started_again_for_the_same_server_only)
    timed(search_goes_to_the_server_with_the_hubs_own_key_and_only_for_callers_allowed_it)
    timed(a_value_over_several_lines_is_replaced_whole)
finally:
    stop_all()
print("hub owner API checks: ok")
