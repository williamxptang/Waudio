"""The app's side of mac-driver, and the only thing the app talks to: its shortcut starts and ends a session, the pill
shows it the whole time, other sound is muted as in dictation, and every way it ends puts the sound and the microphone
back. The session and its parts are imported when one starts, so the app runs without them."""
import logging, threading, time

from .. import platforms as osd
from ..engine import keyboard_choice, segments
from ..input.shortcut import describe

NAME_IT = "mac-driver"
BUSY = f"{NAME_IT} is listening: press its shortcut to end it"
LATIN = ("English", "French", "German", "Spanish", "Portuguese", "Italian", "Dutch")  # languages written in Latin letters
ESC_AGAIN_S = 0.6     # a second Esc within this ends the session
ASK_S = 30            # an unanswered question is a No
WORDS = {"loading": "Loading", "listening": "Listening", "hearing": "Listening", "thinking": "Thinking",
         "acting": "Doing", "showing": "Showing", "asking": "Asking", "said": "Answer", "trouble": "Problem"}
MESSAGES = ("said", "asking", "trouble")  # a long one keeps its start (the owner's words keep their end)
TEXT_MAX = 200        # characters of words or answer sent to the pill
TICK_S = 0.08         # one bar of the pill's waveform
REDRAW_S = 5.0        # the pill's line sent again: the host drops a pill nobody keeps up
ALLOWED_EVERY_S = 5.0  # whether it may see pictures is asked at most this often

log = logging.getLogger("waudio")


class Refused(Exception):
    """Why a session can't start, in words for the owner."""


class _Run:
    """One session."""

    def __init__(self):
        self.state, self.text = "loading", ""
        self.session = self.ears = None
        self.mic = self.over = self.awake = False
        self.asks = None                     # the title of its question, once it has asked one
        self.esc_at = float("-inf")
        self.done = threading.Event()


