"""The hub inside Waudio (plan 6 phase 6): the app's side, both ways.

- AppModels: the hub's `mac` backend reaches the app's own models through it (backends.MacAdapter): dictation on the
  Engine's own runner, read-aloud on the Reader's own voice model, a page on an OCR reader of the [ocr] setup.
- RoutedRunner / RoutedTts: Waudio's own dictation and read-aloud go through the same routes as every other caller,
  as the caller "waudio". With a service's route just ["mac"] (the default) they are not put in at all: the app runs
  exactly as before. Otherwise a call goes to the route's backends in order, with the hub's fallback; on "mac" it runs
  on the app's own model as before, on the model server the Mac still does its own clean-up (the loop trim, the script, text
  fixes, loudness and speed), so a dictation or a reading reads the same wherever it was made.
- start(app): the Hub for the app's settings, with these put in place.
"""
import contextlib, io, logging, threading, time, wave

import numpy as np

from .. import platforms as osd
from ..budget import estimate, room
from ..engine import ocr, tts
from ..mac_driver.driver import BUSY as DRIVER_BUSY
from .callers import APP, CALL_CLASS
from .errors import HubError
from .server import Hub
from .settings import SettingsError, leftover_provider_keys_note

log = logging.getLogger("waudio")


def wav16(audio, rate=16000):
    """float32 mono audio -> 16-bit WAV bytes (what the model server's dictation takes)."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(np.asarray(audio, np.float32), -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()


class AppModels:
    """backends.MacAdapter over the app's own models."""

    def __init__(self, app):
        self.app = app
        self._ocr = None
        self._ocr_setup = None
        self._close_after = False  # the owner asked to unload it while a page was being read
        self._flag_lock = threading.Lock()  # that ask and the read's end, one at a time
        self.ocr_used = 0.0
        self.ocr_size = 0.0  # GiB, of the page reader loaded (budget.py)
        self.ocr_lock = threading.Lock()
        self._using = {"asr": 0, "tts": 0}  # programs' calls under way on each model

    @contextlib.contextmanager
    def _use(self, model):
        with self._flag_lock:
            self._using[model] += 1
        self._tell_menu()
        try:
            yield
        finally:
            with self._flag_lock:
                self._using[model] -= 1
            self._tell_menu()

    def in_use(self, model):
        """Whether a program's call is using this model ("asr", "tts", "ocr") now: the menu leaves it alone."""
        return self.ocr_lock.locked() if model == "ocr" else self._using[model] > 0

    def transcribe(self, audio, language, context, prefix, strict, on_partial):
        self.app.last_used = time.monotonic()  # used: the memory budget unloads the least recently used first
        with self._use("asr"):
            r = self.app.engine.transcribe(audio, language=language, prefix=prefix, strict=strict, here=True,
                                           context=context or None, on_partial=on_partial)
        return {"text": r.text, "language": r.language, "raw": r.raw, "capped": r.capped, "looped": r.cut}

    def speak(self, *args, **how):
        with self._use("tts"):
            self._speak(*args, **how)

    def _speak(self, text, voice, persona, mood, on_chunk, gone, on_rate, sampling=None):
        """sampling: a program's own for this reading (over the owner's options for the model)."""
        eng = getattr(self.app.reader.engine, "local", self.app.reader.engine)  # the Mac's own, never the routed one
        self.app.reader.last_used = time.monotonic()  # used (the memory budget)
        eng.load()
        on_rate(eng.sample_rate)

        def piece(audio):
            self.app.reader.last_used = time.monotonic()
            on_chunk(audio)
        how = tts.Moody(persona) if mood and persona else (persona or None)
        audio = eng.speak(text, should_stop=gone.is_set, voice=voice, persona_text=how,
                          on_chunk=piece if eng.streams else None, **({"sampling": sampling} if sampling else {}))
        if not eng.streams and audio is not None and len(audio):
            piece(audio)

    def ocr(self, image):
        from ..worker.remote import RemoteOcr
        how = ocr.chosen(self.app.cfg["ocr"])
        self.ocr_lock.acquire()
        try:
            self.ocr_used = time.monotonic()
            with self._flag_lock:
                self._close_after = False
            setup = (how["setup"], how["reader"])
            if self._ocr is None or self._ocr_setup != setup or not self._ocr.alive:
                swapped = self._ocr is not None
                if swapped:
                    self._ocr.close()
                    self._ocr = None
                size = _ocr_size(how)
                with room(getattr(self.app, "budget", None), "ocr", lambda: size, swapped):
                    self._ocr = RemoteOcr(how["setup"], self.app.cfg["ocr"].get("models_dir") or ocr.DEFAULT_DIR,
                                          reader=how["reader"])
                    self._ocr_setup, self.ocr_size = setup, size
                self._tell_menu()
            return self._ocr.read(image, route=how["route"])
        finally:
            with self._flag_lock:  # the owner's unload asked during the read is seen here, in one step with the release
                if self._close_after:
                    self._close_ocr()
                self.ocr_lock.release()

    def voices(self):
        return list(tts.voices(self.app.cfg["read"].get("voices_dir", "")))

    def state(self):
        return {"asr": "loaded" if self.app.engine.loaded else "not loaded",
                "tts": "loaded" if self.app.reader.resident else "not loaded",
                "ocr": "loaded" if self._ocr is not None and self._ocr.alive else "not loaded"}

    @property
    def ocr_loaded(self):
        return self._ocr is not None and self._ocr.alive

    def unload_ocr(self):
        """This Mac's page reader (started by a hub call) goes, on the owner's word: a page being read finishes first,
        and nobody waits for it."""
        with self._flag_lock:
            if not self.ocr_lock.acquire(blocking=False):  # a page is being read: done when it is
                self._close_after = True
                return
        try:
            self._close_ocr()
        finally:
            self.ocr_lock.release()

    def release_ocr(self):
        """Unload if idle, never waiting (the memory budget) -> whether it did."""
        if not self.ocr_lock.acquire(blocking=False):
            return False
        try:
            if not self.ocr_loaded:
                return False
            self._close_ocr()
            return True
        finally:
            self.ocr_lock.release()

    def _tell_menu(self):
        getattr(self.app, "refresh", lambda: None)()  # the menu's Models say what is loaded

    def _close_ocr(self):
        self._close_after = False
        if self._ocr is not None:
            self._ocr.close()
            self._ocr = None
            log.info("hub: page reader unloaded")
            self._tell_menu()

    def close(self):
        """At quit: a page being read gets up to 10 s to finish, then the page reader goes either way."""
        got = self.ocr_lock.acquire(timeout=10)
        try:
            self._close_ocr()
        finally:
            if got:
                self.ocr_lock.release()


