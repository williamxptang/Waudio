"""mac-driver's ears: a listener without an end. While someone speaks it gives the words so far about every 0.25 s,
and the whole sentence once they pause. It keeps only the sentence being spoken and a little before it, so a session of
hours stays the size and speed of its first minute. Silence is never transcribed.

The microphone is dictation's recorder (its device switching and stuck handling); pauses and speech are found as
dictation finds them (engine/segments.py). transcribe is Engine.transcribe, or a stand-in."""
import logging, threading, time

import numpy as np

from .. import priority
from ..engine import SAMPLE_RATE, segments
from ..engine.engine import Cancelled
from ..input.microphone import Recorder
from ..live import ROLLBACK_MIN_S, ROLLBACK_TOKENS, stable_words
from . import Heard

EVERY_S = 0.25          # a pass over the sentence so far about this often (back to back when one takes longer)
LANG_S = 1.0            # less sound than this doesn't settle a sentence's language
PAUSE_S = 0.6           # a pause this long ends the sentence
MAX_SENTENCE_S = 25.0   # a longer one is cut at its quietest place
IDLE_S = 1.0            # while nobody speaks only this much is kept: the start of the next sentence and a little before
KEEP_S = 30.0           # the most sound the recorder holds while a pass (or the model's loading) takes its time
SLICE_S = 0.1           # sound is looked at in pieces this long, so two sentences that came in together stay two
FAILED = "The speech model didn't answer — Settings → Troubleshoot"

log = logging.getLogger("waudio")


class Mic(Recorder):
    """Dictation's recorder, holding only the sound not yet taken, at most KEEP_S of it."""

    def _callback(self, data, frames, time_info, status):
        super()._callback(data, frames, time_info, status)
        with self.lock:
            while len(self.chunks) > 1 and sum(map(len, self.chunks)) > KEEP_S * SAMPLE_RATE:
                del self.chunks[0]

    def take(self):
        """-> (the sound since the last take, when its last sample came in)."""
        with self.lock:
            chunks, self.chunks = self.chunks, []
            at = self.last_audio
        return (np.concatenate(chunks) if chunks else np.zeros(0, np.float32)), at


