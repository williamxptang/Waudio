"""Speech on the model server (plan 6 phase 4): dictation on llama.cpp's llama-server and read-aloud on Breeze-TTS-2.cpp's
breeze-server, done the way the Mac does them, so a caller gets the same text and the same voice from either.

Dictation (`transcribe`): Qwen3-ASR's prompt in Qwen's layout with the audio as llama.cpp's media marker (the server's
LLAMA_MEDIA_MARKER must be "<__media__>"), the context (hotwords) as the system turn, a forced language as the answer's
start ("language English<asr_text>"), an earlier answer fed back as `prefix`; greedy, no prompt cache; a token budget
from the audio's length (engine/safeguards.token_budget); the answer read as it streams and cut when it repeats itself
(safeguards.repeat_loop, checked every CHECK_EVERY tokens, as the Mac's runner does), its partial text reported at most
every PARTIAL_S. A strict English answer can't write Chinese (a grammar made from asr_text.BLOCK). The text comes back
cleaned as the Mac's runner cleans it (tag and special tokens out) and with a repeat cut off (safeguards.find_loop);
`raw` is the answer as written, for a caller that cleans it its own way.

Read-aloud (`ReadAloud`): one piece of text in one of the owner's voices (<voices>/<name>.wav and its exact words in
<name>.txt; its accent in <name>.accent.txt). With a persona, the voice's clip is said again once in that persona at
guidance 4, seed 1234 (the Mac's baking: engine/breeze.py) and kept as a saved Breeze voice; reading then copies that
voice at guidance 1. A mood line also tells the reading pass (guidance 2). A Chinese or Japanese piece gets its own
accent (breeze.direction). Sampling as the Mac's runner: temperature 0.9, top_k 50, top_p 1. The answer streams as
16-bit 24 kHz mono, piece by piece as Breeze makes it. Splitting text into pieces, pauses, speed and loudness stay with
the caller (the Mac's reader), as today; so do the Mac's script conversion and text fixes for dictation (this server
answers the model's own words, and `raw`).
"""
import base64, contextlib, hashlib, http.client, io, json, logging, re, shutil, subprocess, threading, time, uuid, wave
from email.parser import BytesParser
from email.policy import default as email_default
from pathlib import Path

from . import spoken
from .asr_text import BLOCK, MEDIA_MARKER, language_name, parse, prompt, usable_prefix
from .safeguards import find_loop, repeat_loop, token_budget

log = logging.getLogger("waudio.modelserver")


_which = shutil.which  # (a check stands in for it: never the owner's Trash)


class _Breeze:
    """engine/breeze.py, imported when first used: it brings numpy, which this module itself doesn't need."""

    def __getattr__(self, name):
        from . import breeze as module
        return getattr(module, name)


