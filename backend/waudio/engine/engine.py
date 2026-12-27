"""Speech in, text out: one model runner plus the safeguards and script conversion.

The runner runs in a model worker process (models.load), so unload gives back all it took. Not
thread-safe: load, transcribe and unload run on the app's one worker thread.
"""
import threading, time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import models, script, textfix
from ..budget import estimate, room
from .asr_text import KEYBOARD_LANGUAGES, usable_prefix  # noqa: F401  (KEYBOARD_LANGUAGES: this module's name for it)
from .safeguards import find_loop, repeat_loop, token_budget

SAMPLE_RATE = 16000


def keyboard_choice(code, cfg):
    """The language a dictation stays in because of the keyboard in use (code: "en", "zh-Hans"), or
    None: detection, as Engine.transcribe would do. cfg: the [engine] table.
      follow_keyboard off, or mix_languages on  -> None
      one ranked language                       -> None (that language anyway)
      two ranked languages                      -> the keyboard's, else the first
      none ranked, language = "auto"            -> the keyboard's if the model knows it"""
    ranked = [l for l in cfg.get("languages") or [] if l]
    if not code or not cfg.get("follow_keyboard") or cfg.get("mix_languages") or len(ranked) == 1:
        return None
    name = KEYBOARD_LANGUAGES.get(code.replace("_", "-").split("-")[0].lower())
    if ranked:
        return name if name in ranked else ranked[0]
    if cfg.get("language", "auto") != "auto":
        return None
    return name if name in ((models.describe(Path(cfg["model"]).expanduser()) or {}).get("languages") or []) else None


class Cancelled(Exception):
    """A dictation pass stopped by its should_cancel (Esc): nothing of it is wanted any more."""


@dataclass
class Result:
    text: str
    language: str | None
    audio_s: float
    secs: float
    cut: bool = False  # True when a repeat loop was cut off
    raw: str = ""      # the model's own answer (before clean-up), for a later prefix
    capped: bool = False  # it ran to the token budget: the end may be missing


