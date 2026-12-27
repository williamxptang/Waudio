"""Wires the parts together: shortcut -> record -> transcribe -> paste; the read-aloud shortcut ->
selected text -> Reader; the menu-bar icon, and the settings server.

Threads: the tray runs on the main thread (macOS requires it); one worker thread owns the engine
(load / transcribe / unload) and the Reader has its own for the voice model; the keyboard
listener, audio callbacks, settings server and a housekeeping loop have their own. Dictated and
read text is never written to the log, only its length.
"""
import collections, logging, os, queue, re, sys, threading, time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import numpy as np
import pystray
from PIL import Image, ImageDraw

from . import LOG_FILE, NAME, __version__, browsers, checks, config, health, priority
from . import audio as sound
from .budget import Budget, NoRoom, estimate, refusal
from . import platforms as osd
from .engine import SAMPLE_RATE, Engine, breeze, keyboard_choice, models, persona, segments, tts
from .engine import engine as engine_module
from .input.keyboard import Keyboard
from .input.microphone import Recorder
from .input.shortcut import check, describe
from .harness.background import HarnessRun
from .mac_driver.driver import BUSY as DRIVER_BUSY, Driver
from .history import History
from .live import ROLLBACK_TOKENS, LiveSession, joiner
from .reader import Reader
from .server.api import Api
from .server.waudio_api import ApiSocket
from .plugins.link import Links
from .hub import app as hub_app, options
from .plugins import app as plugin_app
from .server.server import Server

log = logging.getLogger("waudio")

# menu-bar icon: (colour, filled). None = macOS tints it to suit the menu bar (black on a light one, white on a dark
# one), like its own icons. Activity in the accent blues. A problem (health.py) colours the whole icon, at full weight,
# in macOS's own orange (something to look at) or red (something broken).
ICON = {"idle": (None, True), "listening": ((64, 132, 230), True),
        "transcribing": ((96, 156, 222), True), "loading": ((127, 176, 214), True),
        "off": (None, False), "attention": ((255, 149, 0), True), "blocked": ((255, 59, 48), True)}
MIN_SECONDS = 0.4    # shorter recordings are treated as an accidental press
IDLE_CHECK_S = 10    # how often the memory budget is checked (budget.housekeeping)
HISTORY = 10         # dictations kept in memory with their recordings (all texts: Settings → History)
HISTORY_AUDIO = 3    # of those, the newest keep their recording, to transcribe again (one not yet text keeps it: _owed)
OWED_BYTES = 512 * 2**20  # recordings not yet text, held in memory at most (over two hours of speech): then the oldest goes
SILENT_PEAK = 0.01   # recordings quieter than this everywhere are treated as silence (as microphone.SILENT_PEAK)
MUTE_LAG_S = 0.15    # sound still on its way out of the speakers when they are muted
MUTE_AFTER_S = 0.45  # the mute waits this long, so the start sound can play
KEYBOARD_WAIT_S = 0.25  # at most this long for the main thread to re-read the keyboard (normally ms)
QUIET_START_S = MUTE_AFTER_S + 0.3  # with music playing: the start of the recording kept silent at once
NO_SOUND_START_S = 0.1  # sounds off: only the microphone's own click is kept out
LEVEL_EVERY_S = 0.08   # one bar of the pill's waveform this often (the loudest block in it): ~one per syllable
ESC_GUARD_S = 30       # from this long a dictation needs Esc twice to cancel: an Esc meant for another app
ESC_AGAIN_S = 2.0      # must not lose it; the second Esc within this many seconds
HOSTED = os.environ.get("WAUDIO_HOST") == "1"  # started by packaging/<platform> host


