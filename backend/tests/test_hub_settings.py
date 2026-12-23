#!/usr/bin/env python3
"""The hub's settings (backend/waudio/hub/settings.py, config.example.toml's [hub]): the example reads, with Waudio's
own models for every service; the LLM is Wbridge's alone (no setting, no provider: an older file's llm, llm_profiles,
providers and llm_via still load and are ignored); a mistake is refused with a reason that names it.

  python3 backend/tests/test_hub_settings.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys, tomllib
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio.hub.settings import SettingsError, parse, server_label


def the_model_server_goes_by_the_name_it_gives_itself():
    """Its name is its own (its /status server.host), never the owner's to type: else its address's host name, else
    "Model server" (numbers or this Mac name nothing); a name it gives that can't be shown is not used. An older
    config.toml's server_name still reads, and changes nothing."""
    import http.server, json, threading
    from types import SimpleNamespace
    from waudio.hub.backends import ModelServer
    from waudio.hub.router import Router
    from waudio.server.api import Api
    cases = [  # (address, the name it gives, the name shown)
        ("https://lab-02.local:8080", "lab-02", "lab-02"),
        ("https://lab-02.local:8080", None, "lab-02"),
        ("https://gpu-box.example.org:8080", None, "gpu-box"),
        ("https://192.168.1.20:8080", None, "Model server"),
        ("https://[fe80::1]:8080", None, "Model server"),
        ("http://127.0.0.1:8080", None, "Model server"),
        ("http://localhost:8080", None, "Model server"),
        ("https://100.64.0.7:8080", "lab-02", "lab-02"),
        ("https://192.168.1.20:8080", "  lab-02\n ", "lab-02"),
        ("https://192.168.1.20:8080", "", "Model server"),
        ("https://192.168.1.20:8080", "lab-02.corp.example.org", "lab-02"),  # one name, before and after it speaks
        ("https://192.168.1.20:8080", "x" * 41, "Model server"),
        ("https://192.168.1.20:8080", "bad\x00name", "Model server"),
        ("https://192.168.1.20:8080", 7, "Model server"),
        ("", None, "Model server"),
    ]
    assert cases
    for url, said, want in cases:
        assert server_label(url, said) == want, (url, said, server_label(url, said))
    both = parse({"server_url": "https://lab-02.local:8080", "server_away": "https://100.64.0.7:8080"})
    assert both.server_away == "https://100.64.0.7:8080" and both.shown("server") == "lab-02"  # named by home's
    old = parse({"server_name": "Model server", "server_url": "https://lab-02.local:8080"})
    assert not hasattr(old, "server_name") and old.shown("server") == "lab-02"

    # a model server here, in plain http: its status names it, and the hub and its test say that name from then on
    said = {"name": "lab-02"}

    class Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"server": {"version": "9.9", "state": "running", **({"host": said["name"]} if said["name"] else {})},
                               "engines": {}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Status)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        s = parse({"server_url": url})
        b = ModelServer(url)
        router = Router(s, {"server": b})
        assert router.shown("server") == "Model server"  # nothing heard yet: its address names nothing
        assert b.http.who == "Model server"  # and its failures say so before it has spoken (never "None")
        assert ModelServer("https://lab-02.local:8080").http.who == "lab-02"
        assert b.probe()[0] and router.shown("server") == "lab-02" and b.http.who == "lab-02"
        said["name"] = None
        assert b.probe()[0] and router.shown("server") == "lab-02"  # a status without it: the name it gave stays
        said["name"] = "lab-03"
        assert b.probe()[0] and router.shown("server") == "lab-03"  # renamed: the new one
        test = Api(SimpleNamespace(hub=None, plugins=None, cfg={"hub": {}, "plugins": {}})).call("POST", "hub/test", {"url": url})[1]
        assert test["ok"] and test["name"] == "lab-03" and test["message"].startswith("lab-03 answered in"), test
    finally:
        srv.shutdown()


def the_example_reads_with_this_macs_models_first():
    s = parse(tomllib.loads((ROOT / "config.example.toml").read_text())["hub"])
    assert s.on and s.tokens == "required" and s.asr == s.tts == s.ocr == ["mac"], s
    assert 1024 <= s.port <= 65535 and s.fallback


def tokens_are_required_unless_the_owner_says_otherwise():
    assert parse({}).tokens == "required" and parse(None).tokens == "required"


def a_model_server_off_this_mac_is_https_and_one_here_may_be_plain_http():
    for url in ("https://10.0.0.5:8080", "http://127.0.0.1:8080", "http://localhost:8080"):
        assert parse({"server_url": url, "server_cert_sha256": "a" * 64}).server_url == url


