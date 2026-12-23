"""Qwen3-ASR's text conventions, with no model library: shared by the Mac's runner (models/mlx_audio.py) and the
model server's dictation on llama.cpp (modelserver/speech.py), so both read and write the same way.

The model's answer starts with its language tag ("language Chinese<asr_text>") unless the prompt forced one; special
tokens (<|...|>) are not part of the text. A strict language (only English has a rule) may not write what BLOCK finds.
(The model server's own copy of the app's engine/asr_text.py (server split phase 3): the server runs without the app's code.)
"""
import re

TAG = re.compile(r"^language (.*?)<asr_text>")
SPECIAL = re.compile(r"<\|[^|]*\|>")
BLOCK = {  # what a strict language can't write. The language tag is only a hint: the model writes
    # what it hears whatever the tag says. Chinese speech then comes out translated. No rule for
    # Chinese: blocking Latin letters loses the English words said in it, to "，<*>" and worse.
    # \ufffd = part of a character: rare Chinese ones take several tokens.
    "english": re.compile("[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\ufffd]")}


KEYBOARD_LANGUAGES = {  # the language codes of keyboards, as the speech model names them
    "ar": "Arabic", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek", "en": "English",
    "es": "Spanish", "fa": "Persian", "fi": "Finnish", "fil": "Filipino", "fr": "French", "hi": "Hindi",
    "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean",
    "mk": "Macedonian", "ms": "Malay", "nl": "Dutch", "pl": "Polish", "pt": "Portuguese",
    "ro": "Romanian", "ru": "Russian", "sv": "Swedish", "th": "Thai", "tr": "Turkish",
    "vi": "Vietnamese", "yue": "Cantonese", "zh": "Chinese"}


def language_name(said):
    """A language as the caller said it (an ISO code like "en" or "zh-HK", or Qwen's own name like "English") ->
    Qwen's name, or None for none / "auto" / one it doesn't know."""
    said = (said or "").strip()
    if not said or said.lower() == "auto":
        return None
    names = {n.lower(): n for n in KEYBOARD_LANGUAGES.values()}
    return names.get(said.lower()) or KEYBOARD_LANGUAGES.get(said.replace("_", "-").split("-")[0].lower())


def parse(raw):
    """'language Chinese<asr_text>你好' -> ('Chinese', '你好'); no tag -> (None, raw)."""
    m = TAG.match(raw)
    text = raw[m.end():] if m else raw
    return (m.group(1) if m else None), SPECIAL.sub("", text).strip()


def usable_prefix(prefix, language):
    """Earlier raw output as the prompt can take it (the Mac's rule, used by its engine and the model server): with a
    forced language the prompt carries the tag, so a tagged prefix loses its own; with auto-detect the answer must
    start with the model's own tag, so an untagged prefix is dropped."""
    prefix = prefix or ""
    tagged = prefix.startswith("language ") and "<asr_text>" in prefix
    if language is not None and tagged:
        return prefix.split("<asr_text>", 1)[1]
    if language is None and prefix and not tagged:
        return ""
    return prefix


MEDIA_MARKER = "<__media__>"  # where the audio goes in the prompt (llama-server's LLAMA_MEDIA_MARKER must match)


def prompt(context="", language=None, prefix="", media=MEDIA_MARKER):
    """The prompt in Qwen's official layout, the audio as one media marker (llama.cpp puts the audio there): the
    system turn holds the context (hotwords), and a forced language starts the answer with its tag, then prefix."""
    tag = f"language {language}<asr_text>" if language else ""
    return (f"<|im_start|>system\n{context or ''}<|im_end|>\n<|im_start|>user\n{media}<|im_end|>\n"
            f"<|im_start|>assistant\n{tag}{prefix}")
