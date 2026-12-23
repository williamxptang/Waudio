#!/usr/bin/env python3
"""Who may call the hub (backend/waudio/hub/callers.py, server.py): a token is shown once and kept only as its hash, in
an owner-only file, and worth nothing once removed; reading aloud on this Mac and a plugin's actions (plugin:<id>) are granted only by
name; the app's own caller names (and grant.*) are kept for it; a day's cap holds against calls sent at once; a call without a token, or with one the hub doesn't know, is refused (unless the owner set tokens
to "local": then programs on this Mac need none); a caller uses only its services and LLM profiles, and its day's cap (counting its calls, not the refused ones or its
reads of the hub's lists); a caller removed or added from another process counts at once, and a damaged callers file
lets no one in;
a call naming another host, or made by a web page (an Origin), is refused; each caller's usage is counted apart, and
the call log never holds what was said, read or asked.

  python3 backend/tests/test_hub_callers.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: macos
import base64, json, os, stat, threading, time
from modelserver_kit import timed, wait_for
from hub_kit import MacStandin, ask, hub, log_lines, stop_all, wav_clip
from waudio.hub.callers import Callers
from waudio.hub.errors import HubError


def a_token_is_shown_once_and_kept_only_as_its_hash():
    h = hub(mac=MacStandin())
    token = h.callers.add("notes-app", services=["asr"])
    path = h.callers.path
    text = path.read_text()
    assert token.startswith("wh_") and token not in text and "notes-app" in text
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    again = Callers(path)  # read back from the file, as after a restart
    assert again.who(token).name == "notes-app" and again.who(token + "x") is None and again.who("") is None
    assert "token_sha256" not in json.dumps(again.list())


def a_removed_callers_token_is_worth_nothing():
    h = hub(mac=MacStandin())
    token = h.callers.add("notes-app")
    assert h.callers.remove("notes-app") and Callers(h.callers.path).who(token) is None


def reading_aloud_on_this_mac_is_granted_only_by_name():
    h = hub(mac=MacStandin())
    plain = h.callers.add("plain")
    assert "speak" not in h.callers.who(plain).services


def a_plugins_actions_are_a_service_given_by_name():
    h = hub(mac=MacStandin())
    cases = [  # (services, taken?)
        (["plugin:examples.hello-hub"], True),
        (["llm", "plugin:tests.standin"], True),
        (["plugin:"], False),
        (["plugin:Bad Name"], False),
        (["plugins"], False),
    ]
    assert cases
    for i, (services, taken) in enumerate(cases):
        try:
            token = h.callers.add(f"p{i}", services=services)
            assert taken and h.callers.who(token).services == services, services
        except HubError:
            assert not taken, services
    plain = h.callers.who(h.callers.add("plain"))
    assert not any(s.startswith("plugin:") for s in plain.services)  # never by default


def the_apps_own_caller_names_are_kept_for_it():
    h = hub(mac=MacStandin())
    cases = ["waudio", "this-mac", "plugin.sneaky", "grant.claude-code"]
    assert cases
    for name in cases:
        try:
            h.callers.add(name)
            raise AssertionError(f"took the app's own name {name}")
        except HubError:
            pass


class SlowEars(MacStandin):
    """This Mac's dictation taking half a second: calls overlap."""

    def transcribe(self, *a, **k):
        time.sleep(0.5)
        return super().transcribe(*a, **k)


def a_days_cap_is_a_whole_number_of_calls():
    h = hub(mac=MacStandin())
    cases = [-1, 1.5, "10", True]
    assert cases
    for cap in cases:
        try:
            h.callers.add(f"capped-{len(h.callers.list())}", daily_calls=cap)
            raise AssertionError(f"took a cap of {cap!r}")
        except HubError:
            pass


