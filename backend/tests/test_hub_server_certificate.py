#!/usr/bin/env python3
"""The hub and the model server's own certificate (backend/waudio/hub/backends.py _Pinned, server/hub_api.py), with a
stand-in model server in https (hub_kit.py): with its certificate trusted, calls go through; not trusted yet, or a
certificate that isn't the trusted one, and nothing at all reaches it (its front door logs no call) and the owner is
told; the Hub page's test shows a new server's fingerprint and sends nothing, and only the fingerprint the server shows
now can be trusted, which saves the address with it.
# needs: openssl, macos

  python3 backend/tests/test_hub_server_certificate.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json
from types import SimpleNamespace
from modelserver_kit import timed, wait_for
from hub_kit import ask, hub, log_lines, server, stop_all
from waudio.server.api import Api
from waudio.hub import backends as B


def owner(h):
    """What the owner's Hub page reads: each backend's health and what needs them (the hub's own watcher keeps both)."""
    return Api(SimpleNamespace(hub=h, plugins=None, cfg={"hub": {}, "plugins": {}})).call("GET", "hub", {})[1]

SPEAK = {"input": "Hi.", "voice": "rose"}  # a call the model server answers (read-aloud)


def calls(p):
    return [json.loads(l) for l in p["calls"].read_text().splitlines() if l.strip()] if p["calls"].exists() else []


def a_trusted_model_server_answers_in_https():
    p = server(https=True)
    h = hub({"tts": ["server"], "server_cert_sha256": p["sha"]}, server_port=p["relay"].port, server_https=True)
    got = ask(h, "POST", "/v1/audio/speech", SPEAK, h.callers.add("tester"))
    assert got["status"] == 200, got["body"][:300]
    assert wait_for(lambda: log_lines(h), within=2) and log_lines(h)[-1]["backend"] == "server", log_lines(h)[-1:]
    assert wait_for(lambda: owner(h)["backends"]["server"]["state"] == "ready", within=5), owner(h)["backends"]
    import socket
    from waudio.hub.settings import server_label
    mine = server_label("", socket.gethostname())  # its own name, from its real status: the pages show it by that
    assert mine != "Model server" and owner(h)["settings"]["server_name"] == mine, owner(h)["settings"]["server_name"]
    assert calls(p), "its front door logs each call that reaches it (so an empty log means nothing did)"


def a_server_that_isnt_trusted_is_sent_nothing():
    """Not trusted yet: nothing at all goes to it, not even a handshake. Another certificate: no call goes to it. Either
    way the hub's own watcher tells the owner (before any call), and a call is refused saying it is about trust."""
    cases = [("", True), ("0" * 64, False)]  # (the pin the hub has: none yet, or not the server's; no bytes at all?)
    assert cases
    for pin, silent in cases:
        p = server(https=True)  # each its own: no other hub's checks on it
        h = hub({"tts": ["server"], "server_cert_sha256": pin}, server_port=p["relay"].port, server_https=True)
        said = wait_for(lambda: [i for i in owner(h)["attention"] if "trust" in i["what"]], within=5)
        assert said, (pin, owner(h)["attention"])  # told by its watcher, before any call
        before, llm_before = len(calls(p)), p["record"].read_text()
        got = ask(h, "POST", "/v1/audio/speech", SPEAK, h.callers.add("tester"))
        assert got["status"] != 200 and "trust" in got["body"].decode(), (pin, got["status"], got["body"][:300])
        assert len(calls(p)) == before and p["record"].read_text() == llm_before, (pin, "a call reached the server")
        if silent:
            assert not p["relay"].sent, (pin, "not even a handshake went to a server not trusted yet")


def away_from_home_the_same_server_is_reached_at_its_other_address():
    """[hub] server_away: used only while home can't be reached, and only with the trusted certificate: a home address
    showing another certificate is passed over (sent nothing) for the trusted server away; an away address showing
    another certificate is sent nothing, and the call is refused saying it is about trust."""
    from modelserver_kit import free_port
    ours, other = server(https=True), server(https=True, own_cert=True)  # the trusted one; one with a certificate of its own
    assert other["sha"] != ours["sha"]
    shut = free_port()  # nothing listens here: home off the network
    cases = [  # (home, away, answered, the server reached)
        (f"https://127.0.0.1:{shut}", f"https://localhost:{ours['relay'].port}", True, "away"),
        (f"https://127.0.0.1:{other['relay'].port}", f"https://localhost:{ours['relay'].port}", True, "away"),
        (f"https://127.0.0.1:{ours['relay'].port}", f"https://localhost:{other['relay'].port}", True, "home"),
        (f"https://127.0.0.1:{shut}", f"https://localhost:{other['relay'].port}", False, None),
    ]
    assert cases
    for home, away, answered, at in cases:
        before_ours, before_other = len(calls(ours)), len(calls(other))
        h = hub({"tts": ["server"], "server_cert_sha256": ours["sha"], "server_url": home, "server_away": away})
        got = ask(h, "POST", "/v1/audio/speech", SPEAK, h.callers.add("tester"))
        assert len(calls(other)) == before_other, (home, away, "a server with another certificate was sent a call", calls(other)[before_other:])
        if answered:
            assert got["status"] == 200 and len(calls(ours)) > before_ours, (home, away, got["status"], got["body"][:200])
            assert wait_for(lambda: owner(h)["server_at"] == at, within=8), (home, away, owner(h)["server_at"])
        else:
            assert got["status"] != 200 and "trust" in got["body"].decode(), (home, away, got["status"], got["body"][:300])
    # the owner's own calls too: home on this Mac in plain http (off), away in https with another certificate: refused
    from waudio.server.api import Api
    before_other = len(calls(other))
    h = hub({"tts": ["server"], "server_cert_sha256": ours["sha"], "server_url": f"http://127.0.0.1:{shut}",
             "server_away": f"https://localhost:{other['relay'].port}"})
    code, out = Api(SimpleNamespace(hub=h, plugins=None, cfg={"hub": {}, "plugins": {}})).call("GET", "server", {})
    assert code != 200 and "trust" in json.dumps(out) and len(calls(other)) == before_other, (code, out)


def the_owner_trusts_only_the_fingerprint_the_server_shows():
    p = server(https=True)
    url = f"https://127.0.0.1:{p['relay'].port}"
    cfg = {"hub": {}, "plugins": {}}
    api = Api(SimpleNamespace(hub=None, plugins=None, cfg=cfg, snapshot=lambda: {},
                              set_option=lambda section, key, value: cfg[section].__setitem__(key, value)))
    before = len(calls(p))
    code, first = api.call("POST", "hub/test", {"url": url})
    assert code == 200 and first["untrusted"] and first["fingerprint"] == p["sha"] and not first["ok"], first
    assert len(calls(p)) == before, "a test of a server not trusted yet sends it nothing"
    cases = [("0" * 64, 400), (p["sha"].upper(), 200)]  # not the one it shows; the one it shows (any case)
    assert cases
    for fingerprint, want in cases:
        code, out = api.call("POST", "hub/server-trust", {"url": url, "fingerprint": fingerprint})
        assert code == want, (fingerprint, code, out)
        if want != 200:
            assert cfg["hub"] == {}, "nothing saved"
    assert cfg["hub"] == {"server_cert_sha256": p["sha"], "server_url": url}, cfg
    code, then = api.call("POST", "hub/test", {"url": url})
    assert code == 200 and then["ok"] and "answered" in then["message"], then
    code, out = api.call("POST", "hub/test", {"url": "http://10.0.0.5:8080"})
    assert code == 400 and "https" in out["error"], out  # off this Mac, never plain http


# own test: counts the relay's accepted connections over several calls (keep-alive), not the https answer
def calls_to_the_model_server_go_over_one_connection_kept_open():
    """Away from home every new connection costs seconds (a Tailscale relay: about 2 s to connect and shake hands), so
    a call answered to its end leaves its connection open and the next call uses it; one closed at the server's end
    meanwhile (or broken by the network) is never a failed call, and the call still reaches the server once."""
    p = server(https=True)
    h = hub({"tts": ["server"], "server_cert_sha256": p["sha"]}, server_port=p["relay"].port, server_https=True)
    token = h.callers.add("tester")
    assert ask(h, "POST", "/v1/audio/speech", SPEAK, token)["status"] == 200
    before = p["relay"].accepted
    for _ in range(5):
        got = ask(h, "POST", "/v1/audio/speech", SPEAK, token)
        assert got["status"] == 200, got["body"][:300]
    assert p["relay"].accepted - before <= 1, ("each call opened its own connection", p["relay"].accepted - before)
    p["relay"].cut()  # closed while kept
    wait_for(lambda: False, within=0.2)
    n = len(calls(p))
    got = ask(h, "POST", "/v1/audio/speech", SPEAK, token)
    assert got["status"] == 200, (got["status"], got["body"][:300])
    assert wait_for(lambda: len(calls(p)) == n + 1, within=3) and len(calls(p)) == n + 1, len(calls(p)) - n


def a_call_cut_off_while_the_server_works_on_it_is_never_sent_again():
    """The call went out on a kept connection and the server took it; then the connection broke before any answer (a
    relay dropping, a server restarting). It may be running there: it fails, and is never sent a second time (twice
    the speech or the chat, a provider paid twice)."""
    import socket, threading
    got = []
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                c, _ = listener.accept()
            except OSError:
                return
            buf = b""
            while True:
                while b"\r\n\r\n" not in buf:
                    data = c.recv(65536)
                    if not data:
                        break
                    buf += data
                if b"\r\n\r\n" not in buf:
                    c.close(); break
                head, buf = buf.split(b"\r\n\r\n", 1)
                size = int(next((l.split(b":")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")), 0))
                while len(buf) < size:
                    buf += c.recv(65536)
                buf = buf[size:]
                got.append(head.split(b" ")[1])
                if len(got) == 1:
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                else:  # took the call, then the connection broke before any answer
                    c.close(); break
    threading.Thread(target=serve, daemon=True).start()
    try:
        http = B._Http(f"http://127.0.0.1:{listener.getsockname()[1]}", 5)
        conn, r = http.open("POST", "/one", b"{}")
        r.read(); B._Http.close(conn, r)
        try:
            http.open("POST", "/two", b"{}")
            raise AssertionError("a call cut off before its answer came back as answered")
        except B.HubError:
            pass
        wait_for(lambda: False, within=0.3)
        assert got == [b"/one", b"/two"], got
    finally:
        listener.close()


def a_kept_connection_is_not_used_after_the_mac_slept_or_a_failure():
    """Kept only within IDLE_S by the wall clock (the clock that goes on while the Mac sleeps, after which the way may be
    gone without a word), and only after a 200 answer (a failure may have left the call's body unread at the server)."""
    p = server(https=True)
    http = B._Http(f"https://127.0.0.1:{p['relay'].port}", 10, pin=p["sha"])

    def status(path="/status"):
        conn, r = http.open("GET", path)
        r.read(); B._Http.close(conn, r)
        return r.status
    assert status() == 200
    before = p["relay"].accepted
    real = B.time.time
    B.time.time = lambda: real() + B.IDLE_S + 1  # (the Mac slept)
    try:
        assert status() == 200
    finally:
        B.time.time = real
    assert p["relay"].accepted == before + 1, "a connection kept from before the sleep was used"
    assert status("/nowhere") != 200
    before = p["relay"].accepted
    assert status() == 200 and p["relay"].accepted == before + 1, "a connection kept after a failure answer was used"


# own test: a half-read answer must close its connection: the relay's accept count after the next call
def an_answer_not_read_to_its_end_closes_its_connection():
    p = server(https=True)
    http = B._Http(f"https://127.0.0.1:{p['relay'].port}", 10, pin=p["sha"])
    conn, r = http.open("GET", "/status")
    r.read(5)  # the caller stopped part-way: what is left would be read as the next call's answer
    B._Http.close(conn, r)
    before = p["relay"].accepted
    conn, r = http.open("GET", "/status")
    assert r.status == 200 and json.loads(r.read())["server"], "the next call read the last one's leftovers"
    B._Http.close(conn, r)
    assert p["relay"].accepted == before + 1, "a connection with an answer half read was used again"


def away_from_home_the_home_name_is_given_up_on_quickly():
    """A .local name can't be looked up away from home, and the system takes 5 s to say so (no connect timeout covers
    a lookup): the home address is given up on within LOOKUP_S and the server reached away. (A lookup is the
    network's: here a stand-in that hangs for 6 s.)"""
    import time as clock
    p = server(https=True)
    real = B.socket.getaddrinfo

    def lookup(host, *a, **k):
        if host == "home-server.local":
            clock.sleep(6)
            raise B.socket.gaierror(8, "nodename nor servname provided, or not known")
        return real(host, *a, **k)
    B.socket.getaddrinfo = lookup
    try:
        http = B._Http("https://home-server.local:8080", 10, pin=p["sha"], also=[f"https://127.0.0.1:{p['relay'].port}"])
        t = clock.monotonic()
        conn, r = http.open("GET", "/status", home_first=True)
        took = clock.monotonic() - t
        r.read(); B._Http.close(conn, r)
    finally:
        B.socket.getaddrinfo = real
    assert r.status == 200 and http.where() == "away", http.where()
    assert took < B.LOOKUP_S + 1.5, f"waited {took:.1f}s on the home name"


def a_slow_way_to_the_server_away_is_waited_for():
    """Home is off; the way away is slow to set up (a Tailscale relay just woken: seconds to connect): it is the last
    address left, so it gets the call's whole time, not the few seconds an address with another after it gets."""
    from hub_kit import Relay
    from modelserver_kit import free_port
    p = server(https=True)
    slow = Relay(p["relay"].port, slow=B.CONNECT_S + 1)
    try:
        http = B._Http(f"https://127.0.0.1:{free_port()}", 15, pin=p["sha"], also=[f"https://127.0.0.1:{slow.port}"])
        conn, r = http.open("GET", "/status", timeout=15, home_first=True)
        assert r.status == 200 and http.where() == "away"
        r.read(); B._Http.close(conn, r)
    finally:
        slow.close()


try:
    timed(a_trusted_model_server_answers_in_https)
    timed(a_server_that_isnt_trusted_is_sent_nothing)
    timed(the_owner_trusts_only_the_fingerprint_the_server_shows)
    timed(away_from_home_the_same_server_is_reached_at_its_other_address)
    timed(calls_to_the_model_server_go_over_one_connection_kept_open)
    timed(an_answer_not_read_to_its_end_closes_its_connection)
    timed(a_call_cut_off_while_the_server_works_on_it_is_never_sent_again)
    timed(a_kept_connection_is_not_used_after_the_mac_slept_or_a_failure)
    timed(away_from_home_the_home_name_is_given_up_on_quickly)
    timed(a_slow_way_to_the_server_away_is_waited_for)
finally:
    stop_all()
print("hub server certificate checks: ok")