class Ears:
    def __init__(self, transcribe, on_heard, settings, language=None, rollback=None, say=None, lost=None, mic=None):
        """settings: {"speech_floor_db", "min_speech_s"}. language: the one language of the session, or None.
        rollback(raw) -> prefix for the next pass (Engine.rollback). say(text): the microphone changed, or the model
        failed. lost(text): nothing can be heard any more."""
        self.transcribe, self.on_heard, self.settings = transcribe, on_heard, settings
        self.language, self.rollback = language, rollback
        self.say = say or (lambda text: None)
        self.lost = lost or self.say
        self.mic = mic or Mic()
        self.device = ""
        self.sound = np.zeros(int((MAX_SENTENCE_S + IDLE_S) * SAMPLE_RATE), np.float32)
        self.n = 0              # samples of it in use
        self.end_at = 0.0       # when the newest of them came in
        self.turn = 0
        self.speaking = False
        self.stopped = threading.Event()
        self.emitting = threading.RLock()  # stop() waits for an on_heard under way
        self.mic_lock = threading.Lock()   # a device switch and stop() never overlap
        self.switched = self.warned = self.failed = False
        self._new_sentence()

    def start(self):
        self.mic.start()
        self.device = self.mic.device
        threading.Thread(target=self._run, daemon=True, name="driver-ears").start()

    def stop(self):
        """Nothing is heard after it returns. It never waits for a device switch under way (the menu's main thread and
        sleep call it): the switch finds out afterwards and closes what it opened."""
        self.stopped.set()
        with self.emitting:  # an on_heard under way ends first
            pass
        self._close_mic()

    def _close_mic(self):
        if self.mic_lock.acquire(blocking=False):  # held: a switch, which calls this once it has let go
            try:
                if self.mic.active:
                    self.mic.stop()
            finally:
                self.mic_lock.release()

    def level(self):
        return self.mic.take_level()

    def _run(self):
        priority.urgent_thread()  # the words are waited for
        try:
            while not self.stopped.wait(0.05):
                self._watch()
                sound, at = self.mic.take()
                if len(sound):
                    self.hear(sound, at)
        except Exception:
            log.exception("mac-driver's ears failed")
            if not self.stopped.is_set():
                self.lost("mac-driver stopped hearing you")

    def _watch(self):
        """A device that stops delivering: carry on with the system's current input once, as dictation does."""
        try:
            self._check_device()
        finally:
            if self.stopped.is_set():
                self._close_mic()

    def _check_device(self):
        with self.mic_lock:
            if self.stopped.is_set():
                return
            ok, why = self.mic.health()
            if ok:
                if self.mic.got_audio and self.mic.zero_since is None:
                    self.switched = self.warned = False  # it works again: a later loss is said again
                return
            if not self.switched:
                self.switched = True
                try:
                    self.device = self.mic.switch()
                except Exception:
                    log.exception("microphone switch failed")
                    self.lost(f"Microphone {why} and no other input")
                else:
                    if self.stopped.is_set():
                        return
                    log.warning(f"microphone {why}: carrying on with {self.device}")
                    self.say(f"Microphone {why} — switched to {self.device}")
            elif not self.warned:
                self.warned = True
                self.say(f"The microphone is {why} — check System Settings → Sound → Input")

    def hear(self, sound, at):
        """New sound, its last sample come in at time.monotonic() `at`."""
        step = int(SLICE_S * SAMPLE_RATE)
        for i in range(0, len(sound), step):
            if self.stopped.is_set():
                return
            piece = sound[i:i + step]
            self.sound[self.n:self.n + len(piece)] = piece
            self.n += len(piece)
            self.end_at = at - (len(sound) - i - len(piece)) / SAMPLE_RATE
            if self.speaking:
                self._end_if_over()
            else:
                self._listen_for_speech()
        if self.speaking and self.n - self.passed >= EVERY_S * SAMPLE_RATE:
            self._part()

    def _listen_for_speech(self):
        least = self.settings.get("min_speech_s", segments.MIN_SPEECH_S)
        keep = int(max(IDLE_S, least + 0.5) * SAMPLE_RATE)  # room for that much speech and its short gaps
        if self.n > keep:
            self._drop(self.n - keep)
        if segments.has_speech(self.sound[:self.n], SAMPLE_RATE, least,
                               self.settings.get("speech_floor_db", segments.SPEECH_FLOOR_DB)):
            self.speaking = True
            self.turn += 1

    def _end_if_over(self):
        sentence = self.sound[:self.n]
        # (speech is established: any three frames of it before the pause will do)
        span = segments.pause_span(sentence, SAMPLE_RATE, PAUSE_S, min_speech=3 * segments.FRAME_S)
        if span:
            self._finish(span[1])
            self.speaking = False
        elif cut := segments.force_cut(sentence, SAMPLE_RATE, MAX_SENTENCE_S):
            self._finish(cut)
            self.turn += 1  # they are still talking: the rest is the next sentence

    def _drop(self, samples):
        rest = self.sound[samples:self.n].copy()
        self.n = len(rest)
        self.sound[:self.n] = rest

    def _new_sentence(self):
        self.passed = 0      # samples the last pass heard
        self.lang = None     # the language of its first second, for the passes until its end
        self.text = ""       # the newest pass's words
        self.raw = ""        # …and the model's own answer, for the next pass's prefix and draft
        self.told = False    # something of this sentence was given to on_heard

    def _said_at(self, audio):
        """When the newest word in `audio` (the start of the sound held) had been spoken."""
        rms = segments.frame_rms(audio, SAMPLE_RATE)
        loud = np.flatnonzero(rms > segments.speech_threshold(rms))
        end = (loud[-1] + 1) * int(SAMPLE_RATE * segments.FRAME_S) if len(loud) else len(audio)
        return self.end_at - (self.n - end) / SAMPLE_RATE

    def _pass(self, audio, whole=False, **more):
        """-> the words of `audio`, or None when stopped or the model failed. whole: the sentence is over, and all of it
        says which language it is in."""
        try:
            r = self.transcribe(audio, language=self.language or (None if whole else self.lang),
                                should_cancel=self.stopped.is_set, **more)
        except Cancelled:
            return None
        except Exception:
            if not self.stopped.is_set() and not self.failed:  # once until it works again, not at every pass
                self.failed = True
                log.exception("mac-driver: transcribing failed")
                self.say(FAILED)
            return None
        self.failed = False
        self.raw = r.raw
        if self.lang is None and len(audio) >= LANG_S * SAMPLE_RATE and r.text.strip() and r.language not in (None, "None"):
            self.lang = r.language
        return r.text.strip()

    def _part(self):
        audio = self.sound[:self.n].copy()
        said_at, self.passed = self._said_at(audio), self.n
        prefix = ""
        if self.rollback and self.raw and len(audio) >= ROLLBACK_MIN_S * SAMPLE_RATE:
            prefix = self.rollback(self.raw, ROLLBACK_TOKENS)
        text = self._pass(audio, **({"prefix": prefix} if prefix else {}))
        if text is None:
            return
        before, self.text = self.text, text
        if text and text != before:
            self._tell(Heard(self.turn, text, False, stable_words(before, text), said_at))

    def _finish(self, cut):
        """The sentence is the first `cut` samples: one last pass over it, then it is dropped."""
        audio = self.sound[:cut].copy()
        said_at = self._said_at(audio)
        text = self._pass(audio, whole=True, **({"draft": self.raw} if self.raw else {}))
        if text or self.told:
            self._tell(Heard(self.turn, text or "", True, text or "", said_at))
        self._drop(cut)
        self._new_sentence()

    def _tell(self, heard):
        with self.emitting:
            if self.stopped.is_set():
                return
            self.told = True
            try:
                self.on_heard(heard)
            except Exception:
                log.exception("mac-driver: taking the words failed")
