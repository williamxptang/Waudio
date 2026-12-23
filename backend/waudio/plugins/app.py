"""The plugin host inside Waudio: started by the app when [plugins] dirs names a folder (none by default: no plugins,
and the app runs as without them), with this Mac's microphone and speakers as devices, the hub for the plugins'
tokens and the owner's list, and the mic stream read from this Mac's current input."""
import logging, threading, time

from .. import NAME, browsers, platforms as osd
from . import devices as dev
from .assemble import Changed, assemble
from .host import Policy, PluginHost

log = logging.getLogger("waudio")
IDLE_CHECK_S = 30.0


class MicSource:
    """This Mac's current input through PortAudio (as dictation reads it): 16-bit mono at 16 kHz, in blocks of 0.1 s.
    host_time: PortAudio's stream time of the block's first frame at the converter (inputBufferAdcTime)."""
    RATE, BLOCK = 16000, 1600

    def __init__(self):
        self.stream = None
        self.index = 0

    def describe(self):
        now = time.monotonic()
        latency = int(round((self.stream.latency if self.stream is not None else 0.0) * self.RATE))
        host = self.stream.time if self.stream is not None else now
        return {"rate": self.RATE, "channels": 1, "timebase": "PortAudio stream time, seconds",
                "latency_frames": latency, "safety_frames": 0, "buffer_frames": self.BLOCK, "host_time": host,
                "wall_time": time.time()}

    def start(self, on_block):
        import sounddevice as sd
        self.index = 0

        def got(indata, frames, t, status):
            flags = dev.FLAG_OVERRUN if status.input_overflow else 0
            on_block(bytes(indata), self.index, t.inputBufferAdcTime, flags)
            self.index += frames

        self.stream = sd.RawInputStream(samplerate=self.RATE, channels=1, dtype="int16", blocksize=self.BLOCK,
                                        callback=got)
        self.stream.start()

    def stop(self):
        s, self.stream = self.stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception as e:  # PortAudio may refuse while the device is going: logged, never fatal
                log.warning(f"plugins: closing the mic stream: {e}")


ASSEMBLING = threading.Lock()  # one assembly at a time (approvals and scans come from several threads)
RESCANNING = threading.local()  # the scan a build asks for assembles again itself: never more than once in a row


def assemble_extension(app, host):
    """Waudio for Chrome assembled again from its own folder and the approved, switched-on parts (nothing done when
    nothing changed); a new copy tells the running extensions to reload, over their links. With no part ever
    assembled, nothing: Chrome loads Waudio's own folder. A refused part is on the owner's list, with why."""
    out = browsers.assembled_dir()
    with ASSEMBLING:  # the list read inside, the result kept inside: a later build never loses to an earlier one
        parts = host.parts() if host is not None else []
        left_out = dict(getattr(host, "part_problems", {}) or {})
        rescan = bool(left_out)  # (a part that changed since the last scan: Settings should show it)
        if parts and not (browsers.core_dir() / "core" / "parts.js").exists():  # a copy without the parts' runtime
            left_out.update({pid: f"this copy of {NAME} for Chrome runs no plugin parts" for pid, *_ in parts})
            parts = []
        if not parts and not (out / "manifest.json").exists():
            r = None
        else:
            try:
                r = assemble(browsers.core_dir(), parts, out)
            except Changed as e:  # a file changed after its approval was checked: the copy stays as it was
                log.warning(f"plugins: {e}; {NAME} for Chrome not rebuilt")
                r, left_out, rescan = None, {**left_out, "": str(e)}, True
        if r is not None and r["changed"] and getattr(app, "links", None) is not None:
            app.links.send("core", {"cmd": "reload"})  # (queued: never waits on a browser)
        if r is not None or "" not in left_out:  # (a copy that couldn't be built: its notices stay as they were)
            hub = app.hub
            if hub is not None:
                why = {**{pid: f"{pid}'s tab isn't in {NAME} for Chrome: {w}" for pid, w in left_out.items() if pid},
                       **{pid: f"{pid}'s tab isn't in {NAME} for Chrome: {w}" for pid, w in (r or {}).get("refused", {}).items()}}
                everyone = set(host.plugins) if host is not None else set()
                for pid in everyone | set(why) | set(getattr(app, "part_notes", ())):
                    key = f"plugin-part-{pid}"
                    if pid in why:
                        hub.attention.set(key, why[pid], "Look at the plugin in Settings → Plugins (approve it again "
                                                         "once its part is right).")
                    else:  # assembled, or no longer asked for (off, forgotten): its old notice goes
                        hub.attention.clear(key)
                app.part_notes = set(why)
            if r is not None:
                app.extension = r
    if rescan and host is not None and not getattr(RESCANNING, "on", False):
        RESCANNING.on = True  # a part changed since the last scan: read again (once), so Settings shows it changed
        try:
            host.scan()
        finally:
            RESCANNING.on = False
    return r


def start(app):
    """The app's PluginHost: it always reads the default plugins folder (<data>/plugins/installed) and the owner's
    own; None when [plugins] is wrong (the app runs without plugins, and says why). Nothing a plugin folder holds can stop the app from starting."""
    hub = app.hub
    try:
        policy = Policy.from_table(app.cfg.get("plugins"))
    except (ValueError, TypeError) as e:
        log.error(f"plugins: {e}; no plugin runs until [plugins] is fixed")
        if hub is not None:
            hub.attention.set("plugins-settings", f"No plugin runs: {e}", "Fix [plugins] in Settings → Plugins.")
        return None
    devices = dev.Devices()
    devices.add("mic", "mic", "this Mac's microphone")
    devices.add("speaker", "speaker", "this Mac's speakers")
    devices.app_busy = lambda d: app.mic_using() if d == "mic" else None
    host = PluginHost(policy, osd.data_dir() / "plugins", hub=hub,
                      hub_url=f"http://127.0.0.1:{hub.port}" if hub is not None and hub.port else "", devices=devices,
                      ask_owner=getattr(osd, "ask_owner", None))  # no dialog on this platform: outside asks are No
    host.streams["mic"] = dev.MicStream(MicSource())
    host.links = getattr(app, "links", None)
    host.on_parts = lambda: assemble_extension(app, host)
    try:
        host.scan()
    except Exception as e:  # never a reason the app doesn't start
        log.error(f"plugins: the scan failed ({type(e).__name__}: {e})")
    for p in host.problems:
        log.warning(f"plugins: {p['folder']}: {p['why']}")
    if hub is not None:
        host.warn_tokens(hub)

    def idle():
        while not host.closed.wait(IDLE_CHECK_S):
            try:
                host.stop_idle()
            except Exception as e:  # never the end of the housekeeping
                log.error(f"plugins: idle check failed ({type(e).__name__}: {e})")

    threading.Thread(target=idle, daemon=True, name="plugins idle").start()
    log.info(f"plugins: {len(host.plugins)} found ({', '.join(host.plugins) or 'none'})")
    return host
