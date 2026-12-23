"""Shared setup for the model server's supervisor checks (test_modelserver_supervisor.py, _watch.py, _cli.py):
stand-in engines (standin_engine.py) on free ports, a supervisor with a stand-in ledger (the GPU's free memory is
whatever the check sets), the same settings as a file, the command line, and small waits. Every supervisor made here is
in `made`, for each file to stop at its end whatever happens.
"""
import json, subprocess, sys, tempfile, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
import psutil
from waudio.modelserver import config
from waudio.modelserver.ledger import Ledger
from waudio.modelserver.supervisor import Supervisor
import waits  # WAUDIO_TEST_SLOW: a busy or slow machine's waits stretched

STANDIN = str(HERE / "standin_engine.py")
MARKER = {"LLAMA_MEDIA_MARKER": "<__media__>"}  # a dictation engine's env, as on the model server (config.py checks it)
SCRATCH = Path(tempfile.mkdtemp(prefix="modelserver-checks-"))
made = []  # every supervisor made here, stopped at the end whatever happens


from scratch import free_port  # noqa: E402  (a port of this file's own block in a run: scratch.py)


def http_engine(*flags, device="cpu", gpu_mib=0, autostart=True, start_timeout_s=3, **over):
    port = free_port()
    e = {"kind": "http", "cmd": [sys.executable, STANDIN, "--host", "127.0.0.1", "--port", str(port), *flags],
         "port": port, "device": device, "ram_mib": 10, "start_timeout_s": start_timeout_s, "health_timeout_s": 0.5,
         "stop_grace_s": 2, "autostart": autostart, **over}
    if gpu_mib:
        e["gpu_mib"] = gpu_mib
    return e


def setup(engines, gpu_free=8000, **server):
    """A supervisor over these engines, with a stand-in ledger; server: more [server] settings."""
    folder = SCRATCH / f"server-{len(made)}-{time.time_ns()}"  # each server's own: its status, lock, model list
    folder.mkdir()
    status = folder / "status.json"
    cfg = config.parse({"server": {"status_file": str(status), "check_every_s": 0.2, "health_failures": 2, **server},
                        "engines": engines})
    free = {"gpu": gpu_free}
    sup = Supervisor(cfg, ledger=Ledger(cfg, gpu_free=lambda card=0: free["gpu"], ram_free=lambda: 30000))
    made.append(sup)
    return cfg, sup, free, status


_cert = {}


def certificate(fresh=False):
    """A front door's own certificate, made once per run with openssl as the installer makes it: -> (cert path, key
    path, its SHA-256 as the hub pins it). fresh: another one, of its own (a second server's). A file that uses it
    says `# needs: openssl`."""
    if fresh or not _cert:
        import hashlib, ssl
        folder = SCRATCH / (f"tls-{time.time_ns()}" if fresh else "tls")
        folder.mkdir(exist_ok=True)
        crt, key = folder / "server.crt", folder / "server.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-days", "30", "-subj", "/CN=waudio-server", "-keyout", str(key), "-out", str(crt)],
                       check=True, capture_output=True, timeout=30)
        der = ssl.PEM_cert_to_DER_cert(crt.read_text())
        if fresh:
            return str(crt), str(key), hashlib.sha256(der).hexdigest()
        _cert.update(crt=str(crt), key=str(key), sha=hashlib.sha256(der).hexdigest())
    return _cert["crt"], _cert["key"], _cert["sha"]


def toml(engines, status):
    """The same settings as a file, for the command line."""
    lines = [f'[server]\nstatus_file = "{status}"\ncheck_every_s = 0.2\nhealth_failures = 2\n']
    for n, e in engines.items():
        cmd = ", ".join(json.dumps(c) for c in e["cmd"])
        lines.append(f'[engines.{n}]\nkind = "http"\ncmd = [{cmd}]\nport = {e["port"]}\ndevice = "cpu"\n'
                     f'ram_mib = 10\nstart_timeout_s = {e["start_timeout_s"]}\nhealth_timeout_s = 0.5\n'
                     f'autostart = {str(e["autostart"]).lower()}\n')
    path = SCRATCH / f"settings-{time.time_ns()}.toml"
    path.write_text("".join(lines))
    return path


def cli(*args, **kw):
    return subprocess.Popen([sys.executable, "-m", "waudio.modelserver", *args], cwd=ROOT / "backend",
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


def alive(p):
    try:
        return psutil.Process(p).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def wait_for(cond, within):
    """Poll cond() until it is true or `within` seconds have gone (stretched on a busy machine: waits.SLOW)."""
    end = time.monotonic() + within * waits.SLOW
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def timed(f):
    t = time.monotonic(); f(); print(f"{time.monotonic() - t:5.1f} s  {f.__name__}", flush=True)
