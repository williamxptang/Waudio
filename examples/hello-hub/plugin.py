"""Hello, hub: an example plugin (docs/plugins.md). One long-lived process; JSON lines on stdin and stdout; the hub's
four services through its API with this plugin's own token. Python's standard library only."""
import base64, io, json, os, sys, threading, time, urllib.error, urllib.request, wave

HUB = os.environ.get("WAUDIO_HUB_URL", "")
TOKEN = ""  # this run's hub token: it comes in the hello (never in the environment)
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("WAUDIO_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".hello-hub")  # never its own
                                                                                              # folder (its fingerprint)
OWN = "/v1/" + os.environ.get("WAUDIO_APP", "waudio").lower()
OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the hub is on this machine: no proxy
settings = {}
cancelled = set()
out_lock = threading.Lock()


def say(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


class Failed(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def hub(path, body=None, raw=False, timeout=60):
    req = urllib.request.Request(HUB + path, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"})  # (set at hello)
    try:
        with OPEN.open(req, timeout=timeout) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", e.reason)
        except ValueError:
            msg = e.reason
        raise Failed("auth" if e.code == 401 else "denied" if e.code == 403 else "not_ready" if e.code in (429, 502, 503)
                     else "fatal",
                     f"the hub said {e.code}: {msg}") from None
    except OSError as e:
        raise Failed("not_ready", f"the hub can't be reached: {e}") from None
    return data if raw else json.loads(data)


def status(params, cid):
    rows = []
    try:
        models = hub("/v1/models", timeout=10)
        rows.append({"label": "Hub", "value": "reachable", "tone": "ok"})
        rows.append({"label": "LLM profiles", "value": ", ".join(m["id"] for m in models.get("data", [])) or "none",
                     "tone": "info"})
    except Failed as e:
        rows.append({"label": "Hub", "value": str(e), "tone": "bad"})
    rows.append({"label": "Greeting", "value": settings.get("greeting", ""), "tone": "info"})
    return {"title": "Hello, hub", "rows": rows}


def check(params, cid):
    rows = []
    for label, path in (("Can reach the hub", "/v1/models"),):
        try:
            hub(path, timeout=10)
            rows.append({"label": label, "value": "yes", "tone": "ok"})
        except Failed as e:
            rows.append({"label": label, "value": str(e), "tone": "bad"})
    return {"title": "Everything in place?", "rows": rows}


def ask(params, cid):
    out = hub("/v1/chat/completions", {"messages": [{"role": "user", "content": "Say hello in five words."}]})
    return {"ok": True, "message": out["choices"][0]["message"]["content"]}


def speak(params, cid):
    hub(f"{OWN}/speak", {"input": settings.get("greeting", "Hello.")})
    return {"ok": True, "message": "said hello on this Mac"}


class Alive:
    """While a hub call runs, a job still says something every few seconds (the host gives up on a job silent for 10 s:
    a cold model on the hub's side may take longer than that to answer)."""

    def __init__(self, cid, message):
        self.cid, self.message, self.stop = cid, message, threading.Event()

    def __enter__(self):
        threading.Thread(target=self._beat, daemon=True).start()
        return self

    def _beat(self):
        while not self.stop.wait(4):
            say({"id": self.cid, "progress": None, "message": self.message})

    def __exit__(self, *a):
        self.stop.set()


def round_trip(params, cid):
    say({"id": cid, "progress": 0.1, "message": "reading aloud"})
    voice = params.get("voice")
    if not voice:  # never a voice name guessed: one the hub says it has
        voices = hub("/v1/audio/voices", timeout=10).get("voices") or []
        if not voices:
            raise Failed("not_ready", "the hub's read-aloud has no voice")
        voice = voices[0]["name"] if isinstance(voices[0], dict) else voices[0]
    with Alive(cid, "reading aloud"):
        pcm = hub("/v1/audio/speech", {"input": settings.get("greeting", "Hello."), "voice": voice}, raw=True)
    if cid in cancelled:
        raise Failed("cancelled", "stopped before writing it down")
    say({"id": cid, "progress": 0.5, "message": f"{len(pcm) / 48000:.1f} s of sound; writing it down"})
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    with Alive(cid, "writing it down"):
        text = hub("/v1/audio/transcriptions", {"audio": base64.b64encode(out.getvalue()).decode()})["text"]
    return {"ok": True, "message": f"heard: {text}"}


def read_page(params, cid):
    with open(os.path.join(HERE, "sample.png"), "rb") as f:
        image = base64.b64encode(f.read()).decode()
    return {"ok": True, "message": hub(f"{OWN}/ocr", {"image": image})["text"] or "(no text found)"}


def save_note(params, cid):
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "greetings.txt")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')} {settings.get('greeting', '')}\n")
    return {"ok": True, "message": "saved today's greeting"}


METHODS = {"status": status, "check": check, "action:ask": ask, "action:speak": speak, "job:round-trip": round_trip,
           "action:read-page": read_page, "action:save-note": save_note}


def run(msg):
    cid = msg["id"]
    fn = METHODS.get(msg.get("method"))
    try:
        if fn is None:
            raise Failed("user", f"no method {msg.get('method')!r}")
        say({"id": cid, "result": fn(msg.get("params") or {}, cid)})
    except Failed as e:
        say({"id": cid, "error": {"kind": e.kind, "message": str(e)}})
    except Exception as e:  # a surprise is still an answer
        say({"id": cid, "error": {"kind": "fatal", "message": f"{type(e).__name__}: {e}"}})


for line in sys.stdin:  # the host closes stdin to stop it: the loop ends and so does the plugin
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "hello" in msg:
        TOKEN = msg["hello"].get("token", "")
        settings.update(msg["hello"].get("settings") or {})
        say({"hello": {"ok": True}})
    elif "cancel" in msg:
        cancelled.add(msg["cancel"])
    elif "id" in msg:
        threading.Thread(target=run, args=(msg,), daemon=True).start()
