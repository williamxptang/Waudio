"""Shared setup for the plugin host's checks (test_plugins_*.py): plugin folders made on the spot (the stand-in plugin,
standin_plugin.py, with chosen misbehaviours), and a host over them with a mic and a speaker to lease."""
import json, shutil, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
from types import SimpleNamespace
from waudio.hub.callers import Callers
from waudio.hub.router import Attention
from waudio.plugins import devices as dev
from waudio.plugins.host import Policy, PluginHost
from waudio.plugins import host as _host_module
_host_module.TRASH_COMMANDS = ()  # a plugin's __pycache__ set aside into its data folder: never the owner's Trash

SCRATCH = Path(tempfile.mkdtemp(prefix="plugin-checks-"))
EXAMPLE = ROOT / "examples" / "hello-hub"
hosts = []
ACTIONS = [
    {"id": "slow", "label": "Slow", "kind": "action", "audible": False, "changes_state": False},
    {"id": "quiet", "label": "Quiet job", "kind": "job", "audible": False, "changes_state": False},
    {"id": "use", "label": "Use the hub", "kind": "action", "audible": False, "changes_state": False},
    {"id": "lease", "label": "Ask for a device", "kind": "action", "audible": False, "changes_state": False},
    {"id": "loud", "label": "Make a sound", "kind": "action", "audible": True, "changes_state": False},
    {"id": "change", "label": "Change something", "kind": "action", "audible": False, "changes_state": True},
]


def core_with_parts():
    """Waudio for Chrome's folder with the runtime its plugin parts need: this checkout's own; a copy with a stand-in
    runtime where there is none (the public copy leaves browser/core out, and its app then assembles no part)."""
    core = ROOT / "browser"
    if (core / "core" / "parts.js").is_file():
        return core
    made = Path(tempfile.mkdtemp(prefix="core-", dir=SCRATCH)) / "browser"
    shutil.copytree(core, made)
    (made / "core").mkdir()
    (made / "core" / "parts.js").write_text("export {};\n")
    return made


def plugin(root, pid="tests.standin", flags=(), uses=None, devices=(), private=False, optional=(), **over):
    folder = Path(root) / pid
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"id": pid, "name": pid.split(".")[-1].title(), "version": "1.0.0", "waudio_api": ">=1,<2",
                "description": "A stand-in plugin.", "private": private,
                "run": [sys.executable, str(HERE / "standin_plugin.py"), *flags],
                "uses": {"required": list(uses if uses is not None else ["llm"]), "optional": list(optional)},
                "devices": list(devices),
                "actions": ACTIONS, **over}
    (folder / "waudio-plugin.json").write_text(json.dumps(manifest))
    return folder


def small_hub():
    """The parts of the hub the host uses, the hub's own: its callers (in a file of the check's own) and the owner's
    "needs attention" list."""
    return SimpleNamespace(callers=Callers(Path(tempfile.mkdtemp(prefix="hub-", dir=SCRATCH)) / "callers.json"),
                           attention=Attention(), quiet=None)


def host(root, hub=None, hub_url="", quiet="00:00-00:00", local_time=None, always=(), folder=None, devices=None,
         daily_calls=None, clock=None):
    if devices is None:
        devices = dev.Devices()
        for d in ("mic", "speaker"):
            devices.add(d, d, f"stand-in {d}")
    policy = Policy([str(root)], quiet, list(always))
    if daily_calls is not None:
        policy.daily_calls = daily_calls
    h = PluginHost(policy,
                   Path(folder) if folder else Path(tempfile.mkdtemp(prefix="host-", dir=SCRATCH)),
                   hub=hub, hub_url=hub_url, devices=devices, **({"local_time": local_time} if local_time else {}),
                   **({"clock": clock} if clock else {}))
    h.streams["mic"] = dev.MicStream(dev.FakeMic())
    h.scan()
    hosts.append(h)
    return h


def root():
    return Path(tempfile.mkdtemp(prefix="plugins-", dir=SCRATCH))


def at(hour, minute=0):
    """A local time of day (for quiet hours)."""
    return lambda: time.struct_time((2026, 12, 10, hour, minute, 0, 3, 344, 0))


def stop_all():
    for h in hosts:
        h.close()
    hosts.clear()
