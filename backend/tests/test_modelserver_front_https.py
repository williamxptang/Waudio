#!/usr/bin/env python3
"""The model server's front door in https (backend/waudio/modelserver/front.py), with its own certificate and a stand-in
LLM behind it (front_kit.py): it answers in https with that certificate, and says so in its status; a caller in plain
http gets no answer and is one quiet log line, and the door goes on answering; off this machine it won't start without
its certificate (nor with half of it), before it listens at all; a caller that hangs up over https still ends the
engine's call; callers that never send a handshake hold up no one else.
# needs: openssl

  python3 backend/tests/test_modelserver_front_https.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import hashlib, http.client, io, json, logging, socket, ssl, subprocess, sys, time
import waits
from modelserver_kit import SCRATCH, certificate, free_port, http_engine, setup, timed, wait_for
from front_kit import close_doors, door, records, next_call_sent_early, calls_reached
from waudio.modelserver.front import FrontDoor, FrontDoorError


def untrusting():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


def https_call(port, method, path, body=None):
    """-> (status, body, the SHA-256 of the certificate the door showed)."""
    c = http.client.HTTPSConnection("127.0.0.1", port, timeout=20, context=untrusting())
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
              headers={"Content-Type": "application/json"})
    seen = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
    r = c.getresponse()
    out = (r.status, r.read(), seen)
    c.close()
    return out


def the_front_door_answers_in_https_with_its_own_certificate():
    crt, key, sha = certificate()
    d = door(tls_cert=crt, tls_key=key)
    status, body, seen = https_call(d["port"], "GET", "/status")
    assert status == 200 and seen == sha, (status, seen, sha)
    assert json.loads(body)["front"]["https"] is True, "its status says it speaks https"
    status, body, _ = https_call(d["port"], "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]})
    assert status == 200 and b"choices" in body, body[:200]


def a_caller_in_plain_http_gets_nothing_and_is_one_quiet_line():
    crt, key, _ = certificate()
    d = door(tls_cert=crt, tls_key=key)
    said = []
    catch = logging.Handler()
    catch.emit = lambda record: said.append(record.getMessage())
    log = logging.getLogger("waudio.modelserver")
    level = log.level
    log.setLevel(logging.INFO)  # as the server runs (its own logging is at INFO)
    log.addHandler(catch)
    printed, kept = io.StringIO(), sys.stderr
    sys.stderr = printed  # a traceback would be printed here (socketserver's own handle_error)
    try:
        with socket.create_connection(("127.0.0.1", d["port"]), timeout=5) as s:
            s.sendall(b"GET /status HTTP/1.1\r\nHost: x\r\n\r\n")
            try:
                got = s.recv(4096)
            except (ConnectionResetError, TimeoutError):
                got = b""
        assert not got.startswith(b"HTTP/"), got[:80]  # no answer in plain http
        assert wait_for(lambda: [m for m in said if "127.0.0.1" in m], within=5), said  # a line naming the caller
        assert https_call(d["port"], "GET", "/status")[0] == 200  # the door went on, and had its say about that caller
        assert len([m for m in said if "127.0.0.1" in m]) == 1 and not [m for m in said if "Traceback" in m], said  # one, quiet
    finally:
        sys.stderr = kept
        log.removeHandler(catch)
        log.setLevel(level)
    assert "Traceback" not in printed.getvalue(), printed.getvalue()
    assert https_call(d["port"], "GET", "/status")[0] == 200, "the door goes on answering"


def off_this_machine_it_wont_start_without_its_certificate():
    crt, key, _ = certificate()
    cases = [  # (listen, cert, key): never a front door
        ("0.0.0.0", str(SCRATCH / "none.crt"), str(SCRATCH / "none.key")),  # off this machine, no certificate made
        ("0.0.0.0", crt, str(SCRATCH / "none.key")),  # half of it
        ("127.0.0.1", crt, str(SCRATCH / "none.key")),  # half of it, on this machine too
    ]
    assert cases
    for host, c, k in cases:
        port = free_port()
        cfg, sup, free, status = setup({"llm": http_engine(role="llm", autostart=False)}, listen=f"{host}:{port}",
                                       tls_cert=c, tls_key=k)
        try:
            FrontDoor(sup)
            raise AssertionError(f"a front door on {host} started without its whole certificate")
        except FrontDoorError as e:
            assert "certificate" in str(e), e
        with socket.socket() as s:  # it never listened: the port is still free
            s.bind(("127.0.0.1", port))


def a_caller_that_hangs_up_over_https_ends_the_engines_call():
    crt, key, _ = certificate()
    d = door("--stream-n", "40", "--stream-gap", "0.1", "--answer-s", "5", tls_cert=crt, tls_key=key)
    cases = [True, False]  # streamed or not
    assert cases
    for streamed in cases:
        before = len([r for r in records(d) if r.get("event") == "caller gone"])
        reached = calls_reached(d)
        s = untrusting().wrap_socket(socket.create_connection(("127.0.0.1", d["port"])))
        body = json.dumps({"messages": [{"role": "user", "content": "a long one"}], "stream": streamed}).encode()
        s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                  b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        assert wait_for(lambda: calls_reached(d) > reached, within=5), "the call reached the engine"
        s.close()  # the caller hangs up
        assert wait_for(lambda: len([r for r in records(d) if r.get("event") == "caller gone"]) > before, within=3), \
            (streamed, records(d)[-3:])



def a_caller_that_never_sends_its_handshake_holds_up_no_one_else():
    """Callers that connect and send nothing (no TLS handshake) don't hold the door: each handshake is its caller's own
    (never on the thread that takes new callers), so another caller is answered meanwhile."""
    crt, key, _ = certificate()
    d = door(tls_cert=crt, tls_key=key)
    silent = [socket.create_connection(("127.0.0.1", d["port"])) for _ in range(3)]
    try:
        status, _, _ = https_call(d["port"], "GET", "/status")  # (held up by them, it would time out instead)
        assert status == 200, status
    finally:
        for s in silent:
            s.close()


def ready_means_the_front_door_answers_in_https_with_its_own_certificate():
    """`modelserver wait` (the deploy's and installer's check) says ready only once the front door answers in https,
    showing the certificate its settings name (lines before it, as `openssl pkcs12` writes, are no matter); a door
    showing another one is not ready, and a settings file naming no certificate is not ready, never a crash."""
    import contextlib, copy, io
    from waudio.modelserver.__main__ import wait
    crt, key, _ = certificate()
    d = door(tls_cert=crt, tls_key=key)
    other = SCRATCH / f"other-{time.time_ns()}"
    other.mkdir()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                    "-subj", "/CN=other", "-keyout", str(other / "k"), "-out", str(other / "c")], check=True, capture_output=True, timeout=30)
    (other / "bagged").write_text("Bag Attributes\n    localKeyID: 01\n" + open(crt).read())
    (other / "none").write_text("not a certificate\n")
    (other / "chain").write_text(open(crt).read() + (other / "c").read_text())  # its own first, then another
    subprocess.run(["openssl", "x509", "-in", crt, "-trustout", "-out", str(other / "trusted")], check=True, capture_output=True, timeout=30)
    cases = [((crt, key), 0, ""), ((str(other / "bagged"), key), 0, ""),  # (the pair its settings name, wait's exit, why)
             ((str(other / "chain"), key), 0, ""),  # a chain: by its first certificate, the server's own
             ((str(other / "c"), str(other / "k")), 1, "another certificate"), ((str(other / "none"), key), 1, "can't be read"),
             ((str(other / "trusted"), key), 1, "no certificate in")]  # (OpenSSL reads it; no plain block: not ready, said)
    assert cases
    for named, code, why in cases:
        cfg = copy.copy(d["sup"].cfg)
        cfg.tls_cert, cfg.tls_key = named
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
            got = wait(cfg, 3 * waits.SLOW)
        assert got == code, (named, got, said.getvalue())
        assert why in said.getvalue(), (named, said.getvalue())  # (a crash would raise out of wait: no row reaches here)


def a_caller_that_sends_its_next_call_early_is_not_taken_for_gone_over_https():
    """Its next call arriving while the first still streams is more from the caller, not a hang-up: the first answer
    streams to its end and the engine's call is never cut."""
    crt, key, _ = certificate()
    d = door("--stream-n", "10", "--stream-gap", "0.1", tls_cert=crt, tls_key=key)
    before = len([r for r in records(d) if r.get("event") == "caller gone"])
    got, ended = next_call_sent_early(lambda port: untrusting().wrap_socket(socket.create_connection(("127.0.0.1", port))), d["port"])
    assert ended, got[-200:]
    assert len([r for r in records(d) if r.get("event") == "caller gone"]) == before, "never taken for a hang-up"

try:
    timed(the_front_door_answers_in_https_with_its_own_certificate)
    timed(a_caller_in_plain_http_gets_nothing_and_is_one_quiet_line)
    timed(off_this_machine_it_wont_start_without_its_certificate)
    timed(a_caller_that_hangs_up_over_https_ends_the_engines_call)
    timed(a_caller_that_never_sends_its_handshake_holds_up_no_one_else)
    timed(a_caller_that_sends_its_next_call_early_is_not_taken_for_gone_over_https)
    timed(ready_means_the_front_door_answers_in_https_with_its_own_certificate)
finally:
    close_doors()
print("front door https checks: ok")
