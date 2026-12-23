"""The model server's https: its own certificate (made by the installer beside its settings), and the front door's
answer over it from this machine. Standard library only: the installer checks the certificate with it before a
release's packages are in.

  tls_context(cfg)      the front door's TLS context, None for plain http (this machine only, no certificate made)
  fingerprint(cert)     a certificate file's SHA-256, as the installer says it and the Hub page shows it
  answers(cfg)          the front door's own /status over https, its certificate checked against the file's
"""
import hashlib, http.client, json, ssl
from pathlib import Path


class FrontDoorError(OSError):
    """The front door can't listen (its port taken, its address wrong, no certificate for https)."""


LOOPBACK = ("127.0.0.1", "::1", "localhost")


def tls_context(cfg):
    """The front door's https: its own certificate and key, or None for plain http (only on this machine: listen on
    127.0.0.1, ::1 or localhost, with no certificate made). Off this machine there is no plain http: FrontDoorError."""
    host = cfg.listen.rpartition(":")[0].strip("[]")
    have = [Path(cfg.tls_cert).is_file(), Path(cfg.tls_key).is_file()]
    if not any(have) and host in LOOPBACK:
        return None
    if not all(have):
        raise FrontDoorError(f"the front door on {cfg.listen} speaks https only, and its certificate isn't there "
                             f"({cfg.tls_cert} and {cfg.tls_key}): the installer makes them")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(cfg.tls_cert, cfg.tls_key)
    except (OSError, ssl.SSLError) as e:
        raise FrontDoorError(f"the front door's certificate can't be read ({cfg.tls_cert}): {e}") from None
    return ctx


def fingerprint(cert):
    """The SHA-256 of a PEM certificate file's first certificate (the server's own, ahead of any chain; lines before it,
    as `openssl pkcs12` writes, skipped), in colon pairs (AB:CD:…), as the installer says it. ValueError: none in it."""
    text = Path(cert).read_text(errors="replace")
    start = text.find(ssl.PEM_HEADER)
    end = text.find(ssl.PEM_FOOTER, start)  # (its own end: a stray one before it is no matter)
    if start < 0 or end < start:
        raise ValueError(f"no certificate in {cert}")
    der = ssl.PEM_cert_to_DER_cert(text[start:end + len(ssl.PEM_FOOTER)] + "\n")
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def answers(cfg, timeout=5):
    """The front door's own /status over https from this machine, its certificate checked against the one in its
    settings before anything is sent: -> the status (a dict); OSError if it doesn't answer, or shows another one."""
    host, _, port = cfg.listen.rpartition(":")
    host = host.strip("[]")
    host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host  # listening everywhere: ask it here
    try:  # (a file OpenSSL reads that has no plain CERTIFICATE block: x509 -trustout's TRUSTED CERTIFICATE)
        want = fingerprint(cfg.tls_cert).replace(":", "").lower()
    except ValueError as e:
        raise OSError(f"its certificate: {e}") from None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # its own certificate, checked by its fingerprint below
    conn = http.client.HTTPSConnection(host, int(port), timeout=timeout, context=ctx)
    try:
        conn.connect()
        seen = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        if seen != want:
            raise OSError("its front door shows another certificate than the one in its settings")
        conn.request("GET", "/status")
        r = conn.getresponse()
        if r.status != 200:
            raise OSError(f"its front door answered {r.status}")
        return json.loads(r.read())
    except (ssl.SSLError, http.client.HTTPException, ValueError) as e:
        raise OSError(f"its front door over https: {type(e).__name__}: {e}") from None
    finally:
        conn.close()