def a_days_cap_holds_against_calls_sent_at_once():
    h = hub(mac=SlowEars())
    capped = h.callers.add("capped", services=["asr"], daily_calls=2)
    audio = {"audio": base64.b64encode(wav_clip(0.5)).decode()}
    got = []
    threads = [threading.Thread(target=lambda: got.append(ask(h, "POST", "/v1/audio/transcriptions", audio, capped)
                                                           ["status"])) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(got) == [200, 200, 429, 429, 429], got


def a_call_needs_a_known_token_unless_the_owner_said_local():
    cases = [  # (tokens setting, Authorization header, status)
        ("required", None, 401),
        ("required", "Bearer wh_not-a-real-one", 401),
        ("required", "Basic abc", 401),
        ("local", None, 200),
        ("local", "Bearer wh_not-a-real-one", 401),  # a wrong token is still wrong
    ]
    assert cases
    for tokens, auth, status in cases:
        h = hub({"tokens": tokens}, mac=MacStandin())
        got = ask(h, "GET", "/v1/models", headers={"Authorization": auth} if auth else {})
        assert got["status"] == status, (tokens, auth, got["status"], got["body"][:200])


def a_caller_uses_only_its_services():
    h = hub(mac=MacStandin())
    asr_only = h.callers.add("asr-only", services=["asr"])
    got = ask(h, "POST", "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, asr_only)
    assert got["status"] == 403 and "tts" in json.loads(got["body"])["error"]["message"]
    assert ask(h, "POST", "/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(0.5)).decode()},
               asr_only)["status"] == 200


def a_caller_uses_only_its_llm_profiles():
    h = hub(mac=MacStandin(), llm=True)  # Wbridge's stand-in lists the profiles "fast" and "opus"
    small = h.callers.add("small", services=["llm"], profiles=["fast"])
    got = ask(h, "POST", "/v1/chat/completions", {"model": "opus", "messages": [{"role": "user", "content": "x"}]}, small)
    assert got["status"] == 403 and "opus" in json.loads(got["body"])["error"]["message"]
    assert not h.wbridge.seen or all(path != "/route/v1/chat/completions" for _, path, _, _ in h.wbridge.seen), "refused before Wbridge"
    ok = ask(h, "POST", "/v1/chat/completions", {"model": "fast", "messages": [{"role": "user", "content": "x"}]}, small)
    assert ok["status"] == 200, ok["body"][:200]
    models = json.loads(ask(h, "GET", "/v1/models", token=small)["body"])
    assert [m["id"] for m in models["data"]] == ["fast"], models["data"]  # only the profiles it may use


def a_callers_day_counts_its_calls_only():
    h = hub(mac=MacStandin(), llm=True)
    capped = h.callers.add("capped", services=["asr"], daily_calls=2)
    audio = {"audio": base64.b64encode(wav_clip(0.5)).decode()}
    assert ask(h, "POST", "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, capped)["status"] == 403  # refused
    for _ in range(3):
        assert ask(h, "GET", "/v1/models", token=capped)["status"] == 200  # reading the hub's lists
    assert [ask(h, "POST", "/v1/audio/transcriptions", audio, capped)["status"] for _ in range(2)] == [200, 200]
    over = ask(h, "POST", "/v1/audio/transcriptions", audio, capped)
    assert over["status"] == 429 and int(over["headers"]["retry-after"]) > 0, over


def a_caller_removed_or_added_elsewhere_counts_at_once():
    h = hub(mac=MacStandin(), llm=True)
    token = h.callers.add("leaving")
    assert ask(h, "GET", "/v1/models", token=token)["status"] == 200
    other = Callers(h.callers.path)  # the command line's own copy (another process)
    assert other.remove("leaving")
    fresh = other.add("arriving")
    assert ask(h, "GET", "/v1/models", token=token)["status"] == 401, "a removed caller's token is refused at once"
    assert ask(h, "GET", "/v1/models", token=fresh)["status"] == 200, "a new caller is let in at once"


def a_damaged_callers_file_lets_no_one_in():
    h = hub(mac=MacStandin(), llm=True)
    token = h.callers.add("someone")
    h.callers.path.write_text("{not json")
    assert ask(h, "GET", "/v1/models", token=token)["status"] == 401
    assert "can't be read" in h.callers.problem


def another_host_or_a_web_page_is_refused():
    h = hub({"tokens": "local"}, mac=MacStandin(), llm=True)
    cases = [  # (headers, status)
        ({"Host": "evil.example"}, 403),
        ({"Host": f"127.0.0.1:{h.port}", "Origin": "https://evil.example"}, 403),
        ({"Host": f"localhost:{h.port}"}, 200),
    ]
    assert cases
    for headers, status in cases:
        assert ask(h, "GET", "/v1/models", headers=headers)["status"] == status, headers


def usage_is_counted_per_caller_and_the_log_holds_no_content():
    h = hub(mac=MacStandin())
    a, b = h.callers.add("app-a"), h.callers.add("app-b")
    secret_words = "the password is swordfish"
    ask(h, "POST", "/v1/audio/speech", {"input": secret_words, "voice": "rose"}, a)
    ask(h, "POST", "/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(2.0)).decode()}, b)
    ask(h, "POST", "/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(2.0)).decode()}, b)
    assert wait_for(lambda: len(log_lines(h)) == 3, within=2)
    day = h.usage.summary()[h.usage.today()]
    assert day["app-a"]["calls"] == 1 and day["app-a"]["chars"] == len(secret_words), day
    assert day["app-b"]["calls"] == 2 and day["app-b"]["audio_s"] == 4.0, day
    text = h.usage.log_path.read_text()
    assert "swordfish" not in text and "hello from this mac" not in text, "content never in the log"
    assert [l["caller"] for l in log_lines(h)] == ["app-a", "app-b", "app-b"]


try:
    timed(a_token_is_shown_once_and_kept_only_as_its_hash)
    timed(a_removed_callers_token_is_worth_nothing)
    timed(reading_aloud_on_this_mac_is_granted_only_by_name)
    timed(the_apps_own_caller_names_are_kept_for_it)
    timed(a_plugins_actions_are_a_service_given_by_name)
    timed(a_days_cap_holds_against_calls_sent_at_once)
    timed(a_days_cap_is_a_whole_number_of_calls)
    timed(a_call_needs_a_known_token_unless_the_owner_said_local)
    timed(a_caller_uses_only_its_services)
    timed(a_caller_uses_only_its_llm_profiles)
    timed(a_callers_day_counts_its_calls_only)
    timed(a_caller_removed_or_added_elsewhere_counts_at_once)
    timed(a_damaged_callers_file_lets_no_one_in)
    timed(another_host_or_a_web_page_is_refused)
    timed(usage_is_counted_per_caller_and_the_log_holds_no_content)
finally:
    stop_all()
print("hub caller checks: ok")