class Driver:
    def __init__(self, app):
        self.app = app
        self.run = None
        self.problem = ""
        self.lock = threading.RLock()        # start and stop, one at a time
        self.draw_lock = threading.Lock()    # no line of a session after its "ended"
        self.sound_lock = threading.Lock()   # no player paused after the sounds were put back
        self._eyes = None
        self.picture_allowed = None          # the last answer (snapshot() never waits for one)
        self.allowed_at = float("-inf")

    @property
    def running(self):
        return self.run is not None

    def label(self):
        try:
            return describe(self.app.cfg["mac_driver"].get("keys", ""), osd.MAC)
        except Exception:
            return "its shortcut"

    def eyes(self):
        if self._eyes is None:
            from .eyes import Eyes
            self._eyes = Eyes()
        return self._eyes

    def ask_picture(self):
        """Settings → mac-driver: the owner asks to let it see pictures."""
        if not osd.MAC:
            return
        self.eyes().ask_picture()

    def snapshot(self):
        run = self.run
        if self._eyes is not None and osd.HOSTED and time.monotonic() - self.allowed_at >= ALLOWED_EVERY_S:
            self.allowed_at = time.monotonic()
            threading.Thread(target=self._ask_allowed, daemon=True).start()
        return {"running": run is not None, "state": run.state if run else "off", "problem": self.problem,
                "label": self.label(), "show_only": self.app.cfg["mac_driver"].get("show_only", True),
                "picture_allowed": self.picture_allowed}

    def _ask_allowed(self):
        try:
            self.picture_allowed = self._eyes.picture_allowed()
        except Exception:
            log.exception("mac-driver: asking about pictures failed")

    def toggle(self):
        with self.lock:
            self.stop() if self.running else self.start()

    # ---------- start ----------
    def start(self):
        """-> True when a session runs."""
        with self.lock:
            if self.run:
                return True
            if not self.app.cfg["mac_driver"].get("on") or self.app.is_locked():
                log.info("mac-driver not started: switched off, or the Mac is locked")
                return False
            run = _Run()
            try:
                self._check(run)
                self._open(run)
            except Exception as e:
                why = self._why(e)
                self._close(run)
                self.problem = why
                self.app._sound("error")
                self.app.notify(why, of=0)
                return False
            self.problem = ""
        log.info("mac-driver started")
        self.app.refresh()
        return True

    def _why(self, error):
        from . import Trouble
        if isinstance(error, (Refused, Trouble)):
            return str(error)
        log.error("mac-driver couldn't start", exc_info=error)
        if isinstance(error, ImportError):
            return f"A part of {NAME_IT} is missing"
        return f"{NAME_IT} couldn't start — Settings → Troubleshoot"

    def _check(self, run):
        """What must hold before anything is opened; the session then holds the microphone (app.mic_lock)."""
        app = self.app
        if not osd.MAC:
            raise Refused(f"{NAME_IT} only works on a Mac for now")
        if getattr(osd, "ax_works", lambda: None)() is False:
            raise Refused(f"Accessibility isn't working, so {NAME_IT} can't use the Mac — Settings → Permissions")
        if app.llm is None:
            raise Refused(f"The language model part of {NAME_IT} is missing")
        if app.recorder.stuck:
            raise Refused("The microphone got stuck — try again in a moment")

        def take():
            if app.recorder.active or app.starting:
                raise Refused(f"Stop dictating first, then start {NAME_IT}")
            if app.pending or app.running:
                raise Refused("Dictation is still finishing — press again in a moment")
            if app.recording_voice:
                raise Refused("Finish recording the voice sample first")
            return app.mic_lock.acquire(blocking=False)

        # Lock order: self.lock, then app.lock. No caller of stop() or toggle() holds app.lock (menu, pill, sleep, quit).
        with app.lock:  # a dictation starts under it too, and a reading: never both
            got = app.claim_mic(take)
            if isinstance(got, str):
                raise Refused(f"The microphone is in use by {got} — press again when it's done")
            if not got:
                raise Refused("Checking the microphone — press again in a second")
            run.mic = True
            self.run = run  # from here on dictation and reading aloud stay away

    def _open(self, run):
        from .ears import Ears
        from .hands import Hands
        from . import rules
        from .options import option
        from .session import Session
        app = self.app
        eyes, table = self.eyes(), app.cfg["mac_driver"]
        app.reader.stop()  # the microphone must not hear the speakers
        app._read_keyboard()
        language = keyboard_choice(osd.keyboard_language(), app.cfg["engine"])
        segments.USE_VAD = app.cfg["audio"].get("vad", True) is not False
        eyes.leave = rules.never_ids(table)
        run.session = Session(app.llm, eyes, Hands(lambda bundle: not rules.never_app(bundle, "", table)),
                              lambda title, text: self._ask(run, title, text), lambda state, text="": self.tell(run, state, text), table,
                              limit=option(app.cfg["llm"], "context_tokens"))
        floor, least = app.speech_gate()
        run.ears = Ears(self._transcribe(language), lambda heard: None if run.over else run.session.heard(heard),
                        {"speech_floor_db": floor, "min_speech_s": least}, language=language,
                        rollback=getattr(app.engine, "rollback", None),
                        say=lambda text: self._say(run, text), lost=lambda text: self._end_later(run, text))
        run.ears.mic.on_stuck = app._mic_stuck
        run.state = "listening" if app.llm.loaded else "loading"
        self._draw(run)
        self._quiet_others(run)  # before the microphone opens: music would be heard as words
        run.ears.start()
        if not app.engine.loaded and not app.loading:
            app.jobs.put(("load", None))  # while the owner starts to speak
        osd.pill_mic(run.ears.device)
        if hasattr(osd, "end_ask"):
            run.session.unask = lambda: osd.end_ask(run.asks)
        eyes.watch(run.session.owner)
        run.session.start()
        threading.Thread(target=self._watch, args=(run,), daemon=True, name="driver-watch").start()

    def _transcribe(self, language):
        """Engine.transcribe for the ears: the words as heard (your script and replacements), with the spoken
        punctuation commands off, so "new line" stays words, and without hints: a model can print its hints instead of
        the speech, and here words are orders. Always on this Mac's own model, wherever the hub sends dictation. With
        several languages set it is the one heard, of those and, beside Chinese, Cantonese; another one is a mishearing
        (short Cantonese passes for Thai): then heard again as yours."""
        engine, strict = self.app.engine, language is not None

        def transcribe(audio, language=None, **how):
            yours = engine.ranked_languages()
            if len(yours) > 1 and "Chinese" in yours:  # (one language: the engine keeps to it by itself)
                yours = [*yours, "Cantonese"]
            how = {**how, "strict": strict, "commands": False, "context": "", "here": True}
            r = engine.transcribe(audio, language=language or ("auto" if len(yours) != 1 else None), **how)
            if language is None and len(yours) > 1 and r.text and r.language not in yours:
                latin = all(c < "\u0370" for c in r.text if c.isalpha())
                again = next((l for l in yours if (l in LATIN) == latin), yours[0])
                how.pop("prefix", None)
                r = engine.transcribe(audio, language="Cantonese" if again == "Chinese" else again, **how)
            return r
        return transcribe

    def _quiet_others(self, run):
        """Settings → General, as in dictation: other sound muted, or Music and Spotify paused."""
        app = self.app
        mode = app.others()
        if mode == "mute":
            if osd.output_muted(True) is False:
                app.muted_others = True
                app.mute_marker.touch()  # if we crash while muted, the next start unmutes
        elif mode == "pause":
            threading.Thread(target=self._pause_players, args=(run,), daemon=True).start()

    def _pause_players(self, run):
        try:  # (its own thread: the first time, macOS asks before letting us control a player)
            paused = osd.pause_players()
        except Exception:
            return log.exception("pausing music players failed")
        with self.sound_lock:
            if not run.over:
                self.app.paused_players = paused
            elif paused:
                osd.resume_players(paused)

    # ---------- while it runs ----------
    def tell(self, run, state, text=""):
        """From the session: what it is doing, and the words or the answer."""
        if run.over:
            return
        if state == "off":
            return self._end_later(run, text)
        run.state, run.text = state, str(text or "")
        if state == "trouble":
            self.problem = run.text
        self._draw(run)

    def _draw(self, run):
        text = " ".join(run.text.split())
        text = text[:TEXT_MAX] if run.state in MESSAGES else text[-TEXT_MAX:]
        with self.draw_lock:
            if not run.over:
                osd.hud("driving", f"{WORDS.get(run.state, 'Listening')}\x01{text}")

    def _say(self, run, text):
        if not run.over:
            self.app.notify(text, of=0)
            osd.pill_mic(run.ears.device)

    def _ask(self, run, title, text):
        if run.over:
            return False
        run.asks = title
        return osd.ask_owner(title, text, ASK_S) is True and not run.over

    def _watch(self, run):
        """The pill's bars, and what ends a session or changes it from outside."""
        try:
            tick, redrawn = 0, time.monotonic()
            while not run.done.wait(TICK_S):
                osd.pill_level(run.ears.level())
                tick += 1
                if tick % 3:
                    continue
                if not run.session.running:
                    return self._end(run, run.text if run.state == "trouble" else "")
                if tick % 21 == 0 and getattr(osd, "ax_works", lambda: None)() is False:  # (it can wait for a slow app)
                    return self._end(run, f"Accessibility stopped working — {NAME_IT} ended")
                if self.app.llm.loaded and not run.awake:
                    run.awake = True
                    self._awake(run, True)
                if time.monotonic() - redrawn >= REDRAW_S:
                    redrawn = time.monotonic()
                    self._draw(run)
        except Exception:
            log.exception("mac-driver failed")
            self._end(run, f"{NAME_IT} ran into a problem and ended")

    def _awake(self, run, on):
        """Kept warm while a session runs. On a thread: the model's worker may be busy."""
        def tell_it():
            try:
                self.app.llm.awake(on)
                if on and run.over:
                    self.app.llm.awake(False)
            except Exception:
                log.exception("mac-driver: the language model's keep-awake failed")
        threading.Thread(target=tell_it, daemon=True).start()

    def user_key(self, key):
        """A key the owner typed (the keyboard hook's thread: nothing here waits)."""
        run = self.run
        if run is None or run.session is None:
            return
        if key == "escape":
            now = time.monotonic()
            if now - run.esc_at < ESC_AGAIN_S:
                return self._end_later(run, "")
            run.esc_at = now
        run.session.owner("key")

    # ---------- stop ----------
    def stop(self, why=""):
        """End the session; why: said to the owner. -> True when one ran."""
        with self.lock:
            run = self.run
            if run is None:
                return False
            self._close(run, why)
        log.info("mac-driver ended")
        if why:
            self.app.notify(why, of=0, private=True)  # it may name what was said, or what is on the screen
        self.app.refresh()
        return True

    def _end(self, run, why):
        with self.lock:
            if self.run is run:  # not a newer one
                self.stop(why)

    def _end_later(self, run, why):
        """From a part's own thread, or the keyboard hook's: stop() waits for the parts."""
        threading.Thread(target=self._end, args=(run, why), daemon=True).start()

    def close(self):
        self.stop()

    def _close(self, run, why=""):
        """Everything a session (or a start that failed half way) holds, put back; one failing part stops none."""
        run.over = True
        run.done.set()

        def safely(do):
            try:
                do()
            except Exception:
                log.exception("mac-driver: ending a part failed")

        if run.session is not None:
            safely(lambda: run.session.stop(why))  # first: the hands let go, whatever the pill is waiting for
            with self.draw_lock:
                pass  # a line under way is out: none comes after its "ended"
            if run.asks and hasattr(osd, "end_ask"):
                safely(lambda: osd.end_ask(run.asks))  # nobody waits for the answer any more
            safely(lambda: self._eyes.watch(None))
        if run.ears is not None:
            safely(run.ears.stop)
        if run.session is not None:
            safely(lambda: self._eyes.show(None, "", ""))
        if run.mic:
            with self.sound_lock:
                safely(self.app._unmute_others)
            self.app.mic_lock.release()
            run.mic = False
            self.app.last_used = time.monotonic()  # the speech model was in use until now
        if run.session is not None:  # however short it was: the model rests, and forgets what it was shown
            self._awake(run, False)
        if self.run is run:
            self.run = None
            osd.hud("ended")