class Engine:
    def __init__(self, cfg, text_cfg=None):
        self.cfg = cfg  # the [engine] table of config.toml, shared with the app (changes apply live)
        self.text_cfg = text_cfg if text_cfg is not None else {}  # [text]: commands, numbers, replace
        self.runner = None
        self.loaded_model = None
        self.via = None  # the hub's RoutedRunner when [hub] asr isn't just ["mac"] (hub/app.py); None: this Mac's own
        self.load_lock = threading.RLock()  # the app's dictation and the hub's calls may both ask for the model
        self.budget = None  # the app's memory budget (budget.py), asked before a load; None: no check
        self.busy = 0  # transcriptions under way: release() leaves the model alone
        self.busy_lock = threading.Lock()

    @property
    def loaded(self):
        return self.runner is not None and getattr(self.runner, "alive", True)

    def load(self, unloaded=False):
        """Load the configured model; reload if the config now names a different one, or if its
        worker has gone (crashed, or killed by the system). unloaded: the caller just unloaded one (the budget waits
        for its memory, as after a swap)."""
        with self.load_lock:
            if self.runner and (self.loaded_model != self.cfg["model"] or not self.loaded):
                self._unload()
                unloaded = True
            if not self.runner:
                with room(self.budget, "asr", lambda: estimate(self.cfg["model"]), unloaded):
                    self.runner = models.load(self.cfg["backend"], self.cfg["model"])
                    self.loaded_model = self.cfg["model"]

    def unload(self):
        with self.load_lock:
            self._unload()

    def release(self):
        """Unload if idle, never waiting (the memory budget) -> whether it did."""
        if not self.load_lock.acquire(blocking=False):
            return False
        try:
            if not self.runner or self.busy:
                return False
            self._unload()
            return True
        finally:
            self.load_lock.release()

    def _unload(self):
        if self.runner:
            self.runner.close()
            self.runner = None
            self.loaded_model = None

    def ranked_languages(self):
        """Settings → Dictate: first (and optional second) language, in order. Empty = free auto-detect."""
        return [l for l in (self.cfg.get("languages") or []) if l]

    def rollback(self, raw, tokens=5):
        """raw minus its last few tokens, to pass back as prefix ("" if the model can't)."""
        fn = getattr(self.runner, "rollback", None)
        return fn(raw, tokens) if fn and raw else ""

    def transcribe(self, audio, language=None, script_name=None, prefix="", strict=False, draft="", here=False,
                   context=None, on_partial=None, should_cancel=None, commands=True):
        """audio: float32 mono at 16 kHz. language: force one (None = follow the settings):
          one ranked language   -> always that language
          two ranked languages  -> auto-detect; anything else is redone in the first
          none                  -> the [engine] language setting ("auto" = free auto-detect)
        prefix: earlier raw output (Result.raw, cut by rollback()) to continue from.
        strict: with a language, nothing else may come out (a forced language alone is a hint).
        draft: what this audio was already heard as (earlier passes' raw answers): checked many tokens at
        a time, so a pass that mostly agrees is much faster; the answer is the same (the runner's).
        here: on this Mac's own model even when the hub routes dictation elsewhere (the hub's own "mac" backend).
        context: the hotwords for this call (None: Settings → Dictate's). on_partial(text so far): as it is written.
        should_cancel(): once true, a runner far away (the model worker over a link, the model server through the hub) is told
        to stop at once and Cancelled is raised; this Mac's own model just finishes its pass.
        commands=False: the spoken punctuation commands stay words, whatever [text] says (mac-driver)."""
        ranked = self.ranked_languages()
        if language is None and len(ranked) == 1:
            language = ranked[0]
        elif language is None and not ranked:
            language = self.cfg.get("language", "auto")
        how = {"here": here, "context": context, "on_partial": on_partial, "should_cancel": should_cancel,
               "commands": commands}
        r = self._run(audio, None if language in (None, "auto") else language, script_name, prefix, strict, draft, **how)
        if language is None and ranked and r.text and r.language not in ranked:
            r = self._run(audio, ranked[0], script_name, draft=draft, **how)
        return r

    def _run(self, *args, **how):
        with self.busy_lock:  # counted before the model is taken: no release() from here on
            self.busy += 1
        try:
            return self._pass(*args, **how)
        finally:
            with self.busy_lock:
                self.busy -= 1

    def _pass(self, audio, language, script_name, prefix="", strict=False, draft="", here=False, context=None,
              on_partial=None, should_cancel=None, commands=True):
        if self.via is not None and not here:
            runner = self.via  # the hub's route (its "mac" loads this Mac's model only when it is used)
        else:
            with self.load_lock:  # loaded, and its runner taken, with no unload between
                self.load()
                runner = self.runner
        prefix = usable_prefix(prefix, language)  # the prompt's tag, or the model's own (asr_text: shared with the server)
        t = time.time()
        audio = np.asarray(audio, dtype=np.float32)
        audio_s = len(audio) / SAMPLE_RATE
        context = context if context is not None else ", ".join(self.cfg.get("hotwords") or [])
        far = should_cancel is not None and getattr(runner, "cancellable", False)
        try:
            lang, text, raw, *capped = runner.transcribe(
                audio, language, token_budget(audio_s), context,
                repeat_loop, prefix=prefix, strict=strict,
                **({"draft": draft} if draft else {}),  # a runner without drafts keeps working
                **({"on_partial": on_partial} if on_partial else {}),
                **({"should_cancel": should_cancel} if far else {}))  # only a runner that can stop takes it
        except Exception:
            if should_cancel is not None and should_cancel():
                raise Cancelled() from None
            raise
        if should_cancel is not None and should_cancel():
            raise Cancelled()
        keep = find_loop(text)
        if keep is not None:
            text = text[:keep]
        text = script.convert(text.strip(), script_name if script_name is not None else self.cfg.get("script"))
        text = textfix.apply(text, self.text_cfg if commands else {**self.text_cfg, "commands": False}).strip(" ")
        return Result(text, lang, round(audio_s, 2), round(time.time() - t, 3), keep is not None, raw,
                      bool(capped and capped[0]) and keep is None)