def the_llm_is_wbridges_alone_and_an_older_file_that_set_up_its_own_still_loads_and_is_ignored():
    s = parse({})
    assert [n for n, services in s.backends().items() if "llm" in services] == ["wbridge"], s.backends()
    assert s.route("llm") == [("wbridge", None)] and s.route("llm", "fast") == [("wbridge", None)], s.route("llm")
    assert "wbridge" in s.used()
    old = {"llm": ["claude:claude-sonnet-5-5", "lmstudio:qwen", "server:x"], "llm_profiles": {"fast": ["server:qwen4"]},
           "llm_via": "", "providers": {"claude": {"kind": "claude", "command": "~/.local/bin/claude"},
                                        "lmstudio": {"url": "http://127.0.0.1:1234/v1", "key": False}},
           "claude_binary": "~/.local/bin/claude", "mac_llm_url": "http://127.0.0.1:8080/v1", "deepseek_url": "https://x.example/v1",
           "model_options": {"llm": {"server:Qwen4 35B A3B": {"thinking": False}}, "tts": {"mac:Breeze": {"temperature": 0.8}}}}
    s = parse(old)
    assert s.route("llm") == [("wbridge", None)] and s.backends().keys() == {"mac", "server", "wbridge"}, (s.route("llm"), s.backends())
    assert "server" not in s.used()  # the old LLM route to the model server no longer needs its address
    assert not hasattr(s, "providers") and not hasattr(s, "llm_via") and not hasattr(s, "llm_profiles") and not hasattr(s, "llm")
    assert s.model_options == {"tts": {"mac:Breeze": {"temperature": 0.8}}}, s.model_options  # the llm part read and dropped
    assert parse({"llm_via": "garbage", "providers": 5, "llm": "x", "llm_profiles": [1]}).route("llm") == [("wbridge", None)]  # not even checked


def a_mistake_is_refused_with_a_reason_that_names_it():
    cases = [  # (the [hub] table, words the reason must hold)
        ({"prot": 1}, ["prot"]),  # a typo
        ({"server_away": "https://100.64.0.7:8080"}, ["server_away", "server_url"]),  # away, with no home
        ({"server_url": "https://lab.local:8080", "server_away": "https://lab.local:8080/"}, ["server_away", "same"]),
        ({"server_url": "https://lab.local:8080", "server_away": "http://100.64.0.7:8080"}, ["server_away", "https"]),
        ({"server_url": "https://lab.local:8080", "server_away": "http://localhost:9000"}, ["server_away", "https"]),  # no pin
        ({"server_url": "http://127.0.0.1:8080", "server_away": "http://localhost:8080"}, ["server_away", "https"]),
        ({"server_url": "https://lab.local:8080", "server_away": "https://me:pw@100.64.0.7:8080"}, ["server_away", "password"]),
        ({"server_url": "https://lab.local:8080", "server_away": "https://100.64.0.7:99999"}, ["server_away", "port"]),
        ({"port": 80}, ["port"]),
        ({"port": True}, ["port"]),
        ({"tokens": "none"}, ["tokens"]),
        ({"cooldown_s": 0}, ["cooldown_s"]),
        ({"tts": ["mac", "mac"]}, ["tts", "twice"]),
        ({"asr": ["wbridge"]}, ["asr", "wbridge"]),  # Wbridge answers the LLM only
        ({"ocr": ["server", "claude"]}, ["ocr", "claude"]),
        ({"wbridge_url": "http://example.com/route/v1"}, ["wbridge_url"]),
        ({"model_options": {"llm2": {}}}, ["model_options"]),
        ({"model_options": {"tts": {"server:x": {"thinking": True}}}}, ["thinking"]),  # a voice has no thinking
        ({"asr": ["server"]}, ["server_url"]),  # the model server used without its address
        ({"server_url": "http://10.0.0.5:8080"}, ["server_url", "https"]),  # it speaks https; plain http only here
        ({"server_url": "https://u:p@10.0.0.5:8080"}, ["server_url"]),
        ({"server_cert_sha256": "AB:CD"}, ["server_cert_sha256"]),  # its SHA-256 as 64 lower-case hex digits
        ({"server_cert_sha256": "A" * 64}, ["server_cert_sha256"]),
        ({"max_hops": 3}, ["max_hops"]),
    ]
    assert cases
    for table, words in cases:
        assert words, table  # each mistake names at least one word its reason must hold
        try:
            parse(table)
        except SettingsError as e:
            for w in words:
                assert w in str(e), (table, w, str(e))
            continue
        raise AssertionError(f"accepted: {table}")


the_example_reads_with_this_macs_models_first()
the_model_server_goes_by_the_name_it_gives_itself()
the_llm_is_wbridges_alone_and_an_older_file_that_set_up_its_own_still_loads_and_is_ignored()
a_mistake_is_refused_with_a_reason_that_names_it()
tokens_are_required_unless_the_owner_says_otherwise()
a_model_server_off_this_mac_is_https_and_one_here_may_be_plain_http()
print("hub settings checks: ok")
