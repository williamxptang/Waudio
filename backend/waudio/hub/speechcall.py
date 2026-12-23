"""A speech call to the hub as the hub reads it: OpenAI's form upload or JSON, each value checked (parse_request), and the
WAV helpers it answers with. A copy of the model server's own (modelserver/speech.py), so the hub runs without the
server's code (server split phase 2); test_modelserver_contract.py holds the two to the same answers until the server moves
to its own repo, after which each may change on its own.
"""
import base64, io, json, re, wave
from email.parser import BytesParser
from email.policy import default as email_default

from ..engine.asr_text import MEDIA_MARKER, language_name
from .server_contract import SAMPLE_RATE

MEDIA = MEDIA_MARKER  # the engine's audio marker (LLAMA_MEDIA_MARKER): never in a caller's text
SAMPLING_RANGE = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}  # a call may set these for its
# reading (the owner's options for the model)
READ_SEED = 1234  # the Mac's same_take (engine/tts.READ_SEED)
MAX_TOKENS = 4096  # dictation's own context on the model server (-c 4096): no answer is longer
MAX_PIECE_S = {"cjk": 54.0, None: 42.0}  # one piece at a time, inside Breeze's one-pass cap: Chinese or Japanese up to
# 54 s of estimated speech, every other script 42 s
SECONDS = (  # (characters, seconds each spoken): what a piece's length is estimated from, by script
    (re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"), 0.30),  # Chinese and Japanese
    (re.compile(r"[\uac00-\ud7af\u1100-\u11ff]"), 0.22),  # Korean syllables
    (re.compile(r"[^\W\d_a-zA-Z\u00c0-\u024f]"), 0.12),  # other letters: Thai, Arabic, Devanagari, Cyrillic, Greek …
    (re.compile(r"[a-zA-Z0-9\u00c0-\u024f]"), 0.07),  # Latin letters and digits
)
MAX_PERSONA = 1000  # a persona with its mood and leads (the Mac's INSTRUCT_MAX is under this)


def persona_text(persona):
    """A persona as the Mac reads it: its words on one line (a change of spacing alone is the same persona)."""
    return " ".join((persona or "").split())


def wav_seconds(audio):
    """How long a WAV file's sound is (as much as is really there, whatever its header claims), or None for anything
    that isn't one."""
    try:
        with wave.open(io.BytesIO(audio)) as w:
            rate, frame = float(w.getframerate()), w.getsampwidth() * w.getnchannels()
            said = w.getnframes()
    except Exception:  # not a WAV, or a damaged one (wave raises several kinds, RuntimeError among them)
        return None
    if not rate or not frame:
        return None
    return min(said, max(0, len(audio) - 44) // frame) / rate


def spoken_seconds(text):
    """About how long text takes to say (by its scripts; spaces and marks count little)."""
    left, total = text, 0.0
    for chars, each in SECONDS:
        found = chars.findall(left)
        total += len(found) * each
        left = chars.sub("", left)
    return total + 0.02 * len(left)


def wav_bytes(pcm, rate=SAMPLE_RATE):
    """16-bit mono pcm as a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def wav_stream_header(rate=SAMPLE_RATE):
    """A WAV header for 16-bit mono sound of unknown length (both sizes at their largest, as streaming players read)."""
    h = bytearray(wav_bytes(b"", rate)[:44])
    h[4:8] = h[40:44] = b"\xff\xff\xff\xff"
    return bytes(h)


def parse_request(path, body, ctype):
    """A speech call's settings (path: /v1/audio/transcriptions or /v1/audio/speech; ctype: its Content-Type): OpenAI's
    form upload or JSON (with the server's own fields), each value checked: ValueError with the reason. (The hub's copy of the model
    server's own, server split phase 2.)"""
    if ctype.lower().startswith("multipart/form-data"):
        msg = BytesParser(policy=email_default).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
        if not msg.is_multipart():
            raise ValueError("a form that can't be read")
        ask = {}
        for part in msg.iter_parts():
            field = part.get_param("name", header="content-disposition")
            if not field:
                continue
            if part.get_filename():
                ask[field] = part.get_payload(decode=True)
                continue
            try:
                ask[field] = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8").strip()
            except (LookupError, UnicodeDecodeError, AttributeError):
                raise ValueError(f"the form's field {field!r} can't be read as text") from None
    else:
        try:
            ask = json.loads(body or b"{}")
        except ValueError:
            raise ValueError("the body isn't JSON (or a form upload)") from None
        if not isinstance(ask, dict):
            raise ValueError("the body must be a JSON object")

    def text(key, default=""):
        v = ask.get(key, default)
        if v is None:
            return default
        if not isinstance(v, str):
            raise ValueError(f"{key} must be text")
        return v

    def flag(key):
        v = ask.get(key, False)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, str)) and str(v).lower() in ("1", "true", "yes", "0", "false", "no", ""):
            return str(v).lower() in ("1", "true", "yes")
        raise ValueError(f"{key} must be true or false")

    def number(key, low, high, default=None):
        v = ask.get(key)
        if v is None or v == "":
            return default
        n = None
        if isinstance(v, int) and not isinstance(v, bool):
            n = v
        elif isinstance(v, str) and v.strip().lstrip("-").isdigit() and v.strip().isascii():
            n = int(v)
        if n is None or not low <= n <= high:
            raise ValueError(f"{key} must be a whole number from {low} to {high}")
        return n

    if path == "/v1/audio/transcriptions":
        audio = ask.get("file")
        if audio is None and ask.get("audio") is not None:
            try:
                audio = base64.b64decode(text("audio"), validate=True)
            except ValueError:
                raise ValueError("audio isn't base64") from None
        if not isinstance(audio, (bytes, bytearray)) or not audio:
            raise ValueError("no audio: send it as the form's file, or base64 as \"audio\"")
        language = text("language")
        if language and language.lower() != "auto" and language_name(language) is None:
            raise ValueError(f"language {language!r}: a language Qwen3-ASR knows (an ISO code like \"en\", or its "
                             f"name like \"English\"), or \"auto\"")
        fmt = text("response_format", "json") or "json"
        if fmt not in ("json", "text"):
            raise ValueError(f"response_format {fmt!r}: json or text")
        for k in ("context", "prompt", "prefix"):
            if MEDIA in text(k):
                raise ValueError(f"{k} can't hold {MEDIA} (the engine's own audio marker)")
        return {"file": bytes(audio), "language": language_name(language),
                "context": text("context") or text("prompt"), "prefix": text("prefix"), "strict": flag("strict"),
                "stream": flag("stream"), "max_tokens": number("max_tokens", 1, MAX_TOKENS),
                "response_format": fmt}
    said = text("input")
    if not said.strip():
        raise ValueError("no text to read: send it as \"input\"")
    took = spoken_seconds(said)
    cjk = len(SECONDS[0][0].findall(said)) * 2 > len(said.strip())  # mostly Chinese or Japanese
    most = MAX_PIECE_S["cjk" if cjk else None]
    if round(took, 3) > most:  # (600 × 0.07 is a hair over 42 in floating point)
        raise ValueError(f"read-aloud takes one piece at a time, about {most:g} s of speech at most (this is about "
                         f"{took:.0f} s): split longer text")
    voice = text("voice")
    if not voice:
        raise ValueError("no voice: send its name as \"voice\" (GET /v1/audio/voices lists them)")
    persona = persona_text(text("persona"))
    if len(persona) > MAX_PERSONA:
        raise ValueError(f"persona is at most {MAX_PERSONA} characters")
    fmt = text("response_format", "pcm") or "pcm"
    if fmt not in ("pcm", "wav"):
        raise ValueError(f"response_format {fmt!r}: pcm (16-bit 24 kHz mono) or wav")
    seed = ask.get("seed", READ_SEED)
    sampling = {}
    for key, (low, high) in SAMPLING_RANGE.items():  # the call's own sampling for this reading, if it sets any
        v = ask.get(key)
        if v is None or v == "":
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high or (key == "top_k" and v != int(v)):
            raise ValueError(f"{key} must be a number from {low:g} to {high:g}{' (whole)' if key == 'top_k' else ''}")
        sampling[key] = int(v) if key == "top_k" else float(v)
    return {"input": said, "voice": voice, "persona": persona, "mood": flag("mood"), "response_format": fmt,
            "seed": None if seed is None else number("seed", 0, 2 ** 31 - 1, READ_SEED), "sampling": sampling}