def icon_image(state):
    """Two sound arcs facing each other around a dot (the app icon's ring), at 2x for the menu bar;
    thin with a hollow dot when off."""
    color, filled = ICON[state]
    color = color or (0, 0, 0)  # tinted by macOS (osd.tray_tint): only the shape counts
    img = Image.new("RGBA", (44, 44), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    width = 5 if filled else 3
    d.arc((5, 5, 39, 39), start=110, end=250, fill=color, width=width)  # listening
    d.arc((5, 5, 39, 39), start=290, end=70, fill=color, width=width)   # speaking
    d.ellipse((17, 17, 27, 27), fill=color if filled else None, outline=color, width=3)
    return img


CAPPED = "Stopped at the length limit for one stretch of speech — its end may be missing"
AX_DEAD = f"Accessibility isn't working, so {NAME} can't type — Settings → Permissions"
NOTHING = "Didn't catch anything"
MAX_NOTICE = 120  # characters: readable in the pill's longest notice (8 s at ~15 a second), on its two lines
SLEPT_NOTE = "Cut off by sleep or screen lock"  # History's mark on a dictation sleep or lock ended (no notice is shown)
NO_DICTATION = 0  # notify(of=…): a message about no dictation (History, copying…); recordings count from 1
UNLOADED = "Model unloaded (loads on first use)"
MENU_GONE_S = 0.25  # after a click in the menu: the app in front answers for its selection again
FAILED_TEXT = "[Transcribing failed]"  # History's text for a recording that failed (Transcribe again while it is kept)
UNTRANSCRIBED = "[Not transcribed]"  # …and for one cancelled (sleep, lock, Esc) before any words were typed


def ax_dead():
    """Does a real Accessibility read fail (switched off, or ticked but dead)? Typing would vanish
    then: macOS drops key events without a word. False when it works or the platform can't tell."""
    return getattr(osd, "ax_works", lambda: None)() is False


class Clipboard:
    """Your clipboard while live sessions type through it: saved once and shared by sessions that
    run back to back (they run one at a time on the worker), so none saves another's dictated text
    as yours. `ours` is the change count after our own last paste or put-back: when the clipboard
    has moved past it, you copied something, and that is saved as yours instead (where the platform
    tells the count: platforms.clipboard_count)."""

    def __init__(self):
        self.ours = self._count()
        self.saved = osd.clipboard_save()
        self.pasted = False  # something of ours went in through it: put yours back at the end

    @staticmethod
    def _count():
        return getattr(osd, "clipboard_count", lambda: None)()

    def before_paste(self):
        now = self._count()
        if now is not None and self.ours is not None and now != self.ours:
            self.saved = osd.clipboard_save()  # you copied something meanwhile: that is yours now

    def pasted_as(self, count):
        self.ours, self.pasted = count, True

    def put_back(self):
        """After a session: yours back, unless you copied something since our last paste."""
        if not self.pasted:
            return
        time.sleep(osd.restore_delay())  # some apps read the clipboard late
        self.pasted = False
        before = self._count()
        osd.clipboard_restore(self.saved, self.ours)  # not if you copied something since our last paste
        if before is not None and before == self.ours:
            self.ours = self._count()  # our put-back is not a copy of yours


class LiveOutput:
    """The platform's typing calls, going in through the shared clipboard save (Clipboard)."""

    def __init__(self, clipboard=None):
        """clipboard: the save of a session still finishing (back-to-back dictations)."""
        self.clipboard = clipboard or Clipboard()

    def type_text(self, text):
        self.clipboard.before_paste()
        count = osd.type_text(text)
        if count is not None:  # it went in through the clipboard (None: typed, clipboard untouched)
            self.clipboard.pasted_as(count)

    def delete_back(self, n):
        osd.delete_back(n)

    def focused_app(self):
        return osd.focused_app()

    def text_before_cursor(self):
        return osd.text_before_cursor()

    def close(self):
        self.clipboard.put_back()


def action(fn, *args):
    """pystray picks the call style from the argument count, so give it an explicit (icon, item)."""
    return lambda icon, item: fn(*args)


class App:
    def __init__(self):
        self.started_at = time.time()  # macOS crash reports from before this run aren't this run's (health.py)
        self.crash_seen = 0.0          # …nor one you have opened (Troubleshoot → Open the report)
        self.cfg = config.load()
        self.cfg.setdefault("text", {})
        self.cfg.setdefault("read", {})
        self.cfg.setdefault("history", {})
        self.cfg.setdefault("ocr", {})
        self.cfg.setdefault("llm", {})
        self.cfg.setdefault("mac_driver", {})
        self.cfg.setdefault("memory", {})
        self.budget = Budget(self.cfg["memory"])  # every model load asks it for room (_register_models)
        self.engine = Engine(self.cfg["engine"], self.cfg["text"])  # shares the dicts: changes reach it
        self.engine.budget = self.budget
        self.recorder = Recorder()
        self.jobs = queue.Queue()
        self.lock = threading.Lock()
        self.loading = False
        self.pending = 0
        self.error = ""
        self.notice = ("", 0.0)  # a short message for the menu (notify(): the pill shows it too)
        self.unread = ""  # the recording's own reason given while it records (microphone switched…): a notice at the stop
        self.unread_stays = False  # it says the typing failed: a later message doesn't replace it
        self.collecting = False  # a dictation is starting or recording: its own reason is kept for its stop (unread)
        self.note_lock = threading.RLock()  # those change together (notify may be called under it): a message never lands between a stop's read
        self.hint = ""  # the newest message about something else given while it records: the hint row only, never at the stop
        self.slept_count = 0  # dictations sleep or lock ended since History was last opened: the menu says so (no notice)
        self.memory_no = 0  # recent-list entries not on disk (History off…) are numbered m1, m2…: Settings → History
        self.recording_no = 0  # the number (session) the recording in progress has, or will have once it opens
        self.starting = False  # a dictation's microphone is opening (_start): it counts as recording
        self.missing = []
        self.offering = threading.Event()  # a restart dialog is open
        self.restart_needed = False        # "Later" in that dialog: the shortcut is deaf until a restart
        self.checks = {"running": False, "at": None, "results": [], "heavy": False}  # Troubleshoot → Run checks
        self.checks_lock = threading.Lock()  # one run at a time
        self.mic_lock = threading.Lock()     # the microphone check and a dictation's start never overlap
        self.check_problems = []           # the yellow and red results of the last run (health.py lists them)
        self.store = History(osd.data_dir(), self.cfg["history"])  # every dictation, on this Mac only
        self.history = collections.deque()  # the recent list (memory, HISTORY long: _trim_history): {"text", "at", "audio", "id"}, newest last
        for e in self.store.recent(HISTORY):  # the recent list survives a restart (without the recordings)
            self.history.append({"text": e["text"], "at": time.strftime("%H:%M", time.localtime(e["t"])),
                                 "audio": None, "id": e["id"]})
        self.session = 0
        self.last_used = time.monotonic()
        self.keyboard = None
        self.live = None  # the live-typing session while recording in live mode
        self.muted_others = False  # we muted the system output for this dictation
        self.paused_players = []   # music players we paused for this dictation
        self.unmute_tries = 0      # housekeeping retries after an unmute timed out (capped)
        self.focus_lost = False    # the current dictation was stopped by a focus change
        self.esc_at = 0.0          # a long dictation's first Esc (monotonic): a second one soon cancels it
        self.dictation_language = None  # the keyboard's language for this dictation, None = detect
        self.locked = False        # screen locked or Mac asleep: the shortcut does nothing
        self.sleeps = 0            # times the Mac slept or locked: a dictation stopped before one never pastes after it
        self.sleep_lock = threading.Lock()  # locked and sleeps change together (a stop reads both at once)
        self.paste_lock = threading.RLock()  # a queued paste checks them and pastes under it, a live session checks its
        # cancel and types under it: a sleep (flags first, then cancels, then waits for this lock) lets one under way
        # end and none start after it; a start or stop never waits for it
        self.live_of = (0, None)  # the newest dictation's live session (from its start on)
        self.working = set()  # dictations stopped and still being transcribed (their outcome is still to come)
        self.stopping = None  # (dictation, its live session or None) while a stop closes its microphone
        self.recheck_lock = False  # woke onto a locked screen: ask macOS again (is_locked)
        self.running = []          # live sessions not finished yet (a stopped one may still be correcting)
        self.keyboard_lock = threading.Lock()  # one keyboard (re)start at a time
        self.target_app = None     # the app the current dictation started in
        self.field = "unknown"     # what the dictation types into: text / unknown / none (osd.focused_field)
        self.music_at_start = False  # something was playing when the dictation started
        self.secure = (False, "")  # another app holds Secure Event Input
        self.mute_marker = osd.log_dir() / f".muted-by-{NAME.lower()}"
        self.recorder.on_stuck = self._mic_stuck
        self.stuck_marker = osd.data_dir() / ".mic-stuck-restart"
        if self.stuck_marker.exists():  # the last engine restarted itself because the mic hung
            self.stuck_marker.unlink(missing_ok=True)
            self.notice = (f"The microphone got stuck — {NAME} restarted itself", time.monotonic())
        self.before_host = self.notice[0]  # said before the host could draw: _icon_ready shows it once it can
        self._unmute_others()  # a previous run crashed while it had muted the Mac
        self.icon_running = threading.Event()  # pystray's loop is going: its stop() ends it (quit)
        self.icon_ready = threading.Event()    # …and the icon is shown: it may be redrawn (refresh)
        self._quitting = False
        self.refresh_lock = threading.Lock()  # own lock, so refresh() is safe to call from anywhere
        self.refresh_queued = False
        self.shown_state = "loading"  # the image the icon is created with
        self.icon = None
        self.reader = Reader(self.cfg["read"], hud=osd.hud, on_change=self.refresh, on_error=self._read_failed)
        # the owner's options for the local voice model being read with (Settings → Model → TTS, its ⚙︎), read live
        self.reader.engine.options = lambda model: options.local_voice(self.cfg.get("hub") or {}, model)
        self.reader.engine.budget = self.budget
        try:  # the language model this Mac runs itself (Settings → Model → LLM → This Mac)
            from .mac_driver.llm import LocalLlm
            self.llm = LocalLlm(self.cfg["llm"])
            self.llm.budget = self.budget
            self.llm.changed = self.refresh  # loaded, unloaded: the menu says so
        except Exception:
            log.exception("the local language model isn't available")
            self.llm = None
        self.driver = Driver(self)
        osd.HOST_COMMANDS["driver_stop"] = self.driver.stop  # the pill's stop button
        self.harness = HarnessRun()  # Settings → Developer → OCR (its own process; stopped on quit)
        self.recording_voice = False  # Settings → Speech is recording your voice sample
        self.read_busy = threading.Lock()  # one read-shortcut press handled at a time (it copies)
        self.server = Server(Api(self))
        self.api_socket = ApiSocket(self)  # the Waudio API: other programs' way in (docs/API.md); started by run()
        self.links = Links(self._link_envelope)  # Waudio for Chrome's links, for its plugin parts (docs/API.md)
        self.extension = None  # the last assembly of Waudio for Chrome (plugins/app.py), for Settings → Browsers
        self.hub = None  # the hub (plan 6: one API for dictation, read-aloud, pages and the LLM); started by run()
        self.hub_problem = None  # why the hub is off, in words (Settings → Hub says it)
        self.settings_lock = threading.RLock()  # the settings page's saves, one at a time (a hub restart included)
        self.plugins = None  # the plugin host (docs/plugins.md; None when [plugins] is wrong); started by run()
        osd.HOST_COMMANDS["pill_spot"] = self.pill_spot  # where you dropped the pill (Settings → Pill → Place…)
        osd.HOST_COMMANDS["pill_placing"] = self.pill_placed  # the host ended placing mode itself (after 2 minutes)
        self.pill_placing = False  # Settings → Pill → Place… is on: the page shows Done
        self._register_models()

    # ---------- memory (budget.py) ----------
    def _register_models(self):
        """What the budget counts, and may unload when idle. Looked up at each call: the hub and the tests swap them."""
        pages = self._hub_pages
        voice = lambda: getattr(self.reader.engine, "local", self.reader.engine)  # this Mac's own, never the routed one
        llm = lambda: self.llm
        self.budget.add("asr", "the dictation model", lambda: self.engine.loaded,
                        lambda: estimate(getattr(self.engine, "loaded_model", None)), lambda: self.last_used,
                        self._asr_idle, self._release_asr)
        self.budget.add("tts", "the voice", lambda: self.reader.resident,
                        lambda: estimate(getattr(voice(), "loaded_model", None)), lambda: self.reader.last_used,
                        self._voice_idle, self._release_voice)
        self.budget.add("ocr", "the page reader", lambda: bool(pages() and pages().ocr_loaded),
                        lambda: getattr(pages(), "ocr_size", 0.0), lambda: getattr(pages(), "ocr_used", 0.0),
                        lambda: bool(pages() and not pages().in_use("ocr")),
                        lambda: bool(pages() and pages().release_ocr()))
        self.budget.add("llm", "the language model", lambda: bool(llm() and llm().loaded),
                        lambda: llm().size() if llm() else 0.0, lambda: getattr(llm(), "used", 0.0),
                        lambda: getattr(llm(), "idling", False), lambda: bool(llm() and llm().release()))

    def _in_use(self, model):
        """Whether another program's call is using this model."""
        pages = self._hub_pages()
        return bool(pages and hasattr(pages, "in_use") and pages.in_use(model))

    def _asr_idle(self):
        return not (self.recorder.active or self.starting or self.recording_voice or self.pending or self.running
                    or self.driver.running or self._in_use("asr"))

    def _release_asr(self):
        release = getattr(self.engine, "release", None)
        if not (release and self._asr_idle() and release()):
            return False
        self.refresh()
        return True

    def _voice_idle(self):
        voice = getattr(self.reader.engine, "local", self.reader.engine)
        return not (self.reader.active or self.reader.loading or getattr(voice, "busy", 0) or self._in_use("tts"))

    def _release_voice(self):
        release = getattr(getattr(self.reader.engine, "local", self.reader.engine), "release", None)
        if not (release and self._voice_idle() and release()):
            return False
        self.refresh()
        return True

    # ---------- state ----------
    @property
    def state(self):
        if self.recorder.active:
            return "listening"
        if self.pending:
            return "transcribing"
        if self.loading:
            return "loading"
        level = health.level(health.problems(self))
        if level != health.GREEN:
            return {health.RED: "blocked", health.YELLOW: "attention"}[level]
        return "idle" if self.engine.loaded else "off"

    def shortcut_label(self):
        return describe(self.cfg["shortcut"]["keys"], osd.MAC)

    def read_snapshot(self):
        r = self.cfg["read"]
        try:
            warnings = check(r.get("keys", ""))[1]
        except Exception as e:
            warnings = [str(e)]
        voice = tts.find_voice(r.get("voice", ""), r.get("voices_dir", ""), r.get("model", ""))
        return {"active": self.reader.active, "loaded": self.reader.loaded, "loading": self.reader.loading,
                "label": self.read_label(), "warnings": warnings, "recording": self.recording_voice,
                "voices": tts.voice_order(r.get("voices_dir", "")), "voice_text": voice[1] if voice else None,
                "voice_blend": [[Path(w).stem, round(x, 2)] for w, x in voice[2]] if voice and voice[2] else None,
                "voice_labels": tts.voice_labels(r.get("voices_dir", "")),
                "voice_tags": {n: tts.voice_info(n, l, r.get("voices_dir", "")) for n, l in [*tts.voice_labels(r.get("voices_dir", "")).items(),
                                                                                              *tts.builtin_voices(r.get("model", ""))]},  # sex, race, accent, age… (Speech)
                "ages": list(tts.AGES),
                "persona_ages": tts.persona_ages(r.get("voices_dir", "")),
                "mood_ages": tts.mood_ages(r.get("voices_dir", "")),
                "builtin_voices": [list(v) for v in tts.builtin_voices(r.get("model", ""))],
                "voice_builtin": bool(voice) and str(voice[0]).startswith(tts.BUILTIN),
                "persona": tts.read_persona(r.get("voice", ""), r.get("voices_dir", "")),
                "persona_speed": tts.persona_speed(r.get("voice", ""), r.get("voices_dir", "")),
                "persona_presets": [list(p) for p in tts.persona_presets(r.get("voices_dir", ""))],
                "persona_ok": tts.takes_persona(r.get("model", "")),
                "moods": [[n, t, sp] for n, (t, sp) in tts.moods(r.get("voices_dir", "")).items()],
                "breeze": breeze.is_breeze_model(r.get("model", "")),
                "models": tts.scan_models(r.get("models_dir", "~/Documents/Speech/TTS"))}

    def read_label(self):
        try:
            return describe(self.cfg["read"].get("keys", ""), osd.MAC)
        except Exception:
            return "the read-aloud shortcut"

    @property
    def llm_loading(self):
        return bool(self.llm and self.llm.loading)

    def shown_problem(self):
        """The problem the status line (status_text) shows right now, or None: one shows only when
        nothing else is going on (recording, a notice, reading, loading)."""
        if self.recording_voice or self.recorder.active or self.pending or self.loading or self.reader.loading \
                or self.llm_loading or self.driver.running:
            return None
        if (self.notice[0] and time.monotonic() - self.notice[1] < 30) or self.reader.active:
            return None
        found = health.problems(self)
        return found[0] if found else None

    def status_text(self):
        if self.recording_voice:
            return "Recording your voice sample for reading aloud…"
        # what just happened, then what it's doing, then the worst problem (health.py), then ready
        busy = self.recorder.active or self.pending or self.loading or self.llm_loading
        if self.notice[0] and time.monotonic() - self.notice[1] < 30:
            return self.notice[0]
        if self.reader.active and not self.recorder.active:
            label = self.read_label()
            stop = f"tap {label.removesuffix(' ×2')} once" if label.endswith(" ×2") else label
            if self.reader.paused:
                return f"Reading paused ({stop} to go on, Esc to stop)"
            return f"Reading aloud… ({stop} to pause, Esc to stop)"
        if self.reader.loading and not self.recorder.active:
            return "Loading the voice model…"
        if self.driver.running:
            return f"mac-driver is listening ({self.driver.label()} to end it)"
        if self.llm_loading and not (self.recorder.active or self.pending or self.loading):
            return "Loading mac-driver's language model…"
        if not busy and (found := health.problems(self)):
            return found[0]["text"]  # shown_problem() says the same
        key = self.shortcut_label()
        hold = self.cfg["shortcut"]["mode"] == "hold"
        double = self.cfg["shortcut"]["keys"].startswith("double:")
        stop = f"let go of {key}" if hold else f"tap {key.removesuffix(' ×2')} once" if double else f"press {key}"
        return {"listening": f"Listening… ({stop} to stop)",
                "transcribing": "Transcribing…", "loading": "Loading the dictation model…",
                "idle": f"Ready — {'hold' if hold else 'press'} {key} to dictate",
                "off": UNLOADED}.get(self.state, "")

    def snapshot(self):
        """Everything the settings page shows."""
        model = models.describe(os.path.expanduser(self.cfg["engine"]["model"]))
        perms = osd.permissions()
        found = health.problems(self, perms)
        return {"version": __version__, "platform": sys.platform, "mac": osd.MAC,
                "problems": found, "health": health.level(found), "attention": health.by_pane(found),
                "checks": self.checks,
                "status": {"state": self.state, "text": self.status_text(), "loaded": self.engine.loaded,
                           "loaded_model": self.engine.loaded_model},
                "settings": self.cfg, "shortcut_label": self.shortcut_label(), "memory": self.budget.status(),
                "shortcut_warnings": check(self.cfg["shortcut"]["keys"], self.cfg["shortcut"]["mode"])[1],
                "model": model,
                "permissions": perms, "login": osd.login_item(), "sounds": osd.sounds(),
                "login_available": bool(osd.app_path()), "pill_placing": self.pill_placing,
                "read": self.read_snapshot(),
                "browsers": self.browsers_snapshot(),
                "history": {"count": self.store.count() + len(self.memory_entries()), "version": self.store.version,
                            "file": str(self.store.path)},
                "hub": self.hub_snapshot(),
                "mac_driver": self.driver.snapshot(),
                "llm_here": self.llm.snapshot() if self.llm else {"loaded": False, "loading": False, "engine": False, "model": "",
                                                                  "memory_gb": None, "problem": "A part of mac-driver is missing",
                                                                  "cannot_compress": False},
                "plugins_on": self.plugins is not None,
                "plugins_state": {pid: self.plugins.state(pid) for pid in list(self.plugins.plugins)} if self.plugins else {},
                "log": str(osd.log_dir() / LOG_FILE)}

    def hub_snapshot(self):
        """Settings → Model / Hub: the hub's settings as running, each backend's health in a word, and what needs the
        owner (all local: the model server's own details are fetched by the pages that show them)."""
        hub = self.hub
        if hub is None:
            return {"on": False, "problem": self.hub_problem}
        if not hub.settings.on:
            return {"on": False, "problem": "The hub is switched off (Hub → Overview)"}
        s = hub.settings
        return {"on": True,
                # (server_name: not a setting: the name the model server gives itself, which every page writes)
                "settings": {**{k: getattr(s, k) for k in s.__dataclass_fields__}, "server_name": hub.router.shown("server")},
                "backends": hub.router.status(), "attention": hub.attention.list(),
                # the model server's models by service ({role: {engine, state, model}}), as its status last said them
                "server_models": getattr(hub.router.backends.get("server"), "models", {}) or {},
                "wbridge_key": bool(hub.router.backends["wbridge"].key_saved())}  # what the hub holds: no keychain call here

    def _link_envelope(self, env, link):
        """An envelope from Waudio for Chrome's link: a plugin part's goes to its plugin's process."""
        pid = env["ch"].removeprefix("plugin:") if env["ch"].startswith("plugin:") else None
        host = self.plugins
        if pid and host is not None:
            try:
                host.part_message(pid, env.get("body"))
            except Exception as e:  # (PluginError: not ready, off…): the part hears nothing, as from a stopped process
                log.info(f"link: {pid}: {e}")

    def browsers_snapshot(self):
        """Settings → Permissions → Browsers: Safari (from the host) and each Chromium browser — read
        from their profile files at most every few seconds, though the page asks every second."""
        now = time.monotonic()
        if not getattr(self, "_browsers", None) or now - self._browsers[0] > 3:
            try:
                chromium = browsers.status()
            except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:  # an odd profile or manifest: no rows, never a broken page
                log.warning(f"browsers: {type(e).__name__}")
                chromium = []
            self._browsers = (now, chromium)
        host, ext = self.plugins, self.extension
        parts = []
        if ext:
            adds = {p["id"]: p["extension"] for p in host.list()} if host is not None else {}
            parts = [{"id": pid, "adds": adds.get(pid) or []} for pid in ext.get("parts", [])]
        chromium = browsers.with_links(self._browsers[1], self.links.status(), (ext or {}).get("stamp"))
        return {"safari": osd.safari_extension(), "chromium": chromium,
                "assembled": {"folder": str(browsers.extension_dir()), "parts": parts,
                              "refused": (ext or {}).get("refused", {}), "linked": len(self.links.status())}}

    def refresh(self):
        """Update the menu-bar icon on the main thread. Only once pystray has finished creating it
        (touching it earlier crashed AppKit: NSStatusItem _adjustLength assertion, macOS 26), only
        one update queued at a time, and the image is swapped only when the state changed — each
        swap makes AppKit lay the status item out again."""
        if not self.icon_ready.is_set():
            return  # _icon_ready() refreshes once the icon exists
        with self.refresh_lock:
            if self.refresh_queued:
                return
            self.refresh_queued = True

        def update():
            self.refresh_queued = False
            if self._quitting:
                return  # the icon is going (a model unloaded by quit tells the menu too)
            state = self.state
            if state != self.shown_state:
                self.icon.icon = icon_image(state)
                osd.tray_tint(self.icon, ICON[state][0] is None)
                self.shown_state = state
            self.icon.title = f"{NAME} — {self.status_text()}"
            self.icon.update_menu()
        osd.run_on_main(update)

    def notify(self, text, ends=None, at_stop=True, of=None, private=False):
        """A status message (didn't catch anything, not pasted…): the menu-bar menu keeps it 30 s, and
        - nothing recording or reading aloud: the pill shows it as a notice, VoiceOver reads it (the host;
          even with the pill off), and the lines of work behind it (transcribing, done) wait until it has
          been shown its time;
        - recording: the pill's hint row shows it (the listening pill stays), not read out — the
          microphone would hear it. One about the recording itself (the limit, a silent microphone…) is
          its stop's notice; one about something else (an older dictation's outcome) is the hint row only;
        - reading aloud: VoiceOver only; the pill keeps the sentence being read.
        at_stop=False: about now only (stop dictating first, the microphone switched): the hint row while
        recording, not again at the stop.
        ends: the dictation whose work this message ends (didn't catch anything, not pasted, failed): when
        it is the newest, the host is told its work ended first ("ended"), so it doesn't bring its
        transcribing back after the notice (a notice in the middle of work still going on gives way to it).
        of: the dictation the message is about when that isn't `ends` nor the recording in progress (an older
        one's; NO_DICTATION: History, copying). private: its words stay out of the log."""
        with self.note_lock:  # kept or shown in one step: a stop or cancel taking its reason comes before or after
            collected = not self.recording_voice and self._collect(text, ends, of, at_stop)
            if not (self.recorder.active and self.unread_stays):  # a typing failure stays the menu's message too
                self.notice = (text, time.monotonic())
            log.info(f"notice: {'(not logged)' if private else text}")
            if self.recording_voice:
                pass  # Settings → Speech records a voice sample: the menu only (no pill; VoiceOver would be recorded)
            elif collected:
                osd.pill_note(text)
            elif ends is not None and self._newest(ends) and not self.reader.active:
                osd.hud("ended")  # its work is over: nothing waits behind the notice
                osd.hud("notice", text)
            elif self.reader.active:
                osd.announce(text)
            else:
                osd.hud("notice", text)
        self.refresh()

    def _collect(self, text, ends, of, at_stop):
        """A message given while a dictation starts or records (-> True: the hint row shows it). Its own reason
        (at_stop) is kept for its stop's notice; one about something else is the hint row only."""
        with self.note_lock:
            if not self.collecting:
                return False
            about = ends if ends is not None else of
            if about is None or about == self.recording_no:
                if at_stop and not self.unread_stays:
                    self.unread = text
            else:
                self.hint = text
            return True

    def _close_failed(self, why="", slept=False):
        """The microphone failed to close (stop, cancel, or a start sleep aborted): nothing of the dictation is left
        behind — no stop under way, its live session cut off (nothing more typed; the worker lets it go), the other
        apps' sound back. why: the reason it ended (Accessibility), its notice; else its own reason (the limit…).
        slept: sleep or lock ended it — no notice; History marks what it kept."""
        self.stopping = None
        live, self.live = self.live, None
        if live:
            live.cancel()
            self._keep(live, None, FAILED_TEXT if getattr(live, "broke", False) else UNTRANSCRIBED)  # its words typed
            if slept:                                                                                 # (caller: self.lock)
                self._mark_slept(live)
        try:
            self._unmute_others()
        except Exception:
            log.exception("unmuting the other apps failed")
        osd.hud("hide")  # (no "listening" left over)
        with self.note_lock:
            own = self._take_notes()
            told = "" if slept else why or own
            if told:
                self.notify(told, of=NO_DICTATION)
        self.refresh()  # (the menu: no "■ Stop dictation" left over)

    def _take_notes(self, collecting=False):
        """-> the own reason given while it recorded, now cleared; collecting: from now on (a start)."""
        with self.note_lock:
            own = self.unread
            self.unread, self.unread_stays, self.hint, self.collecting = "", False, "", collecting
        return own

    def _mark_slept(self, session=None, entry=None):
        """Sleep or lock ended this dictation and History (or the recent list) kept it: its entry says so and the
        menu counts it until History is opened — a lasting mark, never a notice (nobody sees the screen then)."""
        e = entry if entry is not None else getattr(session, "entry", None)
        if e is None or e.get("note"):
            return
        e["note"] = SLEPT_NOTE
        if e.get("id"):
            try:
                self.store.note(e["id"], SLEPT_NOTE)
            except Exception:
                log.exception("marking the history entry failed")
        self.store.touch()
        with self.note_lock:
            self.slept_count += 1
        self.refresh()

    def history_seen(self):
        """History was opened: the menu's count of dictations sleep cut off is cleared."""
        with self.note_lock:
            seen, self.slept_count = self.slept_count, 0
        if seen:
            self.refresh()
    def _newest(self, dictation):
        """Dictation `dictation` is the newest one, no longer recording, and nothing is read aloud: its pill
        lines may be drawn (an older one finishing draws nothing over a newer one, recording or being
        transcribed, nor over the sentence being read)."""
        return (dictation == self.session and not self.recorder.active and not self.starting and not self.reader.active
                and not self.driver.running)

    def _pill_done(self, dictation, state, text=""):
        """A transcription's last pill line (done with its words), only for the newest dictation."""
        if self._newest(dictation):
            osd.hud(state, text)

    def send_pill_style(self):
        """The pill's settings, with the dictation shortcut its key hints show (Stop …)."""
        osd.pill_style({**self.cfg.get("pill", {}), "stop_key": self.shortcut_label(), "driver_key": self.driver.label()},
                       self.cfg["ui"].get("theme", "system"))

    def _icon_ready(self, icon):
        """pystray's setup hook: runs once the menu-bar icon exists and its event loop is going — on a thread of its
        own. The icon is shown on the main thread: shown from that thread, macOS drops drawing changes ("Setting
        NSStatusItem property on background thread. This is unsupported") and the icon can end up blank."""
        self.icon_running.set()

        def show():
            if self._quitting:  # quit came first: the icon is going away
                return
            try:
                icon.visible = True
            except Exception:
                return log.exception("the menu-bar icon could not be shown")
            self.icon_ready.set()
            self.refresh()
        osd.run_on_main(show)
        early, self.before_host = self.before_host, ""
        if early and self.notice[0] == early and not (self.recorder.active or self.starting):  # still the message,
            osd.hud("notice", early)  # nothing since (the microphone got stuck and we restarted): pill and VoiceOver

    # ---------- dictation ----------
    def is_locked(self):
        """self.locked, asked again after waking onto a locked screen: the unlock notice can beat
        macOS's own flag, no second one comes, and the shortcut would stay off until a restart."""
        if self.recheck_lock and osd.screen_locked() is False:
            with self.sleep_lock:
                if self.recheck_lock:  # (a sleep meanwhile cleared it: that one stands)
                    self.locked = self.recheck_lock = False
                    log.info("screen unlocked after all: shortcut back on")
        return self.locked

    def on_shortcut(self):
        """Toggle mode: each trigger flips. Hold mode: the trigger starts."""
        if self.is_locked():
            return log.info("shortcut ignored: screen locked or Mac asleep")
        if self.recording_voice:
            return log.info("shortcut ignored: recording a voice sample")
        self.toggle() if self.cfg["shortcut"]["mode"] == "toggle" else self.start()

    def on_read(self):
        """The read-aloud shortcut: read the selected text; while reading, pause / go on (Esc stops)."""
        if self.is_locked():
            return log.info("read shortcut ignored: screen locked or Mac asleep")
        if self.reader.active:
            return self.reader.resume() if self.reader.paused else self.reader.pause()
        if self.driver.running:
            return self.notify(DRIVER_BUSY)
        if self.recording_voice:
            return self.notify("Finish recording the voice sample first")
        if self.recorder.active:
            return self.notify("Stop dictating first, then read aloud", at_stop=False)
        if not self.read_busy.acquire(blocking=False):
            return log.info("read shortcut ignored: still getting the last selection")
        try:
            text = osd.selected_text()  # may press ⌘C and put your clipboard back: one at a time
            with self.lock:  # dictation starts under this lock too: never both
                if self.recorder.active or self.recording_voice or self.locked:
                    return log.info("read aloud dropped: a dictation started or the Mac locked meanwhile")
                if self.driver.running:  # it started while the selection was being copied
                    return self.notify(DRIVER_BUSY)
                if not text.strip():
                    self._sound("error")
                    return self.notify("Select some text first" + (f", then press {self.read_label()}" if self.cfg["read"].get("keys") else ""))
                if not self.reader.read(text):
                    return self.notify("Nothing to read in the selection")
                if self.locked:  # sleep began just as it started (its stop of the reader came first): stopped too
                    self.reader.stop()
        finally:
            self.read_busy.release()

    PREVIEW = {"chinese": "你好！这是我朗读的声音。",
               "english": "Hello! This is my reading voice. I hope you like it."}

    def preview_voice(self, mood=None):
        """Settings → Speech → ▶ Preview: the sample in the chosen voice and its persona, and with a mood
        (a name from moods.json) that mood after it, at the speed a line with that mood reads at."""
        if self.recorder.active or self.recording_voice:
            raise ValueError("finish the dictation first")
        if self.driver.running:
            raise ValueError(DRIVER_BUSY)
        r = self.cfg["read"]
        sample = self.PREVIEW.get(r.get("language", "auto"), self.PREVIEW["english"])
        if self.is_locked():
            raise ValueError("the Mac is locked")
        if not mood:
            started = self._read_unless_driving(self.reader.read, sample)
            if self.locked:  # sleep began just as it started (its stop of the reader came first): stopped too
                self.reader.stop()
            return started
        if not isinstance(mood, str) or mood not in tts.moods(r.get("voices_dir", "")):
            raise ValueError(f"no mood {mood!r} in moods.json")
        if tts.voice_age(r.get("voice", ""), r.get("voices_dir", "")) not in tts.mood_ages(r.get("voices_dir", ""))[mood]:
            raise ValueError(f"the mood {mood!r} is not for this voice's age")
        how, pace = tts.part_way(None, mood, None, None, r)
        self._read_unless_driving(self.reader.read_parts, [(sample, None, how, pace)])
        if self.locked:  # (as above)
            self.reader.stop()

    def _read_unless_driving(self, read, what):
        """read(what), in one step with mac-driver's start (it takes self.lock too): never read into a session."""
        with self.lock:
            if self.driver.running:
                raise ValueError(DRIVER_BUSY)
            return read(what)

    def record_voice(self, seconds=8):
        """Settings → Speech → Record: your voice for 'seconds', its words written down by the
        dictation model, saved as a preset in voices_dir and chosen. -> {name, text}"""
        import soundfile as sf
        seconds = max(4, min(15, int(seconds)))
        with self.lock:
            if self.recorder.active or self.recording_voice:
                raise ValueError("finish the dictation first")
            if self.driver.running:
                raise ValueError(DRIVER_BUSY)

            def take():
                self.recording_voice = True
                return True

            got = self.claim_mic(take)
            if isinstance(got, str):
                raise ValueError(f"the microphone is in use by {got}: try again when it's done")
        self.reader.stop()
        audio = None
        try:
            self._sound("start")
            time.sleep(0.4)  # not the start sound in the sample
            self.recorder.start()
            osd.hud("listening")
            time.sleep(seconds)
            audio = self.recorder.stop()
            self._sound("stop")
        finally:
            if self.recorder.active:  # something failed mid-way: never leave the mic running
                try:
                    self.recorder.stop()
                except Exception:
                    log.exception("stopping the microphone failed")
            osd.hud("hide")
            self.recording_voice = False
            self.refresh()
        if audio is None or not len(audio) or float(np.abs(audio).max()) < SILENT_PEAK:
            raise ValueError("didn't hear anything — check the microphone")
        holder, done = {}, threading.Event()
        self.jobs.put(("voice", (audio, holder, done)))
        if not done.wait(90):
            raise ValueError("writing down the words took too long")
        if "error" in holder:
            raise ValueError(f"couldn't write down the words: {holder['error']}")
        text = holder.get("text", "").strip()
        if not text:
            raise ValueError("couldn't make out the words — try again, a little closer to the microphone")
        folder = Path(self.cfg["read"].get("voices_dir", "")).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        name = base = time.strftime("mine-%Y%m%d-%H%M%S")
        n = 1
        while (folder / f"{name}.wav").exists():  # never over an earlier recording
            n += 1
            name = f"{base}-{n}"
        sf.write(folder / f"{name}.wav", tts.level(audio), SAMPLE_RATE)
        (folder / f"{name}.txt").write_text(text + "\n")
        log.info(f"voice sample recorded: {name}, {len(audio) / SAMPLE_RATE:.1f}s, {len(text)} chars")
        self.set_option("read", "voice", name)
        return {"name": name, "text": text}

    def set_voice_text(self, name, text):
        """Correct the words of a voice preset (they must match what the recording says)."""
        if not re.fullmatch(r"[\w\[\]-]+", str(name)):
            raise ValueError("not a voice name")
        wav = Path(self.cfg["read"].get("voices_dir", "")).expanduser() / f"{name}.wav"
        text = str(text).strip()
        if tts.read_blend(wav.with_suffix(".blend.json")):
            raise ValueError(f"{name} is a mix of recordings — it has no words of its own")
        if not wav.is_file():
            raise ValueError(f"no voice {name!r} in the voices folder")
        if not text:
            raise ValueError("the words can't be empty")
        wav.with_suffix(".txt").write_text(text + "\n")
        return {"name": name}

    def set_voice_persona(self, name, text, speed=1.0):
        """How a voice preset or built-in voice speaks, for a persona model (<name>.persona.txt,
        builtin-<name>.persona.txt), and how fast (<name>.speed.txt, on top of the reading speed; 1.0:
        none); empty text removes both."""
        folder = self.cfg["read"].get("voices_dir", "")
        builtin = isinstance(name, str) and name in dict(tts.builtin_voices(self.cfg["read"].get("model", "")))
        if not builtin and (not isinstance(name, str) or not re.fullmatch(r"[\w\[\]-]+", name) or name not in tts.voices(folder)):
            raise ValueError(f"no voice {name!r} in the voices folder")
        if not isinstance(text, str):
            raise ValueError("the persona is text")
        text = " ".join(text.split())
        if len(text) > tts.PERSONA_MAX:
            raise ValueError(f"a persona is at most {tts.PERSONA_MAX} characters")
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not tts.PART_SPEED[0] <= speed <= tts.PART_SPEED[1]:
            raise ValueError(f"the persona's speed is between {tts.PART_SPEED[0]} and {tts.PART_SPEED[1]}")
        speed = round(float(speed), 2)
        path, fast = tts.persona_path(name, folder), tts.speed_path(name, folder)
        if path is None:
            raise ValueError("no voices folder for the persona")
        if text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n")
        else:
            path.unlink(missing_ok=True)
        if text and speed != 1.0:  # its speed goes with it: none (1.0) or no persona, no file
            fast.write_text(f"{speed}\n")
        else:
            fast.unlink(missing_ok=True)
        return {"name": name, "persona": text, "speed": speed if text else 1.0}

    def set_voice_age(self, name, age):
        """A voice preset's or built-in voice's age, one of tts.AGES (<name>.age.txt; the default age: no file)."""
        folder = self.cfg["read"].get("voices_dir", "")
        builtin = isinstance(name, str) and name in dict(tts.builtin_voices(self.cfg["read"].get("model", "")))
        if not builtin and (not isinstance(name, str) or not re.fullmatch(r"[\w\[\]-]+", name) or name not in tts.voices(folder)):
            raise ValueError(f"no voice {name!r} in the voices folder")
        if age not in tts.AGES:
            raise ValueError(f"the age is one of {', '.join(tts.AGES)}")
        path = tts.age_path(name, folder)
        if path is None:
            raise ValueError("no voices folder for the age")
        if age == tts.DEFAULT_AGE:
            path.unlink(missing_ok=True)
        else:
            path.write_text(age + "\n")
        return {"name": name, "age": age}

    def set_personas(self, entries):
        """Settings → Speech → Personas: personas.json in the voices folder, as the list gives them."""
        return {"persona_presets": [list(p) for p in tts.save_personas(self.cfg["read"].get("voices_dir", ""), entries)]}

    def set_moods(self, entries):
        """Settings → Speech → Moods: moods.json in the voices folder, as the list gives them (each may say the
        ages it suits: "ages", some of tts.AGES)."""
        folder = self.cfg["read"].get("voices_dir", "")
        saved = tts.save_moods(folder, entries)
        return {"moods": [[n, t, sp] for n, (t, sp) in saved.items()], "mood_ages": tts.mood_ages(folder)}

    def read_text(self, text, voice=None):
        """Read given text aloud (macOS Services → Read Aloud with Waudio, the browser through
        the Waudio API): like the read shortcut, minus getting the selection. voice: a preset
        for this text only. Returns why it didn't start, or None."""
        return self.read_parts([(str(text), voice, None)])

    def read_parts(self, parts):
        """Like read_text, for several texts read in turn as one reading, each [(text, voice, persona)]
        in its own voice and persona (the browser: a story's narration in one, its speech in another)."""
        with self.lock:
            if self.driver.running:
                why = DRIVER_BUSY
            elif self.is_locked() or self.recorder.active or self.recording_voice:
                why = "Stop dictating first, then read aloud"
            elif not self.reader.read_parts(parts):
                why = "Nothing to read in the selection"
            else:
                if self.locked:  # sleep began just as it started (its stop of the reader came first): stopped too
                    self.reader.stop()
                return None
        self.notify(why, at_stop=False)
        return why

    def read_again(self):
        if self.reader.last_parts and not self.recorder.active and not self.is_locked():
            with self.lock:  # as read_parts: never into a mac-driver session
                if self.driver.running:
                    return
                self.reader.read_parts(self.reader.last_parts)  # in the voices it was read in
            if self.locked:  # sleep began just as it started (its stop of the reader came first): stopped too
                self.reader.stop()

    def _read_failed(self, kind, message):
        self._sound("error")
        self.notify(message, of=NO_DICTATION)
        if kind == "voice":
            self.open_settings("speech")

    def toggle(self):
        if self.recording_voice:
            return log.info("ignored: recording a voice sample")
        with self.lock:
            self._stop() if self.recorder.active else self._start()
        self.refresh()

    def start(self):
        with self.lock:
            if not self.recorder.active:
                self._start()
        self.refresh()

    def stop(self):
        if self.recording_voice:
            return  # hold mode's key-up while Settings → Speech records: not a dictation
        with self.lock:
            if self.recorder.active:
                self._stop()
        self.refresh()

    def claim_mic(self, take):
        """The app's own claim on the microphone: take() (-> True when claimed), in one step with the plugins' leases.
        -> the holder of a plugin's exclusive lease (then nothing was taken), or what take() said."""
        if self.plugins is None:
            return take()
        got = self.plugins.devices.app_takes("mic", take)
        return self.plugins.name_of(got) if isinstance(got, str) else got

    def mic_using(self):
        """Who of the app's own is using the microphone now, or None (a plugin may then take it alone)."""
        if self.driver.running:
            return "mac-driver"
        if self.recorder.active or self.recording_voice or self.starting or self.mic_lock.locked():
            return f"{NAME}'s own recording"
        return None

    def mic_taken(self):
        """Who holds the microphone alone (a plugin's measurement lease), or None: then nothing of the app's records."""
        if self.plugins is not None and not self.plugins.devices.may_use("mic", "waudio"):
            return self.plugins.name_of(self.plugins.devices.holder_of("mic") or "a plugin")
        return None

    def _start(self):
        if self.driver.running:
            return self.notify(DRIVER_BUSY)
        self.reader.stop()  # the microphone must not hear the speakers
        self._read_keyboard()  # your keyboard layout may have changed
        self.dictation_language = keyboard_choice(osd.keyboard_language(), self.cfg["engine"])
        segments.USE_VAD = self.cfg["audio"].get("vad", True) is not False  # Settings → Developer → ASR → Listening
        field = osd.focused_field()
        if field == "secure":
            log.info("not dictating into a password field")
            self._sound("error")
            self.notify(f"{NAME} doesn't dictate into password fields")
            return
        if ax_dead():
            log.warning("accessibility doesn't work: not starting a dictation")
            self._sound("error")
            self.notify(AX_DEAD)
            return
        got = self.claim_mic(lambda: self.mic_lock.acquire(blocking=False))
        if isinstance(got, str):
            self._sound("error")  # a plugin measures with the mic, alone (its exclusive lease): dictation waits
            self.notify(f"The microphone is in use by {got} — press again when it's done")
            return
        if not got:  # Run checks has the microphone for a second
            self._sound("error")
            self.notify("Checking the microphone — press again in a second")
            return
        self.recording_no = self.session + 1  # it is this recording's (numbered once the microphone is open)
        self._take_notes(collecting=True)  # before the microphone starts: from then on
        self.notice = ("", 0.0)  # an old message no longer applies (one from now on is kept, menu included)
        self.starting = True  # the microphone is opening (it takes a moment): a message now is this recording's
        with self.sleep_lock:
            sleeps = self.sleeps  # a sleep or lock while it opens (even unlocked again by then): no dictation after all
        try:
            self.recorder.start()
        except Exception as e:
            self.starting = False
            log.exception("microphone failed")
            self.error = f"microphone: {e}"
            self._sound("error")
            with self.note_lock:  # taken and said in one step: a message from elsewhere comes after
                own = self._take_notes()
                if own:  # came while it was opening: the failure of what you just did is the message
                    log.info(f"not shown, the microphone failure is: {own}")
                idle = None if self.pending or self.running else self.session  # no work left behind the pill: ended
                self.notify("The microphone didn't start — check System Settings → Sound → Input", ends=idle)
            return
        finally:
            self.mic_lock.release()
        self.starting = False  # recording now
        with self.sleep_lock:
            slept = self.sleeps != sleeps
        if self.is_locked() or slept:  # the Mac slept or locked while the microphone opened
            try:
                self.recorder.stop()
            except BaseException:
                self._close_failed(slept=True)
                raise
            log.info("sleep or screen lock while the microphone opened: not dictating")
            self._take_notes()  # (nothing recorded: nothing to say, nothing kept)
            return
        self.error = ""
        self.focus_lost = False
        self.field = field
        self.target_app = osd.focused_app()
        # asked before our own start sound plays: is music (or a video…) playing?
        self.music_at_start = (self.others() != "off" and osd.output_playing() is True
                               and osd.output_muted() is not True)  # already muted: nothing to hear
        self._quiet_until(int(self.start_silence() * SAMPLE_RATE))  # the start sound (and the mic's click)
        if self.music_at_start:  # until the mute lands, the mic hears the music: keep it out
            self._quiet_until(int(QUIET_START_S * SAMPLE_RATE))
        self._sound("start")
        if self.others() != "off":
            mute = threading.Timer(MUTE_AFTER_S, self._mute_others, args=(self.session + 1,))  # after the start sound
            mute.daemon = True
            mute.start()
        self.session += 1  # first: an older live session checks it before drawing
        osd.hud("listening")
        if self.unread or self.hint:  # given as the microphone started: the listening pill cleared its hint row
            osd.pill_note(self.unread or self.hint)
        threading.Thread(target=self._watch_focus, args=(self.session, osd.focus_target()), daemon=True).start()
        threading.Thread(target=self._watch_recording, args=(self.session,), daemon=True).start()
        self.esc_at = 0.0
        osd.pill_mic(self.recorder.device)
        threading.Thread(target=self._pill_levels, args=(self.session,), daemon=True).start()
        limit, warn = self.cfg["audio"]["max_seconds"], self.cfg["audio"].get("warn_s", 10)
        timers = [threading.Timer(limit, self._time_up, args=(self.session,))]
        if 0 < warn < limit:  # a sound warn seconds before the end ([audio] warn_s; 0 = off)
            timers.append(threading.Timer(limit - warn, self._time_warn, args=(self.session, warn)))
        for timer in timers:
            timer.daemon = True  # must not keep the process alive at Quit
            timer.start()
        if not self.engine.loaded and not self.loading:
            self.jobs.put(("load", "press"))  # load while the user is still speaking
        typing = {"live": "instant"}.get(self.cfg["dictation"].get("typing"), self.cfg["dictation"].get("typing"))
        if typing in ("instant", "steady") and field != "none":  # not a text box: copy at the end instead
            self._start_live(typing)

    def _read_keyboard(self):
        """Keyboard layout APIs want the main thread. It is this one when started from the menu
        (it can't run anything else meanwhile); else wait for it if the keyboard picks the language."""
        if threading.current_thread() is threading.main_thread():
            return osd.refresh_paste_key()
        read = threading.Event()
        def refresh():
            try:
                osd.refresh_paste_key()
            finally:
                read.set()
        osd.run_on_main(refresh)
        if self.cfg["engine"].get("follow_keyboard") and not self.cfg["engine"].get("mix_languages"):
            read.wait(KEYBOARD_WAIT_S)

    def _start_live(self, mode):
        """Words typed into the document as you speak, each sentence corrected at a pause (live.py).
        The pill stages the same words, the unfinished end faded (\x01 splits the two parts)."""
        # a session still finishing may have its text on the clipboard: share its save of yours
        running = self.running[:]  # the worker may take a finished one out meanwhile
        prev = running[-1].output if running else None
        out = LiveOutput(prev.clipboard if prev else None)
        strict = self.dictation_language is not None
        capped = []  # told once a dictation: a live piece is transcribed again at every tick
        me, dictation = [], self.session  # this session, once made; its number
        def transcribe(audio, language=None, prefix="", draft=""):
            try:  # Esc (or sleep) stops a pass on the model server at once: nothing of it would be typed anyway
                r = self.engine.transcribe(audio, language=language, prefix=prefix, strict=strict, draft=draft,
                                           should_cancel=lambda: bool(me and me[0].cancelled))
            except engine_module.Cancelled:
                return "", None, ""
            if r.capped and not capped and not (me and me[0].cancelled):  # not once cancelled (Esc, sleep)
                capped.append(True)
                log.warning(f"live: {r.audio_s}s piece ran to the token budget")
                self.notify(CAPPED, of=dictation)
            return r.text, r.language, r.raw

        self.live = LiveSession(transcribe, out, self.recorder.snapshot,
                                SAMPLE_RATE, self.cfg["dictation"].get("pause_ms", 800) / 1000,
                                show=lambda done, unfinished: None if dictation != self.session or self.recording_voice or self.reader.active
                                else osd.hud("live", f"{done[-80:]}\x01{unfinished[-40:]}"),  # not over a newer dictation
                                mode=mode, position=self.recorder.position,
                                final_check=self.cfg["dictation"].get("final_check", True),
                                trim_pauses=self.cfg["dictation"].get("trim_pauses", True),
                                pause_by_speech=self.cfg["dictation"].get("pause_by_speech", True),
                                rollback=lambda raw: self.engine.rollback(raw, ROLLBACK_TOKENS),
                                gate=self.speech_gate(), language=self.dictation_language,
                                typing_lock=self.paste_lock,  # a sleep waits for a change under way, none after
                                halt=lambda: self.locked)  # (from the moment sleep begins, before it cancels it)
        self.live.output = out
        self.live_of = (self.session, self.live)  # (a sleep that read this dictation as it started finds it here)
        me.append(self.live)
        self.live.dictation = dictation
        self.running.append(self.live)
        self.pending += 1  # under self.lock
        self.jobs.put(("live", self.live))

    def remember(self, text, audio=None, language=None, app=None):
        """-> True if History on disk got it (see _remember)."""
        return self._remember(text, audio, language, app)[0]

    def _remember(self, text, audio=None, language=None, app=None):
        """Add a dictation to the recent list (the newest few keep their audio, in memory only) and to the
        history on disk (Settings → History, when history is on; the recording too with keep_audio). app: the process id
        the dictation was for (default: the current one — a queued older one passes its own).
        -> (History on disk got it — not with History off, nor when the write failed; the recent list's entry)."""
        if not text and audio is None:
            return False, None
        entry = None
        if text:
            try:
                pid = app if app is not None else self.target_app
                entry = self.store.add(text, language, osd.app_name(pid) if pid else None,
                                       len(audio) / SAMPLE_RATE if audio is not None else None, audio)
            except Exception:
                log.exception("saving to the history failed")
        mine = {"text": text, "at": time.strftime("%H:%M"), "audio": audio, "id": entry["id"] if entry else None,
                "t": time.time(), "lang": language}
        if entry is None:  # not on disk (History off, a failed write): its recording is still here for a while
            self.memory_no += 1
            mine["mem"] = f"m{self.memory_no}"
        self.history.append(mine)
        self._trim_history()
        self.store.touch()  # the History page redraws with the right Transcribe again buttons
        self.refresh()
        return entry is not None, mine

    def _owed(self, e):
        """Its recording is all there is of what was said: the transcription failed, or sleep cut it off before any (Esc
        is the owner's own choice), and the recording isn't on disk."""
        return (e.get("audio") is not None and (e["text"].endswith(FAILED_TEXT)
                                                or e["text"] == UNTRANSCRIBED and e.get("note") == SLEPT_NOTE)
                and not (e.get("id") and self.store.has_recording(e["id"])))

    def _trim_history(self):
        """The recent list back to HISTORY entries, the newest HISTORY_AUDIO recordings kept. One still owed keeps its
        entry and recording whatever comes after it (up to OWED_BYTES, and never the newest); the others make way."""
        entries = list(self.history)
        owed = [e for e in entries if self._owed(e)]
        held = sum(e["audio"].nbytes for e in owed)
        while len(owed) > 1 and held > OWED_BYTES:
            e = owed.pop(0)
            held -= e["audio"].nbytes
            e["audio"] = None
        mine = {id(e) for e in owed}  # (by identity: comparing entries would compare their recordings)
        others = [e for e in entries if id(e) not in mine]
        for e in others[:-HISTORY_AUDIO]:
            e["audio"] = None
        spare = [e for e in others if e is not entries[-1]][:max(0, len(entries) - HISTORY)]
        for old in spare:
            del self.history[next(i for i, e in enumerate(self.history) if e is old)]

    def _kept_words(self, entry):
        """What to say about a failed dictation's recording, only once it is kept (entry: the recent list's)."""
        if entry and entry.get("id") and self.store.has_recording(entry["id"]):
            return " The recording is in History."
        if entry and entry.get("audio") is not None:
            return " Not saved — the recording stays until a restart."
        return ""

    def prune_history(self):
        """Old entries out of the history; the recent list drops them too."""
        if self.store.prune():
            kept = {e["id"] for e in self.store.recent(10**9)}
            keep = [e for e in self.history if e.get("id") is None or e["id"] in kept or e.get("audio") is not None]
            self.history.clear()
            self.history.extend(keep)
            self.refresh()

    def forget(self, entry_id):
        """A history entry was deleted (None: all of them): the recent list drops it too (an m1… one: only there)."""
        keep = [e for e in self.history if entry_id is not None and entry_id not in (e.get("id"), e.get("mem"))]
        self.history.clear()
        self.history.extend(keep)
        self.store.touch()  # the History page redraws (its in-memory rows too)
        self.refresh()

    def cancel(self, keep_audio=False, session=None, why=None, slept=False):
        """Stop listening without transcribing or correcting anything more (menu → Cancel). In live
        modes what is already typed stays as it is. keep_audio: keep the recording in the recent list.
        session: only that dictation (a watcher's check may be stale by now). -> False if it stopped none, else
        "kept" (History on disk has it) or "stopped". why(kept): the notice of why it stopped (Accessibility).
        slept: sleep or lock stopped it — no notice (nobody sees the screen); History marks what it kept."""
        if self.recording_voice:
            return False
        with self.lock:
            if not self.recorder.active or (session is not None and session != self.session):
                return False
            stopped = self.session
            with self.note_lock:  # cancelled and let go in one step: a pass failing now is either still this
                live, self.live = self.live, None  # recording's (said with it) or cancelled (quiet), never between
                if live:
                    live.remembered = True  # the recent list is decided here (under the lock), not by the worker
                    live.cancel()  # first: a pass still running types nothing more
            try:
                audio = self.recorder.stop()
            except BaseException:
                if live and live.text.strip():  # what it typed is kept all the same (its recording never came)
                    live.saved, live.entry = self._remember(live.text.strip() + (f" {FAILED_TEXT}" if getattr(
                        live, "broke", False) else ""), None, live.language)
                self._close_failed(why(bool(live and getattr(live, "saved", False))) if why else "", slept)  # (its
                # live session already cancelled above; its words, if any, in History now: said so)
                raise
            self._unmute_others()
            self._sound("stop")
            text = live.text.strip(" ") if live else ""
            failed = getattr(live, "broke", False)
            if not text.strip():  # nothing typed yet (a Return you pressed is no text)
                text = ""
                if keep_audio and not self._silent(audio):  # History keeps it all the same, its recording too
                    text = FAILED_TEXT if failed else UNTRANSCRIBED  # (silent: nothing kept, no slot taken)
            elif failed:  # words typed before it failed: History says so after them
                text = f"{text.rstrip()} {FAILED_TEXT}"
            kept, entry = self._remember(text, audio if keep_audio else None,
                                         live.language if live else self.dictation_language) if text else (False, None)
            if live:  # a pass that fails after this adds its note to this entry (the worker, under the lock)
                live.entry, live.saved = entry, kept
            log.info("dictation cancelled")
            osd.hud("hide")
            with self.note_lock:  # its own reason goes (you cancelled it, or something else ended it: that is said)
                self._take_notes()
                if why:
                    self.notify(why(kept), of=stopped)
            if slept and entry is not None:
                self._mark_slept(entry=entry)
        self.refresh()
        return "kept" if kept else "stopped"  # kept: History on disk got it (its words or a note)

    def start_silence(self):
        """Seconds at the start of every recording returned as silence, so the start sound the
        microphone hears never becomes words (Settings → Developer → ASR → Listening). Sounds off: at most 0.1 s."""
        a = self.cfg["audio"]
        s = min(max(float(a.get("start_silence", 0.5)), 0.0), 1.0)
        return s if a.get("sounds", True) else min(s, NO_SOUND_START_S)

    def others(self):
        """Settings → General: "mute" every other sound, "pause" Music and Spotify, or "off"."""
        a = self.cfg["audio"]
        return a.get("others") or ("mute" if a.get("mute_while_dictating", True) else "off")

    def _mute_others(self, session):
        """Music from the speakers reaches the microphone and drowns your voice (e.g. Spotify).
        Only what we muted or paused is put back afterwards."""
        with self.lock:
            if session != self.session or not self.recorder.active:
                return
            asked_at = self.recorder.position()  # measured before the call: a slow one never eats speech
            if self.others() != "pause":
                if osd.output_muted(True) is False:
                    self.muted_others = True
                    self.mute_marker.touch()  # if we crash while muted, the next start unmutes
                    if self.music_at_start:
                        self._quiet_until(asked_at + int(MUTE_LAG_S * SAMPLE_RATE))
                return
        try:  # outside the lock: the first time, macOS asks before letting us control a player
            paused = osd.pause_players()
        except Exception:
            log.exception("pausing music players failed")
            return
        with self.lock:
            if session == self.session and self.recorder.active:
                self.paused_players = paused
                if paused and self.music_at_start:
                    self._quiet_until(asked_at + int(MUTE_LAG_S * SAMPLE_RATE))
            elif paused:  # the dictation ended meanwhile
                threading.Thread(target=osd.resume_players, args=(paused,), daemon=True).start()

    def _quiet_until(self, samples):
        """What the mic heard before this point is returned as silence: the start sound (always,
        see start_silence) and music playing until it was muted / paused (only when something was
        playing at the start, measured from when the mute was asked for — a slow pause
        (AppleScript) never silences your words). The longest wins."""
        silence_before = getattr(self.recorder, "silence_before", None)
        if silence_before:
            silence_before(samples)

    def _unmute_others(self):
        if self.muted_others or self.mute_marker.exists():
            if osd.output_muted(False) is not None:  # unmuted: done
                self.muted_others = False
                self.mute_marker.unlink(missing_ok=True)
                self.unmute_tries = 0
            else:  # macOS didn't answer: keep the marker, the next start or quit tries again
                log.warning("unmuting timed out; will try again")
        if self.paused_players:
            players, self.paused_players = self.paused_players, []
            threading.Thread(target=osd.resume_players, args=(players,), daemon=True).start()

    def _watch_focus(self, session, target):
        """While recording: moving to another app or text field stops the dictation, so nothing goes
        into the new place (the text stays in History). Twice in a row, 0.25 s apart, to ride
        out apps that briefly report something else."""
        misses = 0
        while session == self.session and self.recorder.active:
            time.sleep(0.25)
            misses = 0 if osd.same_target(target, osd.focus_target()) else misses + 1
            if misses >= 2 and session == self.session and self.recorder.active:
                log.info("focus moved to another app or field: stopping the dictation")
                self.focus_lost = True
                live = self.live
                if live:
                    live.freeze("you moved to another app or field")
                self.stop()
                return

    def _pill_levels(self, session):
        """While recording, the microphone's loudness to the pill every LEVEL_EVERY_S (its waveform):
        a number only. Not sent while the pill or its waveform is off."""
        while True:
            time.sleep(LEVEL_EVERY_S)
            if session != self.session or not self.recorder.active:
                return
            level = self.recorder.take_level()  # taken anyway, so turning it on starts from now
            p = self.cfg.get("pill", {})
            if p.get("enabled", True) is not False and p.get("waveform", True) is not False:
                osd.pill_level(level)

    def _watch_recording(self, session):
        """While recording, every 0.25 s:
        - the microphone: if it stopped delivering (unplugged, Bluetooth switching, lid closed) or
          sends pure digital silence (a muted headset), carry on with the system's current input
          once, then say so (notify: the pill's hint row now, again as the dictation ends; the menu);
        - live typing: if Accessibility stops working, end the dictation where it is (typing would vanish);
        - hold mode: if the key is no longer physically down (its key-up was lost while macOS had
          switched the keyboard hook off), stop as if it had been released."""
        switched = warned = False
        key = self.cfg["shortcut"]["keys"].split("+")[-1]
        while True:
            time.sleep(0.25)
            if self.live is not None and session == self.session and ax_dead():
                log.warning("accessibility stopped working mid-dictation: ending it where it is")
                self.cancel(keep_audio=True, session=session,  # what is typed stays (in History, if on)
                            why=lambda kept: AX_DEAD + " — the dictation ended" + (", the text is in History" if kept else ""))
                return
            with self.lock:
                if session != self.session or not self.recorder.active:
                    return
                ok, why = self.recorder.health()
                if not ok and not switched:
                    switched = True
                    try:
                        name = self.recorder.switch()
                        osd.pill_mic(name)
                        log.warning(f"microphone {why}: carrying on with {name}")
                        self.notify(f"Microphone {why} — switched to {name}", at_stop=False)  # (the pill's
                        # microphone label shows it too: about now, not the stop's notice)
                    except Exception as e:
                        log.exception("microphone switch failed: stopping the dictation")
                        self._say_at_stop(f"Microphone {why} and no other input — dictation stopped")
                        self._stop()  # what was recorded is finished as usual
                        return
                elif not ok and not warned:
                    warned = True
                    self.notify(f"The microphone is {why} — check System Settings → Sound → Input")
            if self.cfg["shortcut"]["mode"] == "hold" and osd.key_held(key) is False:
                time.sleep(0.15)  # the real key-up may just be on its way
                if session == self.session and self.recorder.active and osd.key_held(key) is False:
                    log.warning("hold mode: key no longer held but no key-up arrived; stopping")
                    if self.keyboard:
                        self.keyboard.reset()  # it still thinks the key is down
                    self.stop()
                    return

    def on_sleep(self):
        """The Mac is going to sleep or the screen locked (host: WAUDIO_DO sleep / locked): end
        a recording now — what is typed stays, nothing more is pasted later into whatever is in
        front after wake. The shortcut does nothing until wake / unlock."""
        with self.sleep_lock:  # first, all at once: the shortcut does nothing from now on, a start whose microphone
            self.locked, self.recheck_lock = True, False  # is opening gives up, a stop reading them sees neither or
            self.sleeps += 1  # both (none pastes after wake) — and what is recording or closing its microphone right
            stopping = self.stopping  # now is read in the same step a stop's close is marked done in (_stop): one or
            active = self.recorder.active and not self.recording_voice  # the other came first, never both, never
            live = self.live if active else stopping[1] if stopping else None  # neither (a voice sample: no dictation)
            number = self.recording_no  # (the dictation recording now: read here, not after the wait below)
        recording = active or stopping is not None  # (a stop from now on is the race below, never a lost one)
        self.driver.stop()  # nothing drives a Mac that nobody is at
        finishing = [s for s in self.running if not s.cancelled]  # sleep and lock both come: once is enough
        for s in finishing:  # all at once, the recording one too: no more typing (its recording is kept by
            s.slept = True   # whichever of cancel(), _stop, the worker or the lines below has it first — History
            s.cancel()       # marks it: sleep ended it)
        self.reader.stop()  # (reading aloud ends at once, not after a paste under way)
        with self.paste_lock:  # a queued paste checks the flags and pastes under it: one under way ends here, none
            pass               # starts after
        if any(s.dictation == self.session for s in finishing) and not recording:  # the newest one's work ends here,
            osd.hud("ended")  # silently: its pill goes, or a notice shown at its stop stays its time
        if recording:
            log.info("sleep or screen lock: cancelling the dictation")
            stopped = stopping[0] if stopping and not active else number  # (a start sleep aborts as its
            # microphone opens has a number of its own, never an older silent one's)
            try:
                ended = self.cancel(keep_audio=True, slept=True)  # no notice: History marks what it kept
            except Exception:  # its microphone failed to close: cancel left nothing behind
                log.exception("closing the microphone failed")
                return
            if live is None and self.live_of[0] == stopped:  # read as it started, before its live session was made
                live = self.live_of[1]
            if not ended and live is not None:  # a stop took the lock first: it handed the session its recording
                with self.lock:                 # (an Esc that came first did not: it kept it itself)
                    if live.final_audio is not None:
                        done = getattr(live, "remembered", False)  # the worker kept it first, already: its outcome
                        self._keep(live, live.final_audio, FAILED_TEXT if getattr(live, "broke", False)  # stands
                                   else UNTRANSCRIBED)
                        if not done:
                            self._mark_slept(live)
                        ended = True
                if ended:
                    osd.hud("ended")  # its work ends here
            # (a queued "When you stop" dictation: its transcription marks it; a silent one kept nothing)

    def on_wake(self):
        """Back from sleep or unlocked: the keyboard hook often dies across sleep, so make a new one.
        Waking onto the lock screen keeps the shortcut off until unlock."""
        self.locked = self.recheck_lock = osd.screen_locked() is True
        log.info(f"wake / unlock: restarting the keyboard listener{' (screen still locked)' if self.locked else ''}")
        self.start_keyboard()
        if not self.locked and ax_dead():
            log.warning("accessibility doesn't work after wake / unlock")
            self.notify(AX_DEAD, of=NO_DICTATION)

    def _time_warn(self, session, warn):
        if session == self.session and self.recorder.active:
            log.info(f"recording ends in {warn} s (max_seconds)")
            self._sound("warn")

    def _time_up(self, session):
        if session == self.session and self.recorder.active:
            log.info("recording reached max_seconds, stopping")
            s = int(self.cfg["audio"]["max_seconds"])
            limit = f"{s // 60}-minute" if s % 60 == 0 else f"{s}-second"
            self._say_at_stop(f"Stopped at the {limit} recording limit (Settings → Shortcut)")
            self.stop()

    def _say_at_stop(self, text):
        """Why the recording is being stopped (the limit, no microphone left): shown, read out and kept in the
        menu as it stops, as a message given while it recorded is — an empty result then adds nothing."""
        log.info(f"notice: {text}")
        with self.note_lock:
            if not self.unread_stays:  # a typing failure stays the stop's message (and the menu's)
                self.unread = text
                self.notice = (text, time.monotonic())

    def _stop(self):
        with self.sleep_lock:  # both read at once (a sleep between two reads would hand it the new count)
            sleeps = -1 if self.locked else self.sleeps  # before the microphone closes (it can take a while): a sleep
            # meanwhile counts; a stop during sleep itself (before its cancel) never pastes
        if sleeps == -1 and self.live:  # …nor types: its live session is cut off here (the worker keeps its recording)
            self.live.cancel()
        self.stopping = (self.session, self.live)  # a sleep while the microphone closes is still this one's to say
        try:
            audio = self.recorder.stop()
            with self.sleep_lock:  # closed, in one step with whether sleep began first (on_sleep reads the mark in
                self.stopping = None  # its own step): after this, a sleep finds it stopped (its own outcome stands)
                cut = sleeps == -1 or self.locked or self.sleeps != sleeps
        except BaseException:
            with self.sleep_lock:  # (as a close that worked: marked done in one step with its sleep check)
                self.stopping = None
                cut = sleeps == -1 or self.locked or self.sleeps != sleeps
            self._close_failed(slept=cut)  # (a sleep that saw it closing set its flags first: it is always seen here)
            # (it never closed: no stop under way for a later sleep to find, no recording collecting messages for a
            raise  # stop that won't come, no session left typing)
        live = self.live  # (cleared below, with its messages taken: a failure of its pass is either this stop's
        self._unmute_others()  # own reason, or told on its own after it — never in between)
        self._sound("stop")
        seconds = len(audio) / SAMPLE_RATE
        silent = not live and self._silent(audio)
        if live and getattr(live, "broke", False):  # it failed before this stop: its recording is kept here, before
            self._keep(live, audio, FAILED_TEXT)     # anything is said about it
        with self.note_lock:  # its own reason given while it recorded (its microphone closing too) is taken and its
            self.live = None  # notice shown at once: a message from now on comes after it
            own = self._take_notes()
            if own and live and own == getattr(live, "why", None):  # no room for the model: said while you spoke
                own += self._kept_words(getattr(live, "entry", None))
            if live and live in self.running and not getattr(live, "failed", False) and not live.cancelled:  # at once: a key pressed from now on is placed after all of this audio
                # the pill first: a short dictation is done as soon as it stops, and its "done" must come last
                osd.hud("loading" if not self.engine.loaded else "transcribing")
                live.working = True  # it drew its work: a sleep that cuts it off from here on ends that (_run_live)
                if own:
                    live.told = True  # before it can finish: an empty result adds nothing over the message below
                self.working.add(self.session)
                live.stop(audio)  # the live session finishes (and corrects) on the worker
            elif live:  # it failed while you spoke (its message follows), or sleep cut it off: nothing more from it
                live.final_audio = audio  # its recording, for History
                osd.hud("hide")
            shown = own and not getattr(live, "concluded", False) and not cut  # (sleep cut it: no notice, nobody
            if shown:  # sees the screen) said while you spoke: now a notice, read out (the microphone is off);
                osd.hud("notice", own)  # unless the session already told its outcome (that stands)
                self.notice = (own, time.monotonic())  # the menu keeps it 30 s from now, as the pill shows it
            elif silent and cut:
                osd.hud("hide")  # (nothing heard, nothing kept: the pill just goes)
            elif silent and not own:  # nothing heard, no reason of its own: said now
                self._caught_nothing(of=self.session)
        if shown:
            self.refresh()
        if live:
            return
        if silent:
            log.info(f"ignored recording: {seconds:.1f}s, too short or no speech"
                     + (f"; {self._levels(audio)}" if audio.size else ""))
            return  # (said above: "Didn't catch anything", or the message shown as you stopped says why)
        osd.hud("loading" if not self.engine.loaded else "transcribing")
        self.working.add(self.session)
        self.pending += 1  # under self.lock
        self.jobs.put(("transcribe", (audio, self.focus_lost, self.field, self.target_app, self.dictation_language,
                                      self.session, bool(own), sleeps, cut)))  # told: see _transcribe

    def _silent(self, audio):
        """Too short, too quiet or no speech: never transcribed (nor kept when its transcription failed)."""
        return (len(audio) / SAMPLE_RATE < MIN_SECONDS or not audio.size or float(np.abs(audio).max()) < SILENT_PEAK
                or not self._has_speech(audio))

    def _caught_nothing(self, ends=None, of=None):
        """A recording held no words: "Didn't catch anything"."""
        self.notify(NOTHING, ends=ends, of=of)

    def _keep(self, session, audio, note=FAILED_TEXT):
        """A live dictation that failed (note: FAILED_TEXT), or that sleep or lock cut off (UNTRANSCRIBED): History
        keeps what it typed so far, or the note, with its recording, so Transcribe again can still make it text.
        The caller holds self.lock: whoever comes first keeps it (once); a failure that comes after only adds its
        note to that entry. -> History on disk has it."""
        if getattr(session, "remembered", False):
            if note == FAILED_TEXT:
                self._note_failed(session)
            return getattr(session, "saved", False)
        text = session.text.strip()
        if not text and (audio is None or self._silent(audio)):
            return False  # nothing said (a tap of the key): nothing to keep (yet: a recording may still come)
        session.remembered = True
        session.saved, session.entry = self._remember(f"{text} {note}" if text and note == FAILED_TEXT else text or note,
                                                      audio, session.language, session.target)
        return session.saved

    def _note_failed(self, session):
        """A dictation already in History failed after it was kept (cancelled or cut off while a pass was running):
        its entry says so too (caller holds self.lock)."""
        e = getattr(session, "entry", None)
        if e is None or e["text"].endswith(FAILED_TEXT):
            return
        e["text"] = FAILED_TEXT if e["text"] == UNTRANSCRIBED else f"{e['text'].rstrip()} {FAILED_TEXT}"
        if e.get("id"):
            try:
                self.store.update(e["id"], e["text"])
            except Exception:
                log.exception("updating the history failed")
        self.store.touch()

    def speech_gate(self):
        """(quietest speech in dBFS, least seconds of speech): quieter or less is never transcribed, so
        a silent room can't turn into made-up words (Settings → Developer → ASR → Listening)."""
        a = self.cfg["audio"]
        def number(key, default, lo, hi):  # a hand-edited config.toml can hold anything
            try:
                v = float(a.get(key, default))
            except (TypeError, ValueError):
                v = default
            return min(max(v, lo), hi) if v == v else default  # NaN: the default
        return number("speech_floor_db", segments.SPEECH_FLOOR_DB, -70.0, -30.0), number("min_speech_s", segments.MIN_SPEECH_S, 0.1, 1.0)

    def _has_speech(self, audio):
        floor, least = self.speech_gate()
        return segments.has_speech(audio, SAMPLE_RATE, least, floor)

    def _levels(self, audio):
        lv = segments.levels(audio, SAMPLE_RATE, self.speech_gate()[0])
        return f"level peak {lv['peak_db']} dB, noise {lv['noise_db']} dB, speech {lv['speech_s']}s"

    def _sound(self, kind):
        """kind: start | stop | warn | error — the first two are chosen in Settings → General."""
        a = self.cfg["audio"]
        if a.get("sounds", True):
            name = {"start": a.get("start_sound", "Ping"), "stop": a.get("stop_sound", "Pop"), "warn": "Tink"}.get(kind, "Basso")
            osd.play(name, a.get("volume", 0.6))

    # ---------- worker (owns the engine) ----------
    def worker(self):
        priority.urgent_thread()  # dictation is waited for
        while (job := self.jobs.get()) is not None:
            kind, arg = job
            try:
                if kind == "load" and arg == "start":
                    self._load_at_start()
                elif kind == "load" and (not self.engine.loaded or self.engine.loaded_model != self.cfg["engine"]["model"]):
                    self.loading = True
                    self.refresh()
                    t = time.time()
                    self.engine.load()
                    log.info(f"model loaded in {time.time() - t:.1f}s: {self.cfg['engine']['model']}")
                elif kind == "unload":
                    self.engine.unload()
                    log.info("model unloaded")
                elif kind == "transcribe":
                    self._transcribe(arg)
                elif kind == "live":
                    self._run_live(arg)
                elif kind == "again":
                    self._transcribe_again(arg)
                elif kind == "voice":  # Settings → Speech: the words of a recorded voice sample
                    audio, holder, done = arg
                    try:
                        r = self.engine.transcribe(audio, script_name="as_is")
                        # the model's own words (raw: no spoken-command or number clean-up), unless
                        # it looped: then the trimmed text
                        words = re.sub(r"^language .*?<asr_text>", "", r.raw or "", flags=re.S)
                        words = re.sub(r"<[^<>]*>", "", words).strip()
                        holder["text"] = r.text if r.cut or not words else words
                    except Exception as e:
                        holder["error"] = str(e)
                    finally:
                        done.set()
                elif kind == "try-model":  # Settings → Model: test a model before switching to it
                    path, unload_current, holder, done = arg
                    try:
                        holder.update(self._try_model(path, unload_current))
                    except Exception as e:
                        holder.update(ok=False, why=str(e))
                    finally:
                        done.set()
                elif kind == "selftest":  # Run checks: the model writes back the Mac's test speech
                    audio, holder, done = arg
                    was = self.engine.loaded and self.engine.loaded_model == self.cfg["engine"]["model"]
                    try:
                        if not was:
                            self.loading = True
                            self.refresh()
                            self.engine.load()
                        r = self.engine.transcribe(audio, language="English", script_name="as_is")
                        holder.update(text=r.text, secs=r.secs)
                    except Exception as e:
                        holder["error"] = str(e)
                    finally:
                        self.loading = False
                        if not was:
                            self.engine.unload()  # loaded only for the test: as it was
                        done.set()
                elif kind == "busy":  # Developer → keyboard hook test: keep the model working
                    noise = np.random.default_rng(0).normal(0, 0.05, 6 * SAMPLE_RATE).astype(np.float32)
                    until = time.monotonic() + arg
                    while time.monotonic() < until:
                        self.engine.transcribe(noise)
                self.error = ""
            except Exception as e:
                why = refusal(e)  # no room for the model: that sentence is what the owner is told
                if why and kind == "load" and arg == "press":  # ahead of a dictation, whose own job tries again and
                    log.info(f"model not loaded at the key press: {why}")  # tells: one sound, one message
                else:
                    log.exception(f"{kind} failed")
                    self.error = why or f"{kind}: {e}"
                    self._sound("error")
                    with self.lock, self.note_lock:  # decided and said in one step: a stop takes its messages before or
                        if kind == "live":           # after (this order: _stop holds lock as it takes note_lock)
                            arg.failed = True  # a stop from now on doesn't wait for it
                            arg.concluded = self.live is not arg  # failed after its stop: that message stands (while
                            arg.why = why  # recording it goes to the hint row and is shown as you stop)
                        if (kind in ("transcribe", "live", "again") or why and kind == "load") \
                                and not getattr(arg, "cancelled", False):  # Esc, sleep: quiet
                            kept = (getattr(e, "kept", "") if kind == "transcribe" else
                                    self._kept_words(getattr(arg, "entry", None)) if kind == "live" else "")
                            self.notify(why + kept if why else "Transcribing failed — Settings → Troubleshoot",
                                        ends=arg[5] if kind == "transcribe" else getattr(arg, "dictation", None),
                                        of=NO_DICTATION if kind == "again" else None)
                            if kind == "live" and self.live is arg:  # while you speak: nothing more is typed, and the
                                self.unread_stays = True        # stop says so, whatever message comes after
            finally:
                self.loading = False
                if kind == "live":
                    try:
                        arg.output.close()
                    except Exception:
                        log.exception("restoring the clipboard failed")
                    if arg in self.running:
                        self.running.remove(arg)
                if kind in ("transcribe", "live", "again"):
                    with self.lock:  # (a failed start reads `working` under it)
                        self.pending -= 1
                        if kind != "again":
                            self.working.discard(arg[5] if kind == "transcribe" else getattr(arg, "dictation", None))
                self.refresh()

    def load_at_start(self):
        """Dictation and the voice, on their workers: the icon, keyboard and server don't wait."""
        if self.cfg["memory"].get("load_at_start", True):
            self.jobs.put(("load", "start"))

    def _load_at_start(self):
        """[memory] load_at_start: dictation, then the voice, as far as they fit without unloading anything."""
        try:
            path = self.cfg["engine"].get("model") or ""
            info = models.describe(Path(path).expanduser()) if path else None
            via = getattr(self.engine, "via", None)
            if via is not None and via.hub.settings.asr[:1] != ["mac"]:
                log.info("dictation model not loaded at start: dictation runs on another machine")
            elif not info or not info["runner"]:
                log.info("dictation model not loaded at start: none that runs here is chosen")
            elif not self.engine.loaded:
                self.loading = True
                self.refresh()
                t = time.time()
                with self.budget.background():
                    self.engine.load()
                log.info(f"model loaded in {time.time() - t:.1f}s: {path}")
        except NoRoom as e:
            log.info(f"dictation model not loaded at start: {e}")
        finally:
            self.loading = False
            self._load_voice_at_start()

    def _load_voice_at_start(self):
        """On the reader's own thread, after the dictation model (whose room is then already taken)."""
        model = str(self.cfg["read"].get("model") or "")
        if model and (Path(model).expanduser() / "config.json").is_file():
            self.reader.load(quietly=self.budget.background)
        else:
            log.info("voice model not loaded at start: none is chosen")

    def _run_live(self, session):
        self.last_used = time.monotonic()
        try:
            if not self.engine.loaded and not session.cancelled:
                self.engine.load()  # first dictation: the live words start once it is in
            text = session.run()
        except Exception:  # the model failed to load or to transcribe
            with self.lock:  # one of this, _stop, cancel() and on_sleep keeps its recording, the first; the others
                session.broke = True  # see the failure: a later keep says so, an earlier one gets the note
                if session.final_audio is not None or getattr(session, "remembered", False):  # stopped, or kept
                    self._keep(session, session.final_audio)                     # already; else _stop keeps it
            if session.cancelled and getattr(session, "working", False) and self._newest(session.dictation):
                osd.hud("ended")  # cut off (sleep) after its stop drew "transcribing", then failed: over all the same
            raise
        heard = getattr(session, "final_audio", None)
        log.info(f"live: {session.commit_at / SAMPLE_RATE:.1f}s audio -> {len(text)} chars, "
                 f"finished {time.time() - session.stopped_at:.2f}s after stop, sentences {getattr(session, 'sentences', 0)}"
                 + (f", language {session.language}" if getattr(session, "language", None) else "")
                 + (f", editing stopped: {session.frozen}" if session.frozen else "")
                 + (", cancelled" if session.cancelled else "")
                 + (f"; keys {' '.join(session.keys)}" if getattr(session, "keys", None) else "")
                 + (f"; {self._levels(heard)}" if heard is not None and len(heard) else ""))
        def cut_off():  # Cancel / sleep / lock: nothing more is typed, nothing more is said
            with self.lock:  # a stop under way (its microphone closing) hands it its recording first
                if session.final_audio is not None:  # (still recording: cancel() or on_sleep keeps it, with it)
                    self._keep(session, session.final_audio, UNTRANSCRIBED)
                if getattr(session, "slept", False) or self.locked:  # sleep or lock cut it off: History marks it
                    self._mark_slept(session)
            if getattr(session, "working", False) and self._newest(session.dictation):  # its stop drew "transcribing"
                # (sleep may have cut it off just before): over
                osd.hud("ended")  # (a notice of why — slept, locked — stays its time)
        stopped = lambda: session.cancelled or self.locked  # (sleep sets locked first, then cancels it)
        if session.cancelled:
            return cut_off()
        if not text.strip():  # no words (a Return you pressed is none)
            with self.paste_lock:  # said under it: a sleep (which waits for it) cuts it off before, or after
                if stopped():
                    return cut_off()
                if getattr(session, "told", False):  # the message shown as you stopped says why (silent microphone…)
                    if self._newest(session.dictation):
                        osd.hud("ended")
                else:
                    session.concluded = True
                    self._caught_nothing(ends=session.dictation)
            return
        with self.lock:  # once: sleep may have kept it as it cut it off (stop first), with less of it
            if getattr(session, "remembered", False):
                e = getattr(session, "entry", None)
                if e is not None and e["text"] != text.strip():
                    e["text"] = text.strip()
                    if e.get("id"):
                        try:
                            self.store.update(e["id"], e["text"])
                        except Exception:
                            log.exception("updating the history failed")
            else:
                session.remembered = True
                session.saved, session.entry = self._remember(text, session.final_audio, session.language, session.target)
        with self.paste_lock:  # its outcome and the space checked and given at once: a sleep (which waits for it) cuts
            if stopped():      # it off before — kept, said nothing more — or comes after
                return cut_off()
            if session.frozen:
                session.concluded = True
                self.notify(f"Stopped typing: {session.frozen} — the text is in History", ends=session.dictation)
                return
            if joiner(text) and session.rebase_at is None \
                    and session.out.focused_app() == session.target:  # not after a key of yours
                session.output.type_text(joiner(text))  # so the next dictation doesn't run on
            self._pill_done(session.dictation, "done", text)

    def _transcribe(self, job):
        audio, focus_lost, field, target, language, dictation, told, sleeps, cut = job
        self.last_used = time.monotonic()
        try:
            if not self.engine.loaded:
                self.engine.load()  # the indicator already says "Loading the dictation model…"
            if self._newest(dictation):  # a newer dictation keeps its pill
                osd.hud("transcribing")
            r = self.engine.transcribe(audio, language=language, strict=language is not None)
        except Exception as e:  # the model failed to load or to transcribe
            entry = self._remember(FAILED_TEXT, audio, language, app=target)[1]  # kept: Transcribe again can still
            e.kept = self._kept_words(entry)                                       # make it text
            raise
        log.info(f"{r.audio_s}s audio -> {len(r.text)} chars in {r.secs}s, language {r.language}"
                 + (", repeat loop cut" if r.cut else "") + (", ran to the token budget" if r.capped else "")
                 + f"; {self._levels(audio)}")
        if r.capped:
            self.notify(CAPPED, of=dictation)  # a message of the paste below (not pasted, copied…) says more and replaces it
        slept = lambda: self.locked or self.sleeps != sleeps  # the Mac slept or locked since its stop (even if unlocked)
        if not r.text:
            if cut or told or slept():  # sleep began since it recorded (nothing heard, nothing kept: no notice, nobody
                # sees the screen), or the message shown as you stopped says why (the microphone…): nothing over it
                if self._newest(dictation):
                    osd.hud("ended")
            else:
                self._caught_nothing(ends=dictation)
            return
        text = r.text + (" " if r.text[-1].isascii() else "")  # English runs on; not after 。，
        entry = self._remember(r.text, audio, r.language, app=target)[1]

        def not_pasted():  # no notice (nobody sees the screen): History marks it, the menu counts it
            self._mark_slept(entry=entry)
            if self._newest(dictation):
                osd.hud("ended")
        if slept():
            return not_pasted()
        moved = focus_lost or osd.focused_app() != target  # don't paste into another place
        nobox = not moved and (field == "none" or osd.focused_field() in ("none", "secure"))
        dead = not moved and not nobox and ax_dead()  # it died while you spoke: pasting would vanish
        with self.paste_lock:  # sleep checked last (after what is in front: locking may bring the login window — no
            if slept():        # move of yours), then done at once: a sleep or lock waits for it, never between
                said = None
            elif moved:
                said = "Not pasted: you moved to another app or field — the text is in History"
            elif nobox:
                osd.copy_text(r.text)
                said = "No text box in front — copied instead, press ⌘V to paste"
            elif dead:
                osd.copy_text(r.text)
                said = AX_DEAD + " — copied instead, the text is in History"
            else:
                osd.paste(text)
                said = ""
        if said is None:
            return not_pasted()
        if said:
            self.notify(said, ends=dictation)
            return
        self._pill_done(dictation, "done", r.text)

    def again(self, entry):
        """Settings → History → Transcribe again: the kept recording in one pass; the result goes to the
        clipboard (whatever is in front now may not be where you dictated)."""
        with self.lock:
            self.pending += 1
        self.jobs.put(("again", entry))
        self.refresh()

    def kept_recordings(self):
        """History ids whose recording is still kept (in memory), for Transcribe again. Recordings
        kept on disk (keep_audio) count as well: History.list marks those itself."""
        return {e["id"] for e in list(self.history) if e.get("id") and e.get("audio") is not None}

    def memory_entries(self):
        """Recent dictations History on disk doesn't have (History off, a failed write) whose recording is still
        kept here — the newest 3 and every one not yet text, until a restart: Settings → History lists them first, to copy or transcribe again.
        Newest first, as History.list's entries ("mem": true; their id is the recent list's m1, m2…)."""
        rows = []
        for e in reversed(list(self.history)):
            audio = e.get("audio")  # read once: a newer dictation may let it go meanwhile (_remember)
            if e.get("mem") and audio is not None and e["text"]:
                rows.append({"id": e["mem"], "t": e.get("t", time.time()), "text": e["text"], "lang": e.get("lang"),
                             "app": None, "secs": round(len(audio) / SAMPLE_RATE, 1), "audio": False, "again": True,
                             "mem": True, **({"note": e["note"]} if e.get("note") else {})})
        return rows

    def memory_entry(self, entry_id):
        return next((e for e in list(self.history) if entry_id and e.get("mem") == entry_id), None)

    def recording_entry(self, entry_id):
        """The entry to transcribe again: from the recent list (memory), else its recording on disk.
        None when neither has it."""
        entry = next((e for e in list(self.history) if entry_id in (e.get("id"), e.get("mem"))
                      and e.get("audio") is not None), None)
        if entry is None:
            audio = self.store.recording(entry_id)
            if audio is not None:
                entry = {"id": entry_id, "audio": audio}
        return entry

    def _transcribe_again(self, entry):
        if entry.get("audio") is None:
            return self.notify("That recording is no longer kept — only the newest 3 are, unless Keep recordings is on",
                               of=NO_DICTATION)
        r = self.engine.transcribe(entry["audio"])
        log.info(f"transcribed again: {r.audio_s}s audio -> {len(r.text)} chars")
        if not r.text:
            return self.notify("Transcribed again: nothing heard", of=NO_DICTATION)
        entry["text"] = r.text
        if entry.get("id"):
            self.store.update(entry["id"], r.text)
        self.store.touch()  # the History page redraws (an in-memory "Not saved" row has no disk change)
        osd.copy_text(r.text)
        self.notify("Transcribed again — copied, press ⌘V to paste", of=NO_DICTATION)

    def copy(self, text):
        osd.copy_text(text)
        self.notify("Copied — press ⌘V to paste", of=NO_DICTATION)

    def housekeeping(self):
        """Every second: notice newly granted permissions; every IDLE_CHECK_S seconds: the memory budget."""
        tick = 0
        while True:
            time.sleep(1)
            tick += 1
            if tick % 5 == 0:
                osd.run_on_main(osd.refresh_paste_key)  # keyboard layout APIs want the main thread
                if self.muted_others and not self.recorder.active and not self.driver.running and self.unmute_tries < 6:
                    self.unmute_tries += 1  # an earlier unmute timed out: try again, outside the lock
                    if osd.output_muted(False) is not None:
                        with self.lock:
                            if not self.recorder.active and not self.driver.running:
                                self.muted_others = False
                                self.mute_marker.unlink(missing_ok=True)
            if tick % 60 == 30 and (n := osd.tap_trouble(60)) >= 3:
                log.warning(f"macOS switched the keyboard hook off {n}× in the last minute (re-enabled each time)")
            if self.keyboard and tick % 2 == 0:
                ok, why = self.keyboard.health()
                if not ok:
                    log.warning(f"{why}; restarting the keyboard listener")
                    self.start_keyboard()
            if tick % 2 == 1:
                secure = osd.secure_input()
                if secure != self.secure:
                    self.secure = secure
                    log.info(f"secure input {'on, held by ' + (secure[1] or '?') if secure[0] else 'off'}")
                    self.refresh()
            self.check_permissions()
            if tick % IDLE_CHECK_S == 0:
                try:
                    self.budget.housekeeping()  # memory pressure, a lowered limit
                except Exception:
                    log.exception("the memory check failed")
            if tick % 3600 == 5:  # soon after start, then hourly
                self.prune_history()
            if tick % 60 == 0 and self.llm:
                self.llm.idle()

    # ---------- settings ----------
    def pill_spot(self, *words):
        """The host's `pill_spot <across> <down>`: saved like a setting from the page (same checks)."""
        try:
            if len(words) != 2:
                raise ValueError(words)
            self.server.api.set_setting("pill", "spot", [float(w) for w in words])
        except ValueError:
            log.warning("pill: the host sent a spot that isn't one")

    def place_pill(self, on):
        """Placing mode on / off (Settings → Pill → Place… / Done), only with the pill shown at a fixed spot."""
        on = bool(on) and self.cfg["pill"].get("enabled", True) and self.cfg["pill"].get("position") == "fixed"
        if on or self.pill_placing:
            osd.pill_place(on)
        self.pill_placing = on

    def pill_placed(self, *words):
        self.pill_placing = False

    # ---------- settings ----------
    def set_option(self, section, key, value):
        same = self.cfg.get(section, {}).get(key) == value
        self.cfg[section][key] = value
        config.set_value(section, key, value)
        private = section == "mac_driver" and isinstance(value, list)  # the owner's own words, apps and sites
        log.info(f"setting [{section}] {key} = {f'{len(value)} of them' if private else repr(value)}")
        if section == "shortcut" or (section, key) == ("read", "keys"):
            self.start_keyboard()
        if section == "mac_driver" and key in ("keys", "on"):
            if key == "on" and not value:
                self.driver.stop()
            self.start_keyboard()
            self.send_pill_style()
        if (section, key) == ("history", "keep_days"):
            self.prune_history()  # a shorter time applies now
        if (section, key) == ("read", "models_dir"):
            tts.forget_scans()
        if (section, key) == ("read", "model") and self.reader.loaded:
            self.reader.load()  # swaps to the new voice model
        if section in ("pill", "shortcut") or (section, key) == ("ui", "theme"):
            self.send_pill_style()  # the shortcut: the pill's Stop hint names it
            if self.pill_placing and (not self.cfg["pill"].get("enabled", True) or self.cfg["pill"].get("position") != "fixed"):
                self.place_pill(False)  # the pill switched off, or no longer at a fixed spot
        if (section, key) == ("engine", "model") and self.engine.loaded:
            self.jobs.put(("load", None))  # engine.load swaps to the new model
        if section == "hub" and not same:
            self.restart_hub()  # its routes, backends and port as saved now
        if section == "plugins" and not same:
            if key == "dirs" or self.plugins is None:
                self.restart_plugins()  # other folders: other plugins
            else:  # quiet hours, a cap, always-allow, idle stop: the running host takes them (its jobs go on)
                from .plugins.host import Policy
                self.plugins.policy = Policy.from_table(self.cfg.get("plugins"))
        self.refresh()

    def restart_hub(self):
        """The hub again, from [hub] as it is now: Waudio's own dictation and read-aloud back on this Mac's models
        first (the new hub routes them again). The plugin host is pointed at the new hub (its plugins' runs and
        tokens go on: the callers file is the same); only a new port, or a hub now off, starts the plugin host again."""
        with self.settings_lock:
            old_port = self.hub.port if self.hub is not None else None
            if self.hub is not None:
                self.hub.close()
            self.engine.via = None
            local = getattr(self.reader.engine, "local", None)
            if local is not None:
                self.reader.engine = local
            self.hub = hub_app.start(self, before=self.hub)
            if self.plugins is not None and self.hub is not None and self.hub.port == old_port:
                self.plugins.repoint(self.hub)
            else:
                self.restart_plugins()

    def restart_plugins(self):
        """The plugin host again, from [plugins] as it is now (its plugins start again on their next use)."""
        with self.settings_lock:
            if self.plugins is not None:
                self.plugins.close()
            self.plugins = plugin_app.start(self)

    def start_keyboard(self):
        with self.keyboard_lock:  # called from several threads (wake + unlock arrive together)
            if self.keyboard:
                self.keyboard.stop()
            s = self.cfg["shortcut"]
            extra = []
            read_keys = self.cfg["read"].get("keys", "")
            if read_keys:
                try:
                    rk = check(read_keys)[0]
                    if rk == check(s["keys"], s["mode"])[0]:
                        raise ValueError("it is the dictation shortcut too")
                    extra.append((rk, self.on_read, lambda: self.reader.active))  # Fn ×2 to read, one tap to pause or go on
                except Exception as e:
                    log.warning(f"read-aloud shortcut {read_keys!r} not used: {e}")
            drive = self.cfg["mac_driver"]
            if drive.get("on") and drive.get("keys"):
                try:
                    dk = check(drive["keys"])[0]
                    if dk == check(s["keys"], s["mode"])[0] or any(dk == check(e[0])[0] for e in extra):
                        raise ValueError("another shortcut uses it too")
                    extra.append((dk, self.driver.toggle, lambda: self.driver.running))
                except Exception as e:
                    log.warning(f"mac-driver shortcut {drive['keys']!r} not used: {e}")
            self.keyboard = Keyboard(s["keys"], s["mode"], self.on_shortcut, self.stop, s["double_tap_ms"], osd,
                                     extra=extra, single_when=lambda: self.recorder.active)  # one tap stops
            self.keyboard.on_user_key = self.user_key
            self.keyboard.start()

    def user_key(self, key):
        """A key you typed (keyboard hook thread): every live session still typing or correcting
        hears it, so none Backspaces into your text. Esc also stops reading aloud (and still
        reaches the app in front)."""
        if key == "globe":  # the 🌐 key's own event (with every Fn tap): not typing. Unnamed keys
            return          # (None: Backspace, arrows…) still count as typing
        if key == "escape" and self.reader.active:
            threading.Thread(target=self.reader.stop, daemon=True).start()
        if key == "escape" and self.recorder.active and not self.recording_voice:
            self.escape_dictation()
        self.driver.user_key(key)
        for s in list(self.running):
            s.user_typed(key)

    def escape_dictation(self):
        """Esc while dictating cancels it (the recording kept in History); from ESC_GUARD_S on only a
        second Esc within ESC_AGAIN_S does, and the pill says so. Esc still reaches the app in front."""
        now = time.monotonic()
        if self.recorder.seconds() < ESC_GUARD_S or now - self.esc_at < ESC_AGAIN_S:
            self.esc_at = 0.0
            threading.Thread(target=self.cancel, kwargs={"keep_audio": True}, daemon=True).start()
        else:
            self.esc_at = now
            osd.pill_hint("Esc again to cancel")

    def pause_shortcut(self, paused):
        if self.keyboard:
            self.keyboard.paused = paused

    def open_settings(self, pane=""):
        url = self.server.url(pane)
        if HOSTED:
            osd.say(f"WAUDIO_SETTINGS={url}")  # the host opens its own window
        else:
            osd.open_path(url)

    def _mic_stuck(self, wait_s=60):
        """Stopping the microphone hung (microphone.py): finish what is being typed, then restart the
        engine — only a fresh process frees the microphone."""
        try:
            self._sound("error")
            until = time.monotonic() + wait_s
            while time.monotonic() < until:
                if self.lock.acquire(timeout=1):  # never wait on the lock for good: the cap holds
                    try:
                        busy = self.pending or self.running or self.recording_voice
                    finally:
                        self.lock.release()
                    if not busy:
                        break
                time.sleep(0.2)
            self.stuck_marker.parent.mkdir(parents=True, exist_ok=True)
            self.stuck_marker.write_text("1")
        except Exception:
            log.exception("before restarting for the stuck microphone")
        self.restart()

    def run_checks(self, heavy=True):
        """Troubleshoot → Run checks (heavy: also the model test and the microphone); at start, the light
        ones. One run at a time; the results stay until the next run."""
        if not self.checks_lock.acquire(blocking=False):
            return False
        self.checks.update(running=True, heavy=heavy)
        self.refresh()
        try:
            results = checks.run(self, heavy)
            self.check_problems = [r for r in results if r["level"] != health.GREEN]
            self.checks.update(results=results, at=time.time())
            bad = [f"{r['id']} {r['level']}" for r in self.check_problems]
            log.info(f"checks ({'all' if heavy else 'light'}): {', '.join(bad) or 'all green'}")
        finally:
            self.checks["running"] = False
            self.checks_lock.release()
            self.refresh()
        return True

    def test_model(self, audio, timeout=300):
        """The model test: transcribe `audio` on the worker (it loads the model if needed) -> (text, seconds)."""
        holder, done = {}, threading.Event()
        self.jobs.put(("selftest", (audio, holder, done)))
        if not done.wait(timeout):
            raise TimeoutError("the model didn't answer")
        if "error" in holder:
            raise RuntimeError(holder["error"])
        return holder["text"], holder["secs"]

    def try_model(self, path, unload_current=False, timeout=600):
        """Settings → Model: test a model before switching to it (on the worker) -> {"ok": True, "name",
        "secs"}, {"ok": False, "why"}, or {"ok": False, "needs_unload": True, "why"} when it fits in
        memory only without the current model (ask, then call again with unload_current)."""
        holder, done = {}, threading.Event()
        self.jobs.put(("try-model", (path, unload_current, holder, done)))
        if not done.wait(timeout):
            return {"ok": False, "why": "the test took too long"}
        return holder

    def _try_model(self, path, unload_current):
        """Check the files and memory, load it beside the current model, run the test sentence. Only if
        it passes does it become the model (the current one is closed); on any failure the current
        model and the setting stay as they were (reloaded if it had to make room)."""
        folder = Path(path).expanduser()
        info = models.describe(folder)
        if not info:
            return {"ok": False, "why": f"{folder.name} is not a model folder"}
        if not info["runner"]:
            return {"ok": False, "why": info["unusable_reason"]}
        if (why := checks.weights_problem(folder)):
            return {"ok": False, "why": f"{info['name']}: {why} — download it again"}
        was = self.engine.loaded
        need = estimate(folder)
        try:  # beside the current model first; other idle models may go to make room
            room = self.budget.take("trial", need, info["name"], keep=("asr",))
        except NoRoom as e:
            if was and not unload_current:
                return {"ok": False, "needs_unload": True, "why": f"{info['name']} doesn't fit beside the current model: {e.detail}"}
            self.engine.unload()
            try:
                room = self.budget.take("trial", need, info["name"], unloaded=was)
            except NoRoom as e:
                self._back_to(was)
                return {"ok": False, "why": str(e)}
        try:
            result = self._trial(info, folder)
        finally:
            self.budget.done(room)  # before the current model comes back: it needs the trial's room
        if not result["ok"]:
            self._back_to(was)
        return result

    def _trial(self, info, folder):
        """The test itself, its room reserved (_try_model)."""
        trial = Engine({**self.cfg["engine"], "model": info["path"], "backend": info["runner"], "hotwords": []}, {})
        try:
            speech, note = osd.speak_audio(checks.TEST_SENTENCE), ""
        except Exception as e:  # the Mac can't make the test sentence: still load it and run it on silence
            speech, note = np.zeros(SAMPLE_RATE, np.float32), f"loaded and ran, but not tested on speech ({e})"
        ours = (f"Testing {info['name']}…", time.monotonic())
        self.loading, self.notice = True, ours
        self.refresh()
        try:
            trial.load()
            r = trial.transcribe(speech, language="English", script_name="as_is")
        except Exception as e:
            trial.unload()
            return {"ok": False, "why": f"{info['name']} failed to run: {e}"}
        finally:
            self.loading = False
            if self.notice is ours:
                self.notice = ("", 0.0)
            self.refresh()
        if not note and not checks.heard(r.text):
            trial.unload()
            return {"ok": False, "why": f"{info['name']} heard “{r.text.strip()[:80]}” for “{checks.TEST_SENTENCE}”"}
        self.engine.unload()  # the tested model takes the current one's place, already loaded
        self.cfg["engine"].update(model=info["path"], backend=info["runner"])  # saved by the caller (Api.try_model)
        self.engine.runner, self.engine.loaded_model = trial.runner, info["path"]
        log.info(f"model tested and chosen in {r.secs:.1f}s: {info['path']}" + (f" ({note})" if note else ""))
        return {"ok": True, "name": info["name"], "secs": r.secs, "note": note}

    def _back_to(self, was_loaded):
        """After a failed test: the current model loaded again if it was."""
        if was_loaded and not self.engine.loaded:
            try:
                self.engine.load(unloaded=True)
            except Exception:  # the test's own reason is what is told; the next dictation tries again
                log.exception("the current model couldn't be loaded again after the test")

    def opening_pane(self):
        """At start: the light checks first (quick: files, memory, the bridge), so a red only they can
        see (a model file cut short) also opens Settings where it's fixed -> that pane, or None."""
        self.run_checks(heavy=False)
        return self.first_pane()

    def first_pane(self):
        """Where the first red problem is fixed (Settings opens there at start: its pane, or the page
        of it its fix opens, e.g. model/asr), or None."""
        red = [p for p in health.problems(self) if p["level"] == health.RED]
        if not red:
            return None
        return red[0]["fix"]["arg"] if red[0]["fix"]["do"] == "pane" else red[0]["pane"]

    def check_permissions(self):
        """Notice permissions granted or taken away. Accessibility granted while running doesn't reach
        the key listener (this process's trust is read when it starts), so offer a restart."""
        missing = [n for n, ok in osd.permissions().items() if ok is False]
        if missing == self.missing:
            return
        log.info(f"permissions missing: {missing or 'none'}")
        regained = set(self.missing) - set(missing)
        self.missing = missing
        if "accessibility" in regained and not self.offering.is_set():  # one dialog at a time
            self.offering.set()
            threading.Thread(target=self.offer_restart, daemon=True, name="offer-restart").start()
        self.refresh()

    def offer_restart(self):
        try:
            if osd.ask_restart(f"{NAME} needs to restart to use the permission you just gave it."):
                self.restart()
            else:
                log.info("restart for the new permission: later (the shortcut works after the next start)")
                self.restart_needed = True  # red until then (health.py)
                self.refresh()
        finally:
            self.offering.clear()

    def restart_soon(self):
        timer = threading.Timer(0.3, self.restart)  # let the API reply first
        timer.daemon = True
        timer.start()

    def restart(self):
        log.info("restarting")
        self.driver.close()
        if self.keyboard:
            self.keyboard.stop()
        if HOSTED:  # the host starts a fresh backend; exec-in-place would lose the menu-bar icon
            self.server.stop()
            logging.shutdown()
            os._exit(osd.RESTART_CODE)
        os.execv(sys.executable, [sys.executable, "-m", "waudio"])

    def quit(self):
        if self._quitting:  # the menu's Quit and the host's closed pipe may both come
            return
        self._quitting = True
        log.info("quit")
        self.driver.close()
        if self.llm:
            try:
                self.llm.unload()
            except Exception:
                log.exception("unloading the language model failed")
        self.harness.stop()
        self.reader.close()
        self._unmute_others()
        if self.keyboard:
            self.keyboard.stop()
        self.jobs.put(None)
        self.server.stop()
        self.api_socket.close()
        self.links.close()
        if self.plugins is not None:
            self.plugins.close()
        if self.hub is not None:
            self.hub.close()
        self.icon.stop()
        if not self.icon_running.is_set():  # pystray isn't running yet (the host went in that gap): stop() did nothing
            log.info("quit before the menu-bar icon ran: ending the process")
            os._exit(0)

    def model_memory(self):
        """{"asr", "tts", "ocr", "llm"}: the resident memory (GB) of each loaded model's worker process (the language
        model's own word for it), None when that model isn't loaded (or runs in this process, as a test's stand-in does)."""
        def gb(worker):
            if worker is None or not getattr(worker, "alive", False) or not getattr(worker, "pid", None):
                return None
            try:
                import psutil
                return round(psutil.Process(worker.pid).memory_info().rss / 1e9, 2)
            except Exception:
                return None
        return {"asr": gb(getattr(getattr(self.engine, "runner", None), "worker", None)) if self.engine.loaded else None,
                "tts": gb(getattr(self.reader.engine, "worker", None)) if self.reader.resident else None,
                "ocr": gb(getattr(getattr(self._hub_pages(), "_ocr", None), "worker", None)),
                "llm": self.llm.memory_gb if self.llm and self.llm.loaded else None}

    def _hub_pages(self):
        """This Mac's models as the hub uses them (its page reader lives there), or None without a hub."""
        hub = getattr(self, "hub", None)
        adapter = getattr(hub, "adapter", None)
        return adapter if hasattr(adapter, "unload_ocr") else None

    def unload_all(self):
        """Every loaded model goes (dictation and voice; a reading stops first): their workers end and
        give the memory back. Each loads again on first use."""
        self.driver.stop()
        if self.llm and self.llm.loaded:
            threading.Thread(target=self.llm.unload, daemon=True).start()
        if self.reader.active:
            self.reader.stop(keep=False)  # (its speaker closes as it ends, not kept on)
        if self.reader.resident:
            self.reader.unload()
        sound.release_kept()  # the speaker kept on after a reading goes too
        if self.engine.loaded:
            self.jobs.put(("unload", None))
        if self._hub_pages() is not None:
            self._hub_pages().unload_ocr()
        log.info("all models unloaded (menu)")

    def unload_label(self):
        """The menu's unload item, with what it frees when the workers' memory is known."""
        free = sum(gb for gb in self.model_memory().values() if gb)
        return f"Unload all (free {free:.1f} GB)" if free else "Unload all"

    @staticmethod
    def _keys(table):
        """A shortcut as a menu row ends with it, or "" when none is set."""
        try:
            return f"  ({describe(table['keys'], osd.MAC)})" if table.get("keys") else ""
        except Exception:
            return ""

    def menu_status(self):
        """The menu's first line: status_text(), without the shortcut the row below shows."""
        text = self.status_text()
        return "Ready" if text.startswith("Ready — ") or text == UNLOADED else text

    def last_dictation(self):
        """The newest dictation's words, or "" (one that failed or was cut off before any word has none)."""
        for e in reversed(list(self.history)):
            text = (e.get("text") or "").removesuffix(FAILED_TEXT).removesuffix(UNTRANSCRIBED).strip()
            if text:
                return text
        return ""

    def copy_last(self):
        text = self.last_dictation()
        if text:
            osd.copy_text(text)
            self.notify("Copied — press ⌘V to paste" if osd.MAC else "Copied — press Ctrl+V to paste", of=NO_DICTATION)

    def _read_selection(self):
        time.sleep(MENU_GONE_S)  # the menu closes, and the app you were in has its selection again
        self.on_read()

    def _models(self):
        """The menu's Models rows: (name, loaded, loading, its memory's key, load or None, unload, may be clicked)."""
        pages, llm = self._hub_pages(), self.llm
        busy = lambda key: bool(pages and hasattr(pages, "in_use") and pages.in_use(key))  # by another program
        rows = [("Dictation", self.engine.loaded, self.loading, "asr", lambda: self.jobs.put(("load", None)),
                 lambda: self.jobs.put(("unload", None)), not (self.loading or self.recorder.active or self.pending or self.driver.running or busy("asr"))),
                ("Reading aloud", self.reader.resident, self.reader.loading, "tts", self.reader.load, self.reader.unload,
                 not (self.reader.loading or self.reader.active or busy("tts"))
                 and bool(self.reader.resident or self.cfg["read"].get("model")))]
        if pages:
            rows.append(("Reading pages", bool(pages.ocr_loaded), False, "ocr", None, pages.unload_ocr,
                         bool(pages.ocr_loaded) and not busy("ocr")))
        if llm:
            rows.append(("Language model for mac-driver", llm.loaded, llm.loading, "llm", self._load_llm, llm.unload,
                         not self.driver.running and bool(llm.loaded or llm.loading or self.cfg["llm"].get("model"))))
        return rows

    def _load_llm(self):
        try:
            self.llm.load()
        except Exception as e:  # its own words: no engine, no model, too little memory
            log.warning(f"the language model didn't load: {e}")
            self._sound("error")
            self.notify(str(e), of=NO_DICTATION)

    def _model_row(self, name):
        row = lambda: next((r for r in self._models() if r[0] == name), None)

        def text(item):
            _, loaded, loading, key, *_ = row() or (name, False, False, "", None)
            gb = self.model_memory().get(key) if loaded else None
            return name + (": loading…" if loading else f": {gb:.1f} GB" if gb else "")

        def click():
            _, loaded, loading, _, load, unload, usable = row() or (None,) * 7
            if usable and (do := unload if loaded or loading else load):
                threading.Thread(target=do, daemon=True).start()  # may wait for the model: never on the menu's thread
        return pystray.MenuItem(text, action(click), checked=lambda item: bool((row() or (0, 0))[1]),
                                visible=lambda item: row() is not None, enabled=lambda item: bool((row() or (0,) * 7)[6]))

    def menu(self):
        """What is used from the menu bar; the rest is in Settings. The rows stay where they are and change their words
        (Start / Stop, Read / Pause / Go on); more rows only while there is something to cancel, stop or see to. The status
        line opens Troubleshoot when something is wrong (it shows the worst problem then)."""
        M, S = pystray.MenuItem, pystray.Menu.SEPARATOR
        wrong = lambda item: self.shown_problem() is not None  # it shows a problem: a click opens the fix
        thread = lambda fn, **kw: action(lambda: threading.Thread(target=fn, kwargs=kw, daemon=True).start())

        def reading():
            if self.reader.active:
                return self.reader.resume() if self.reader.paused else self.reader.pause()
            threading.Thread(target=self._read_selection, daemon=True).start()  # it waits, and may press ⌘C

        def any_model(item):
            return any(loaded for _, loaded, *_ in self._models())
        return pystray.Menu(
            M(lambda item: self.menu_status() + (" — fix…" if wrong(item) else ""),
              action(self.open_settings, "troubleshoot"), enabled=wrong),
            M(lambda item: f"⚠ {self.slept_count} dictation{'' if self.slept_count == 1 else 's'} cut off by sleep "
              "— History…", action(self.open_settings, "history"),
              visible=lambda item: self.slept_count > 0),
            S,
            M(lambda item: ("Stop dictation" if self.recorder.active else "Start dictation") + self._keys(self.cfg["shortcut"]),
              action(self.toggle), default=True),
            M(lambda item: ("Read selected text" if not self.reader.active else "Go on reading" if self.reader.paused
                            else "Pause reading") + self._keys(self.cfg["read"]), action(reading)),
            M(lambda item: ("Stop mac-driver" if self.driver.running else "Start mac-driver") + self._keys(self.cfg["mac_driver"]),
              thread(self.driver.toggle),  # (its start opens the microphone and asks the app: not on the menu's thread)
              visible=lambda item: self.driver.running or bool(osd.MAC and self.cfg["mac_driver"].get("on"))),
            # below the three that stay where they are: only while there is something to cancel, stop or read again
            M("Cancel dictation: type nothing more",  # keep_audio: in History, as Esc — saved off the menu's thread, as Esc
              thread(self.cancel, keep_audio=True), visible=lambda item: self.recorder.active),
            M("Stop reading  (Esc)", action(self.reader.stop), visible=lambda item: self.reader.active),
            M("Read again", action(self.read_again),
              visible=lambda item: bool(self.reader.last_text) and not self.reader.active),
            S,
            M("Copy last dictation", action(self.copy_last), enabled=lambda item: bool(self.last_dictation())),
            M("History…", action(self.open_settings, "history")),
            M("Models", pystray.Menu(
                *(self._model_row(name) for name in ("Dictation", "Reading aloud", "Reading pages", "Language model for mac-driver")),
                S,
                M(lambda item: self.unload_label(), thread(self.unload_all), enabled=any_model),
                S,
                M(f"{NAME} v{__version__}", None, enabled=False))),
            S,
            M("Settings…", action(self.open_settings)),
            M("Restart", action(self.restart)),
            M(f"Quit {NAME}", action(self.quit)),
        )

    def run(self):
        osd.prepare_tray()
        self.missing = osd.request_permissions()
        if self.missing:
            log.warning(f"missing permissions: {self.missing}")
        self.icon = pystray.Icon(NAME, icon_image("loading"), NAME, self.menu())
        osd.run_on_main(osd.refresh_paste_key)  # runs once the main loop starts
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.housekeeping, daemon=True).start()
        self.start_keyboard()
        try:
            self.api_socket.start()
        except OSError as e:
            log.warning(f"API socket unavailable ({e}); other programs and the browser can't reach {NAME}")
        self.hub = hub_app.start(self)  # also puts Waudio's own dictation and read-aloud on its routes
        self.plugins = plugin_app.start(self)
        self.load_at_start()
        if HOSTED:
            osd.say(f"WAUDIO_URL={self.server.url()}")  # host re-points an open window
            osd.HOST_COMMANDS["open_settings"] = self.open_settings   # app opened again while running
            osd.HOST_COMMANDS.update(sleep=self.on_sleep, locked=self.on_sleep,
                                     wake=self.on_wake, unlocked=self.on_wake,
                                     read=self.read_text, stop_reading=self.reader.stop,
                                     host_gone=lambda: osd.run_on_main(self.quit))  # the app's pipe closed: quit like the menu's Quit, on the main thread
            osd.HOST_COMMANDS_READY.set()  # a Service sent before this now runs
            self.send_pill_style()
        if (pane := self.opening_pane()):
            self.open_settings(pane)  # something blocks dictation: open where it's fixed
        self.icon.run(setup=self._icon_ready)


def setup_logging():
    d = osd.log_dir()
    d.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for h in (RotatingFileHandler(d / LOG_FILE, maxBytes=1_000_000, backupCount=3), logging.StreamHandler()):
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)
    from .worker import client
    client.CRASH_DIR = d  # model workers leave a crash trace beside the log (only the app itself, not a test)


def main():
    moved = osd.migrate()  # before the log opens: the old logs folder may become this one
    setup_logging()
    for m in moved:
        log.info(f"moved from the old name: {m}")
    log.info(f"{NAME} {__version__} starting (python {sys.executable}, hosted={HOSTED})")
    App().run()
