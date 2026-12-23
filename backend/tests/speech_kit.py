"""Shared setup for the model server's speech checks (test_modelserver_speech.py, test_modelserver_speech_link.py): a
running server whose front door has a dictation stand-in (role asr, shaped like llama-server) and a read-aloud stand-in
(role tts, shaped like breeze-server) behind it, a voices folder with two of the owner's kind of voices (one with an
accent), short WAV clips, and calls to the door. Every server made here is in `servers`, to stop at the end.
"""
import http.client, io, json, threading, time, wave
from modelserver_kit import SCRATCH, free_port, http_engine, setup, wait_for, MARKER
from waudio.modelserver import speech

servers = []


def voices_folder():
    folder = SCRATCH / f"voices-{time.time_ns()}"
    folder.mkdir()
    (folder / "rose.wav").write_bytes(speech.wav_bytes(b"\x00\x01" * 24000))
    (folder / "rose.txt").write_text("I am Rose, and these are my words.")
    (folder / "rose.accent.txt").write_text("Speak with a standard British English accent.")
    (folder / "tom.wav").write_bytes(speech.wav_bytes(b"\x00\x02" * 24000))
    (folder / "tom.txt").write_text("I am Tom.")
    (folder / ".hidden.wav").write_bytes(speech.wav_bytes(b"\x00\x03" * 2400))  # not voices: a dotfile, and a clip
    (folder / ".hidden.txt").write_text("Hidden.")                              # whose transcript is empty
    (folder / "mute.wav").write_bytes(speech.wav_bytes(b"\x00\x03" * 2400))
    (folder / "mute.txt").write_text("  \n")
    return folder


def server(asr_say="language English<asr_text>hello there", *, tts=True, gpu_free=8000, flags=(), speech_flags=()):
    """A running server with a front door, dictation (role asr) and read-aloud (role tts) stand-ins, calls recorded."""
    voices = voices_folder()
    record = SCRATCH / f"speech-{time.time_ns()}.jsonl"
    record.write_text("")
    engines = {"dictation": http_engine("--record", str(record), "--asr-say", asr_say, *flags, role="asr", env=MARKER)}
    if tts:
        engines["read-aloud"] = http_engine("--record", str(record), "--voices-dir", str(voices), *speech_flags,
                                            device="gpu", gpu_mib=4400, autostart=False, role="tts")
    port = free_port()
    log = SCRATCH / f"speech-calls-{time.time_ns()}.jsonl"  # the front door's call log
    cfg, sup, free, status = setup(engines, gpu_free=gpu_free, listen=f"127.0.0.1:{port}", voices_dir=str(voices),
                                   call_log=str(log))
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,), daemon=True)
    t.start()
    servers.append((stop, t))
    assert wait_for(lambda: sup.engines["dictation"].state == "ready" and sup.front is not None, within=6)
    return {"sup": sup, "port": port, "record": record, "voices": voices, "log": log}


def calls(d, path=None):
    out = [json.loads(l) for l in d["record"].read_text().splitlines() if l.strip()]
    return [c for c in out if path is None or c.get("path") == path]


def wav_clip(seconds, rate=16000):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return out.getvalue()


def ask(port, path, body, ctype="application/json", timeout=20):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request("POST", path, body=body, headers={"Content-Type": ctype})
    r = c.getresponse()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
    c.close()
    return out


def dictate(port, audio, **fields):
    body, ctype = speech.multipart({k: v for k, v in fields.items()}, [("file", "clip.wav", audio, "audio/wav")])
    return ask(port, "/v1/audio/transcriptions", body, ctype)


def speak(port, **body):
    return ask(port, "/v1/audio/speech", json.dumps(body).encode(), timeout=30)