def _ocr_size(how):
    """What a page reader takes (GiB): a level's measured figure; a chosen one's files beside Low's."""
    if how["level"] in ocr.LEVELS:
        return ocr.LEVELS[how["level"]]["memory_gb"]
    return ocr.LEVELS["low"]["memory_gb"] + estimate(how["reader"])


class _Heard:
    """Whether any of a call's answer has reached the listener yet (then no other backend may answer: never two
    backends' sound or words spliced)."""
    started = False

    def passing(self, f):
        """f (a callback that hands part of the answer on), marking the answer as started."""
        def on(*a):
            self.started = True
            return f(*a)
        return on


class _Own:
    """A call of Waudio's own through the router, logged as the caller "waudio"."""

    def __init__(self, hub):
        self.hub = hub

    def call(self, service, do, counts, heard, gone=None):
        line = {"caller": APP.name, "service": service, "profile": None, "backend": None, "tried": [], "status": None}
        t0 = time.monotonic()
        held = CALL_CLASS.set(APP.call_class())  # the app's own: someone is waiting (dictation, read-aloud)
        try:
            out = self.hub.router.call(service, do, sink=heard, trip=line, gone=gone)
            line["status"] = 200
            return out
        except HubError as e:
            line["status"] = e.status
            raise
        except Exception:  # (a missing voice, passed on as itself for the reader to say so)
            line["status"] = 500
            raise
        finally:
            CALL_CLASS.reset(held)
            line.update(ms=round((time.monotonic() - t0) * 1000), **counts)
            try:
                self.hub.usage.record(line)
            except Exception as e:  # the record is never a reason a dictation or a reading fails
                log.error(f"hub: the usage record failed ({type(e).__name__}: {e})")


