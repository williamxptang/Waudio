"""The model server's contract with its callers (contract.json beside this file; described in packaging/linux/CONTRACT.md):
the paths it serves, the headers and values it reads and says, and the services planned next. Its names are fixed
strings, not built from the app's name: a rename must change none of them. The server reads them from here (server
split phase 4; test_modelserver_contract.py renames a copy of the server and checks it). GET /v1/contract answers which
of its services this server offers now (answer()).
"""
import json
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("contract.json")
PATH = "/v1/contract"  # where the server answers it (in contract.json too: checked by test_modelserver_contract.py)


@lru_cache(maxsize=1)
def load():
    """The contract as data (read once)."""
    return json.loads(FILE.read_text(encoding="utf-8"))


def header(key):
    """A header's fixed name: header("wait") -> the wait header."""
    return load()["headers"][key]["name"]


def service(name):
    """One service's entry, by its name."""
    for s in load()["services"]:
        if s["name"] == name:
            return s
    raise KeyError(name)


def answer(roles, server, server_version):
    """GET /v1/contract's answer: the contract's version, this server's name and version, and each service as live
    (served here now), off (served by this kind of server, but no engine here has its role) or planned (not yet).
    roles: the roles this server's engines have."""
    out = {}
    for s in load()["services"]:
        if s["status"] == "planned":
            out[s["name"]] = "planned"
        elif s.get("role") in (None, "control") or s["role"] in roles:
            out[s["name"]] = "live"
        else:
            out[s["name"]] = "off"
    return {"version": load()["contract"], "server": server, "server_version": server_version, "services": out}