breeze = _Breeze()
CHECK_EVERY = 8  # tokens between repeat checks (the Mac's runner: mlx_audio.CHECK_EVERY)
PARTIAL_S = 0.1  # partial text at most this often
NO_WAV_TOKENS = 512  # the token cap for audio whose length can't be read at all
COMPRESSED_BYTES_S = 4000  # audio that isn't WAV: at least this many bytes a second (32 kbit/s), for its length's top
MEDIA = MEDIA_MARKER  # the engine's audio marker (LLAMA_MEDIA_MARKER): never in a caller's text
SAMPLE_RATE = 24000  # breeze-server's audio: s16le mono
SAMPLING = {"temperature": "0.9", "top_k": "50", "top_p": "1.0"}  # the Mac's runner's defaults (mlx_audio_tts)
SAMPLING_RANGE = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}  # a call may set these for its
# reading (the owner's options for the model, sent by the hub); a persona's voice is always baked with SAMPLING
READ_SEED = 1234  # the Mac's same_take (engine/tts.READ_SEED)
MAX_TOKENS = 4096  # dictation's own context (-c 4096): no answer is longer
MAX_PIECE_S = {"cjk": 54.0, None: 42.0}  # one piece at a time, inside Breeze's one-pass cap (750 frames, 60 s), by
# its estimated speech: Chinese or Japanese up to 54 s (180 characters, as before), every other script 42 s (600
# letters, as before: a slow persona or digits read as words still end well inside the minute)
SECONDS = (  # (characters, seconds each spoken): what a piece's length is estimated from, by script
    (re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"), 0.30),  # Chinese and Japanese
    (re.compile(r"[\uac00-\ud7af\u1100-\u11ff]"), 0.22),  # Korean syllables
    (re.compile(r"[^\W\d_a-zA-Z\u00c0-\u024f]"), 0.12),  # other letters: Thai, Arabic, Devanagari, Cyrillic, Greek …
    (re.compile(r"[a-zA-Z0-9\u00c0-\u024f]"), 0.07),  # Latin letters and digits
)
READ_STALL_S = 120.0  # a read-aloud (or a bake) that sends nothing for this long has stalled: the call ends
PERSONA_ID = re.compile(r"(?P<stem>.+)-p[0-9a-f]{12}")  # a baked persona's saved voice (_saved_id)
MAX_PERSONAS = 8  # baked personas kept per voice; older ones go to the Trash (a new mood or persona makes another)
MIN_BAKE = 0.5  # a baked clip shorter than this part of its source ended early: never kept
MAX_PERSONA = 1000  # a persona with its mood and leads (the Mac's INSTRUCT_MAX is under this)
SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


class SpeechError(Exception):
    """An engine said no, or answered what can't be used: status is the HTTP status for the caller (retry_after: its
    seconds, for a busy engine)."""

    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _grammar(rule):
    """A GBNF grammar allowing any text without the characters a BLOCK rule's one character class finds."""
    inner = rule.pattern.strip("[]")
    return "root ::= [^" + inner.encode("unicode_escape").decode().replace("\\\\", "\\") + "]*"


GRAMMARS = {name: _grammar(rule) for name, rule in BLOCK.items()}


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


def audio_seconds(audio):
    """audio's length: a WAV's own, another format's when soundfile can read it, else what its size allows at
    COMPRESSED_BYTES_S (an upper bound for nearly every compressed format; one below 32 kbit/s that soundfile can't read
    is covered by token_budget's own headroom). None for no audio."""
    seconds = wav_seconds(audio)
    if seconds is not None or not audio:
        return seconds
    try:
        import soundfile  # optional: the model server's venv has it
        info = soundfile.info(io.BytesIO(audio))
        if info.samplerate:
            return info.frames / info.samplerate
    except Exception:
        pass
    return len(audio) / COMPRESSED_BYTES_S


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


def multipart(fields, files=()):
    """(body, content type) for form data: fields {name: str}, files [(name, filename, bytes, type)]."""
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n").encode() + str(v).encode() + b"\r\n"
    for k, filename, data, ctype in files:
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{filename}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _connect(port, timeout, hook):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    conn.connect()
    if hook is not None:
        hook(conn)  # the caller's hang-up can close it from here on
    return conn


# --- dictation ---

def _tag_pending(raw, language):
    """Whether the answer may still be writing its language tag (auto language): no partial text until it is done,
    or "language" would be sent as words."""
    if language or "<asr_text>" in raw:
        return False
    head = raw.lstrip()[:9]
    return "language ".startswith(head) or raw.lstrip().startswith("language ")


def transcribe(port, audio, language=None, context="", prefix="", strict=False, max_tokens=None, on_partial=None,
               timeout=900, hook=None, on_start=None):
    """audio (a sound file's bytes; WAV gives the token budget) -> {"text", "language", "raw", "capped", "looped",
    "cut", "tokens", "seconds"}. SpeechError when the engine says no (or ends its answer without saying it is done).
    hook(conn): told the engine's connection (a caller that hangs up closes it, which ends the engine's work).
    on_start(): called once the engine has said yes (before any partial text): a streamed answer starts then."""
    prefix = usable_prefix(prefix, language)  # the Mac's rule (asr_text)
    seconds = audio_seconds(audio)
    budget = int(max_tokens) if max_tokens else (token_budget(seconds) if seconds is not None else NO_WAV_TOKENS)
    body = {"prompt": {"prompt_string": prompt(context, language, prefix),
                       "multimodal_data": [base64.b64encode(audio).decode()]},
            "n_predict": budget, "temperature": 0, "cache_prompt": False, "stream": True}
    if strict and language and language.lower() in GRAMMARS:
        body["grammar"] = GRAMMARS[language.lower()]
    conn = _connect(port, timeout, hook)
    try:
        conn.request("POST", "/completion", json.dumps(body).encode(), {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200:  # its own 503 (still loading) stays a 503
            raise SpeechError(r.status if r.status == 503 else 502 if r.status >= 500 else 400,
                              f"dictation's engine answered {r.status}: {r.read(2000).decode('utf-8', 'replace')}",
                              retry_after=2 if r.status == 503 else None)
        if on_start is not None:
            on_start()
        content, tokens, stop_type, looped, said_at, done = "", 0, None, False, 0.0, False
        for line in r:
            if not line.startswith(b"data: "):
                continue
            try:
                d = json.loads(line[6:])
            except ValueError:
                continue
            piece = d.get("content") or ""
            if d.get("stop"):
                content += piece
                stop_type, done = d.get("stop_type"), True
                break
            content += piece
            tokens += 1  # every event is a token, a part of a character too (the Mac's runner counts tokens)
            if tokens % CHECK_EVERY == 0 and repeat_loop(parse(prefix + content)[1]):
                looped = True  # as the Mac's runner: stop there (the connection's close ends the engine's work)
                break
            if on_partial is not None and piece and time.monotonic() - said_at >= PARTIAL_S \
                    and not _tag_pending(prefix + content, language):
                said_at = time.monotonic()
                on_partial(parse(prefix + content)[1])
    finally:
        conn.close()
    if not done and not looped:
        raise SpeechError(502, "dictation's engine ended its answer without finishing it")
    raw = prefix + content
    tag, text = parse(raw)
    cut = find_loop(text)
    if cut is not None:
        text = text[:cut]
    return {"text": text, "language": language or tag, "raw": raw,
            "capped": not looped and stop_type == "limit" and cut is None,  # as the Mac's engine says it
            "looped": looped, "cut": cut is not None, "tokens": tokens, "seconds": seconds}


# --- read-aloud ---

_making = {}  # saved voice id -> its lock: one bake and save at a time for each
_making_lock = threading.Lock()


def _lock_for(vid):
    with _making_lock:
        return _making.setdefault(vid, threading.Lock())


class ReadAloud:
    """The owner's voices on breeze-server (its --voices-dir is `voices`, where it keeps its saved voices too).
    model: what the engine reads with (its command line): a new model or build bakes the voices again."""

    def __init__(self, port, voices, timeout=900, model="", gone=None):
        self.port = port
        self.voices = Path(voices)
        self.timeout = timeout
        self.model = model
        self.gone = gone  # an Event: the caller left (a bake cut short is never kept)

    def names(self):
        """The voices that can be read: <name>.wav with its words in <name>.txt."""
        return sorted(p.stem for p in self.voices.glob("[!.]*.wav") if self._words(p))

    @staticmethod
    def _words(wav):
        try:
            return " ".join(wav.with_suffix(".txt").read_text(encoding="utf-8").split())
        except (OSError, UnicodeDecodeError):
            return ""

    def _voice(self, name):
        wav = self.voices / f"{name}.wav"
        words = self._words(wav) if "/" not in name and not name.startswith(".") and wav.is_file() else ""
        if not words:
            raise SpeechError(404, f"no voice {name!r} here (voices: {', '.join(self.names()) or 'none'})")
        return wav, words

    def check(self, name):
        """SpeechError 404 if name isn't a voice that can be read (before anything is started for it)."""
        self._voice(name)

    @staticmethod
    def persona_text(persona):
        """A persona as the Mac reads it: its words on one line (a change of spacing alone is the same persona)."""
        return " ".join((persona or "").split())

    def _saved_id(self, wav, words, direction):
        st = wav.stat()
        key = "\0".join((str(st.st_size), str(st.st_mtime_ns), words, direction or "", self.model,
                          str(breeze.BAKE_CFG), str(breeze.BAKE_SEED), json.dumps(SAMPLING, sort_keys=True)))
        stem = (SAFE_ID.sub("_", wav.stem)[:40] or "voice") + "-" + hashlib.sha1(wav.stem.encode()).hexdigest()[:6]  # its
        # own: two names that read the same once cleaned (Anna Paris, Anna_Paris) never share one group of personas
        return f"{stem}-{'p' if direction else 'v'}{hashlib.sha1(key.encode()).hexdigest()[:12]}"

    def _post(self, path, fields, files=(), hook=None):
        body, ctype = multipart(fields, files)
        conn = _connect(self.port, self.timeout, hook)
        try:
            conn.request("POST", path, body, {"Content-Type": ctype})
            return conn, conn.getresponse()
        except BaseException:
            conn.close()
            raise

    @staticmethod
    def _refused(r, what):
        """The SpeechError for an engine answer that isn't 200 (busy: 503 with Retry-After, as for any call)."""
        return SpeechError(503 if r.status == 409 else 502,
                           f"{what}: {r.status} {r.read(500).decode('utf-8', 'replace')}",
                           retry_after=2 if r.status == 409 else None)

    @contextlib.contextmanager
    def _turn(self, vid):
        """vid's turn to be made (one bake at a time each); a caller who leaves while it waits stops waiting."""
        lock = _lock_for(vid)
        while not lock.acquire(timeout=0.2):
            if self.gone is not None and self.gone.is_set():
                raise SpeechError(499, "the caller left while another call made this voice")
        try:
            yield
        finally:
            lock.release()

    def _prune(self, vid):
        """At most MAX_PERSONAS baked personas for vid's voice: the oldest go to the Trash (never deleted outright;
        without a Trash command they are moved aside into .pruned/). The engine makes one again if it is asked for."""
        m = PERSONA_ID.fullmatch(vid)
        if m is None:
            return
        mine = re.compile(re.escape(m["stem"]) + r"-p[0-9a-f]{12}\.breeze")  # this voice's personas, never another's
        with _lock_for(f"prune {m['stem']}"):  # one prune at a time for a voice
            old = re.compile(re.escape(m["stem"].rsplit("-", 1)[0]) + r"-[pv][0-9a-f]{12}\.breeze")  # before 0.6.53:
            for p in list(self.voices.iterdir()):  # its files without the name's hash, never asked for again: set aside
                if old.fullmatch(p.name):
                    self._set_aside(p)
            baked = []
            for p in self.voices.iterdir():
                try:
                    if mine.fullmatch(p.name):
                        baked.append((p.stat().st_mtime, p))
                except OSError:  # gone meanwhile
                    continue
            for _, old in sorted(baked, reverse=True)[MAX_PERSONAS:]:
                self._set_aside(old)

    def _set_aside(self, old):
        """old to the Trash (`gio trash`, `trash`), else moved into .pruned/; never a failure of the call."""
        for cmd in (["gio", "trash"], ["trash"]):
            if _which(cmd[0]):
                try:
                    subprocess.run([*cmd, str(old)], check=True, timeout=10, capture_output=True)
                    return
                except (OSError, subprocess.SubprocessError):
                    continue
        try:
            aside = self.voices / ".pruned"
            aside.mkdir(exist_ok=True)
            old.rename(aside / f"{old.name}.{time.time_ns()}")  # never over an earlier one
        except OSError as e:
            log.warning(f"read-aloud: couldn't set aside {old.name}: {e}")

    def _save(self, vid, clip, words):
        conn, r = self._post("/v1/voices", {"name": vid, "ref_text": words}, [("ref_audio", "clip.wav", clip, "audio/wav")])
        try:
            answer = r.read(4000)
            if r.status not in (200, 201):
                raise SpeechError(503 if r.status == 409 else 502, f"read-aloud couldn't save voice {vid}: {r.status} "
                                  f"{answer[:300]!r}", retry_after=2 if r.status == 409 else None)
        finally:
            conn.close()
        self._prune(vid)

    def voice_id(self, name, persona="", language=None, hook=None):
        """The saved Breeze voice to read name in this persona (made the first time: the clip baked in the persona,
        or the plain clip without one). A persona that comes out wrong is left out: the plain voice reads, as on the
        Mac."""
        wav, words = self._voice(name)
        direction = breeze.direction(wav, persona, language) if persona else ""
        vid = self._saved_id(wav, words, direction)
        with self._turn(vid):  # two first calls for one voice: one makes it, the other finds it made
            if (self.voices / f"{vid}.breeze").is_file():
                return vid, wav, words
            return self._make(vid, name, wav, words, persona, direction, language, hook)

    def _make(self, vid, name, wav, words, persona, direction, language, hook):
        if not direction:
            self._save(vid, wav.read_bytes(), words)
            return vid, wav, words
        log.info(f"read-aloud: baking a persona for {name}")
        conn, r = self._post("/v1/audio/speech", {"text": words, "ref_text": words, "instruction": direction,
                                                  "cfg_scale": str(breeze.BAKE_CFG), "seed": str(breeze.BAKE_SEED),
                                                  "max_new_tokens": str(breeze.budget(words)), "split_chars": "100000",
                                                  **SAMPLING},
                             [("ref_audio", "clip.wav", wav.read_bytes(), "audio/wav")], hook=hook)
        try:
            if r.status != 200:
                raise self._refused(r, f"read-aloud couldn't bake {name}")
            pcm = r.read()
        finally:
            conn.close()
        if self.gone is not None and self.gone.is_set():  # cut short by a caller who left: never kept
            raise SpeechError(499, "the caller left while a persona was being baked")
        frames = len(pcm) / 2 / SAMPLE_RATE / breeze.FRAME_S
        source = wav_seconds(wav.read_bytes()) or 0.0
        short = len(pcm) / 2 / SAMPLE_RATE < MIN_BAKE * source  # it ended early, without saying so
        if not pcm or short or frames >= breeze.budget(words) - 1:  # empty, cut short, or it ran into the budget
            log.warning(f"read-aloud: {name}'s persona came out wrong, not kept: reading the plain voice")
            return self.voice_id(name, "", language, hook)
        self._save(vid, wav_bytes(pcm), words)
        return vid, wav, words

    def speak(self, text, name, persona="", mood=False, seed=READ_SEED, write=None, hook=None, sampling=None):
        """text read in voice name, each piece of 16-bit 24 kHz audio passed to write(bytes) as it comes. -> bytes
        sent. sampling: the call's own (temperature, top_p, top_k) for this reading, over SAMPLING."""
        language = spoken.language(text)
        persona = self.persona_text(persona)
        vid, wav, words = self.voice_id(name, persona, language, hook)
        fields = {"text": text, "voice_id": vid, "cfg_scale": "1.0", "max_new_tokens": str(breeze.budget(text)),
                  "split_chars": "100000", **SAMPLING, **{k: f"{v:g}" for k, v in (sampling or {}).items()}}
        if seed is not None:
            fields["seed"] = str(int(seed))
        if mood and persona:
            fields.update(instruction=breeze.direction(wav, persona, language), cfg_scale=str(breeze.MOOD_CFG))
        conn, r = self._post("/v1/audio/speech", fields, hook=hook)
        if r.status == 404:  # its saved voice is gone from the engine (or set aside by a prune meanwhile):
            conn.close()                                                    # made again (baked again) once
            direction = breeze.direction(wav, persona, language) if persona else ""
            with self._turn(vid):
                vid = self._make(vid, name, wav, words, persona, direction, language, hook)[0]  # (maybe the plain one)
            fields["voice_id"] = vid
            conn, r = self._post("/v1/audio/speech", fields, hook=hook)
        try:
            if r.status != 200:
                raise self._refused(r, "read-aloud's engine answered")
            n = 0
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                n += len(chunk)
                if write is not None:
                    write(chunk)
            return n
        finally:
            conn.close()


def parse_request(path, body, ctype):
    """A speech call's settings (path: /v1/audio/transcriptions or /v1/audio/speech; ctype: its Content-Type): OpenAI's
    form upload or JSON (with the server's own fields), each value checked: ValueError with the reason. The model
    server's front door and the Mac's hub use it alike."""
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
    persona = ReadAloud.persona_text(text("persona"))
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
