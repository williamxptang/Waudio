#!/usr/bin/env python3
"""The settings server starts at once and answers, even on a Mac whose name lookup never returns
(slow or missing DNS): it serves 127.0.0.1 only and needs no host name. And every server the app runs answers a burst
of callers that came while it was busy (a settings page asks for its ~25 files at once: with Python's queue of 5, a busy
app had the rest reset, a script of the page never loaded, and the page stayed on "Connecting…").

  python3 backend/tests/test_server_start.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import socket, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.server.server import LocalServer, Server
from waudio.hub import server as hub_server
from waudio.modelserver import front
from waudio.plugins import fakehost

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # never through a proxy


def no_name_lookup(*a, **kw):
    raise AssertionError("the server asked for the host name")


def the_server_starts_without_a_name_lookup():
    real, socket.getfqdn = socket.getfqdn, no_name_lookup  # stands in for DNS that never answers
    try:
        t = time.monotonic()
        s = Server(api=None)
        started = time.monotonic() - t
    finally:
        socket.getfqdn = real
    try:
        assert started < 2, started
        with LOCAL(f"http://127.0.0.1:{s.port}/", timeout=5) as r:
            assert r.status == 200, r.status
    finally:
        s.stop()



class Answer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


BURST = 40  # callers at once: more than the 5 a server queues by default


def answered(server_class):
    """How many of a burst of callers a server of this class answers when it takes none for half a second (busy)."""
    server = server_class(("127.0.0.1", 0), Answer)
    said = []

    def ask():
        try:
            with socket.create_connection(server.server_address[:2], timeout=10) as c:
                c.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
                said.append(b" 200 " in c.recv(100))
        except OSError:  # reset, or the pipe broken: not answered
            said.append(False)

    callers = [threading.Thread(target=ask) for _ in range(BURST)]
    try:
        for c in callers:
            c.start()
        time.sleep(0.5)  # busy: no caller taken yet
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for c in callers:
            c.join(15)
        return said.count(True)
    finally:
        server.shutdown()
        server.server_close()


def every_server_answers_a_burst_that_came_while_it_was_busy():
    servers = [("settings", LocalServer), ("hub", hub_server._Server), ("front door", front._Server),
               ("plugin fake host", fakehost.Server)]  # (what it is, its class)
    assert servers
    for what, server_class in servers:
        got = answered(server_class)
        assert got == BURST, (what, got)


the_server_starts_without_a_name_lookup()
every_server_answers_a_burst_that_came_while_it_was_busy()
print("server start checks: ok")