class RoutedRunner(_Own):
    """The Engine's dictation runner when [hub] asr isn't just ["mac"]: the same calls as a runner (engine/models)."""
    alive = True
    cancellable = True  # should_cancel cuts a call on the model server at once (this Mac's own model just finishes)

    def __init__(self, hub, engine):
        super().__init__(hub)
        self.engine = engine

    def _local(self):
        self.engine.load()
        return self.engine.runner

    def transcribe(self, audio, language, max_tokens, context, should_stop, prefix="", strict=False, draft="",
                   on_partial=None, should_cancel=None):
        heard = _Heard()
        on_partial = heard.passing(on_partial) if on_partial else None
        gone = threading.Event()  # set once should_cancel says so: the call to the model server is cut, and no backend is blamed
        if should_cancel is not None:
            def watch():
                while not gone.wait(0.05):
                    if should_cancel():
                        gone.set()
            threading.Thread(target=watch, daemon=True, name="dictation cancel").start()

        def do(backend, _):
            if backend.name == "mac":  # this Mac's model failing hands the call to the route's next backend
                return backend._typed(lambda: self._local().transcribe(
                    audio, language, max_tokens, context, should_stop, prefix=prefix, strict=strict, draft=draft,
                    **({"on_partial": on_partial} if on_partial else {})), "dictation")
            said = [""]

            def partial(delta):  # the model server sends what is new; the app wants the text so far
                if not isinstance(delta, str):
                    raise HubError("broken" if said[0] else "fatal", "The model server sent a partial that isn't text")
                said[0] += delta
                on_partial(said[0])

            out = backend.transcribe({"file": wav16(audio), "language": language, "context": context, "prefix": prefix,
                                      "strict": strict, "max_tokens": max_tokens}, partial if on_partial else None, gone)
            return out.get("language"), out.get("text", ""), out.get("raw", ""), bool(out.get("capped"))

        try:
            return self.call("asr", do, {"audio_s": round(len(audio) / 16000, 2)}, heard, gone)
        finally:
            gone.set()  # the watcher ends

    def rollback(self, raw, tokens=5):
        """raw minus its last tokens: only the Mac's own model can count them ("" when it isn't loaded)."""
        runner = self.engine.runner
        return runner.rollback(raw, tokens) if runner is not None and raw else ""

    def close(self):
        pass


class RoutedTts(_Own):
    """The Reader's voice model when [hub] tts isn't just ["mac"]: the same calls as RemoteTts."""

    def __init__(self, hub, local, cfg):
        super().__init__(hub)
        self.local, self.cfg = local, cfg
        self.mac_first = hub.settings.tts[:1] == ["mac"]
        self.steady = tts.SteadyGain()  # another backend's streamed voice: one gain per voice, as on the Mac

    @property
    def loaded(self):
        return self.local.loaded if self.mac_first else True

    @property
    def resident(self):
        """Whether this Mac holds a voice model in memory (what an unload would free)."""
        return self.local.loaded

    @property
    def loaded_model(self):
        return self.local.loaded_model if self.mac_first else self.cfg.get("model")

    @property
    def sample_rate(self):
        return self.local.sample_rate if self.mac_first else 24000

    @property
    def streams(self):
        return self.local.streams if self.mac_first else tts.streams(True, self.cfg)

    def voice(self, name=None):
        return self.local.voice(name)

    def load(self):
        if self.mac_first:
            self.local.load()

    def unload(self):
        self.local.unload()
        self.steady.clear()  # (as the Mac's engine on unload: the server's model may be another next time)

    def speak(self, text, should_stop=lambda: False, voice=None, persona_text=None, on_chunk=None, speed=1.0):
        name = voice or self.cfg.get("voice", "")
        folder = self.cfg.get("voices_dir", "")
        heard = _Heard()
        on_chunk = heard.passing(on_chunk) if on_chunk else None
        gone = threading.Event()  # set when the reader stops: the call ends, and no backend is to blame

        def do(backend, route_model):
            if backend.name == "mac":
                try:
                    return backend._typed(lambda: self.local.speak(text, should_stop, voice, persona_text, on_chunk,
                                                                   speed), "read-aloud")
                except HubError as e:
                    if e.kind == "user":  # a missing voice: the reader says so in its own words
                        raise tts.VoiceMissing(name) from None
                    raise
            rate = self.sample_rate  # what the reader was told; another backend's sound is 24 kHz
            fit = (lambda a: a) if rate == 24000 else (lambda a: _to_rate(a, 24000, rate))
            persona, pace = persona_text, speed
            if persona is None:  # the voice's own persona, at its own speed (as the Mac reads it)
                persona = tts.read_persona(name, folder)
                pace = tts.clamp_speed(speed * tts.persona_speed(name, folder))
            stream = on_chunk is not None and abs(pace - 1.0) < 0.01 and tts.streams(True, self.cfg) \
                and not isinstance(persona_text, tts.Moody)
            got, odd = [], [b""]
            if stream:  # one steady gain per voice there, as the Mac's own (tts.SteadyGain): never per sentence
                each, end = self.steady.sentence((backend.name, name, str(persona or "")), lambda a: on_chunk(fit(a)))

            class Sink:  # as TtsEngine._stream: pieces wait until clear speech sets the gain, then go out at it
                started = False

                def start(s, status, ctype):
                    s.started = True

                def write(s, data):
                    if should_stop():
                        gone.set()
                        return
                    data = odd[0] + data
                    odd[0] = data[len(data) - len(data) % 2:]  # a sample split between two pieces waits for its half
                    chunk = np.frombuffer(data[:len(data) - len(data) % 2], "<i2").astype(np.float32) / 32768
                    if not stream:
                        got.append(chunk)
                    elif len(chunk):
                        each(chunk)

            backend.speak(self.hub.with_tts_options(backend, {"input": text, "voice": name, "persona": str(persona or ""),
                                                              "mood": isinstance(persona_text, tts.Moody)},
                                                       route_model), Sink(), gone)
            if stream:
                end(gone.is_set() or should_stop())  # one never loud enough: levelled whole, as on the Mac
                return np.zeros(0, np.float32)
            if not got:
                return np.zeros(0, np.float32)
            audio = tts.stretch(np.concatenate(got), float(self.cfg.get("speed", 1.0)) * pace, 24000)
            return fit(tts.level(audio))

        try:
            return self.call("tts", do, {"chars": len(text)}, heard, gone)
        except HubError:
            if gone.is_set():  # the reader stopped it: no failure, just no more sound
                return np.zeros(0, np.float32)
            raise


