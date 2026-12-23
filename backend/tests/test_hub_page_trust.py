#!/usr/bin/env python3
"""Trusting the model server on the Hub page (frontend/js/panes/hub/server.js), in headless Chrome against a scratch app
(hub_pages_kit.py) and a stand-in model server in https with its own certificate (hub_kit.py): its first test shows
the certificate's fingerprint (the one it serves) with "Trust this server"; a trust the hub refuses says why and leaves
the button there to press again; a trust saves the address with its certificate.
# needs: node, chrome, macos, openssl

  python3 backend/tests/test_hub_page_trust.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed
from hub_pages_kit import a, close, config, drive
from hub_kit import server


def the_owner_trusts_the_certificate_the_server_shows():
    was = {k: (config.load().get("hub") or {}).get(k, "") for k in ("server_url", "server_cert_sha256")}
    s = server(https=True)
    url = f"https://127.0.0.1:{s['relay'].port}"
    try:
        seen = drive("trust", args=[url])
        assert seen["fingerprint"] == ":".join(s["sha"][i:i + 2] for i in range(0, 64, 2)).upper(), seen["fingerprint"]
        assert seen["refused"] and seen["enabledAfter"] is True, seen  # said why, and the button can be pressed again
        assert seen["trusted"], seen
        hub = config.load()["hub"]
        assert (hub["server_url"], hub["server_cert_sha256"]) == (url, s["sha"]), hub
    finally:
        for k, v in was.items():
            config.set_value("hub", k, v)


try:
    timed(the_owner_trusts_the_certificate_the_server_shows)
finally:
    close()
print("hub page trust checks: ok")