def _to_rate(audio, have, want):
    """float32 audio at have Hz -> at want Hz (linear: speech, not music)."""
    a = np.asarray(audio, np.float32)
    if have == want or not len(a):
        return a
    return np.interp(np.arange(0, len(a), have / want), np.arange(len(a)), a).astype(np.float32)


def keep_name(hub, before):
    """The model server's own name goes on with a hub started again (any of its settings saved), so no page or message falls
    back to the address's name until it is heard again. Only the same server's: its address and its certificate unchanged."""
    new, old = (h.router.backends.get("server") if h is not None else None for h in (hub, before))
    if new is not None and old is not None and (new.url, new.http.pin) == (old.url, old.http.pin):
        new.shown = new.http.who = old.shown


def play(app, text, voice, persona):
    """A program's text read aloud on this Mac: refused while mac-driver listens (in one step with its start)."""
    with app.lock:
        if app.driver.running:
            raise HubError("busy", DRIVER_BUSY)
        app.reader.read_parts([(text, voice, persona)])


def start(app, before=None):
    """before: the hub this one takes over from. -> the app's Hub (None when [hub] is wrong: the app runs as before, and says why in the log)."""
    try:
        hub = Hub(app.cfg.get("hub"), osd.data_dir() / "hub", osd.log_dir() / "hub-calls.jsonl", adapter=AppModels(app),
                  secret=getattr(osd, "secret", None),
                  play=lambda text, voice, persona: play(app, text, voice, persona))
    except SettingsError as e:
        log.error(f"hub: {e}; the hub is off until [hub] is fixed")
        app.hub_problem = f"The hub's settings have a mistake: {e}"
        return None
    except Exception as e:  # a damaged file of its own (callers, usage): the app still starts, without the hub
        log.error(f"hub: can't start ({type(e).__name__}: {e}); the app runs without it")
        app.hub_problem = f"The hub couldn't start: {e}"
        return None
    app.hub_problem = None
    keep_name(hub, before)
    if getattr(osd, "has_secret", None) is not None and (note := leftover_provider_keys_note(app.cfg.get("hub"), osd.has_secret)):
        log.info(note)
    if hub.callers.problem:
        hub.attention.set("hub-callers", hub.callers.problem, "Remove or fix callers.json in the hub's folder, then "
                                                              "allow the programs again (Settings → Hub → Who can use it).")
    if not hub.settings.on:  # switched off: everything on this Mac, as the pages say (no call leaves it)
        return hub
    if hub.settings.asr != ["mac"]:
        app.engine.via = RoutedRunner(hub, app.engine)
    if hub.settings.tts != ["mac"]:
        app.reader.engine = RoutedTts(hub, app.reader.engine, app.cfg["read"])
    try:
        hub.start()
    except OSError as e:
        log.warning(f"hub: port {hub.settings.port} can't be used ({e}); other programs can't reach the hub")
        hub.attention.set("hub-port", f"Other programs can't reach the hub: port {hub.settings.port} is taken by "
                          f"another program", "Choose another port in Hub → Overview (Advanced), or quit the program "
                          "that holds it.")
    return hub
