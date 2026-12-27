"""mac-driver's language model (mac_driver/llm.py, qwen4.py, models.py): the real worker process, started by the
real command in the real sandbox, running a stand-in engine (a small omlx package of our own, run by this Python).
The stand-in does what the last message says: answers with what it was given, writes words, writes without end,
stays silent, raises or dies; what it was set up with it writes into the worker's temp folder."""
import scratch  # noqa: F401

import io, json, logging, os, signal, struct, subprocess, sys, tempfile, threading, time
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

root = Path(tempfile.mkdtemp(prefix="llm-")).resolve()
os.environ["HOME"] = str(root / "home")  # the data folder is under it: never the owner's

from waudio import budget
from waudio import platforms as osd
from waudio.mac_driver import Trouble, llm, models

SITE = "Python/framework-mlx-base/lib/python3.11/site-packages"
FAKE = {
    f"{SITE}/tiktoken.py": "",
    f"{SITE}/mlx/__init__.py": "",
    f"{SITE}/mlx/core.py": '''
import os
float32 = None
class One:
    def __add__(self, other): return self
def zeros(shape, dtype=None): return One()
def eval(x):
    broken = os.environ["TMPDIR"] + "/break-gpu"
    if os.path.exists(broken):
        os.rename(broken, broken + "-done")
        raise RuntimeError("the chip says no")
    with open(os.environ["TMPDIR"] + "/touches", "a") as f: f.write(".")
def get_active_memory(): return 46_000_000_000
def get_cache_memory(): return 0 if os.path.exists(os.environ["TMPDIR"] + "/emptied") else 1_000_000_000
def clear_cache(): open(os.environ["TMPDIR"] + "/emptied", "w").close()
def device_info(): return {}
def set_wired_limit(n): pass
''',
    "omlx/__init__.py": "",
    "omlx/engine/__init__.py": "",
    "omlx/cache/__init__.py": "",
    "omlx/model_settings.py": "class ModelSettings: pass\n",
    "omlx/scheduler.py": "class SchedulerConfig:\n    def __init__(self, **kw): self.kw = kw\n",
    "omlx/cache/vision_feature_cache.py": '''
import threading
from pathlib import Path
class VisionFeatureSSDCache:
    def __init__(self, cache_dir=None, **kw):
        self._cache_dir = cache_dir
        self._memory_lock, self._memory_bytes = threading.Lock(), 0
        self._memory_cache, self._memory_grid, self._memory_entry_bytes = {}, {}, {}
        if cache_dir: Path(cache_dir).mkdir(parents=True, exist_ok=True)
''',
    "omlx/engine/vlm.py": '''
import asyncio, base64, concurrent.futures, io, json, logging, os, threading, types
from pathlib import Path
from PIL import Image
from ..cache.vision_feature_cache import VisionFeatureSSDCache

TMP = os.environ["TMPDIR"]

def note(word):
    with open(TMP + "/calls", "a") as f: f.write(word + "\\n")

class VLMBatchedEngine:
    def __init__(self, model, **kw):
        self.setup = {"model": model, "scheduler": kw["scheduler_config"].kw, "settings": vars(kw["model_settings"]),
                      "trust": kw["trust_remote_code"], "thinking": kw["enable_thinking"]}
        bits = vars(kw["model_settings"]).get("turboquant_kv_bits")
        scheduler = types.SimpleNamespace(_turboquant_kv_bits=None if os.path.exists(TMP + "/stiff") else bits)
        self.hot, thread = {}, lambda: threading.current_thread().name
        def reset():
            if os.path.exists(TMP + "/clings"): raise RuntimeError("can't let go")
            note("reset on " + thread())
        def clear_hot_cache():
            note("cleared on " + thread())
            self.hot.clear()
        scheduler.reset, scheduler.paged_ssd_cache_manager = reset, types.SimpleNamespace(clear_hot_cache=clear_hot_cache)
        self._engine = types.SimpleNamespace(_mlx_executor=concurrent.futures.ThreadPoolExecutor(1, "gpu"),
                                             engine=types.SimpleNamespace(scheduler=scheduler))

    async def start(self):
        cache = VisionFeatureSSDCache(cache_dir=Path(self.setup["scheduler"]["paged_ssd_cache_dir"]) / "vision_features")
        self.setup["picture_cache"] = str(cache._cache_dir) if cache._cache_dir else None
        self._vision_cache = cache
        self.setup["env"] = {k: os.environ.get(k) for k in
                             ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "PYTHONPYCACHEPREFIX", "HF_HOME",
                              "HF_MODULES_CACHE", "OMLX_BASE_PATH", "TMPDIR")}
        self.setup["chatty"] = [n for n in ("omlx", "mlx_vlm", "transformers") if logging.getLogger(n).isEnabledFor(logging.INFO)]
        Path(TMP + "/setup.json").write_text(json.dumps(self.setup))
        if os.path.exists(TMP + "/slow"):
            note(f"loading {os.getpid()}")
            while os.path.exists(TMP + "/slow"):
                await asyncio.sleep(0.01)

    async def stream_chat(self, messages, **kw):
        Path(TMP + "/asked.json").write_text(json.dumps(kw))
        content = messages[-1]["content"]
        said = content if isinstance(content, str) else [p["text"] for p in content if p["type"] == "text"][0]
        def out(text, why=None):
            return types.SimpleNamespace(new_text=text, prompt_tokens=100, cached_tokens=cached, finish_reason=why)
        cached = self.hot.get("read", 0)
        self.hot["read"] = 40
        if not isinstance(content, str):
            self._vision_cache._memory_cache["screen"] = self._vision_cache._memory_grid["screen"] = b"what it showed"
            self._vision_cache._memory_entry_bytes["screen"] = self._vision_cache._memory_bytes = 14
        if os.path.exists(TMP + "/blind") and not isinstance(content, str):
            raise ValueError("no pictures")
        note("start " + said.split()[0])
        try:
            if said == "echo":
                seen = []
                for m in messages:
                    parts = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
                    for p in parts:
                        if p["type"] == "text":
                            seen.append([m["role"], p["text"]])
                        else:
                            head, data = p["image_url"]["url"].split(",", 1)
                            im = Image.open(io.BytesIO(base64.b64decode(data)))
                            red = [at for at in ((812, 812), (650, 325), (50, 50)) if (dot := im.getpixel(tuple(v * im.width // 1000 for v in at)))[0] > 200 > 60 > dot[1]]
                            seen.append([m["role"], head, im.size, red])
                yield out(json.dumps(seen))
            elif said == "ponder":
                thinks = ["<think>\\n", "click 9\\n", "or</thi", "nk>", "\\n", "\\nclick", " 1"]
                for piece in thinks[-2:] if kw["chat_template_kwargs"]["reasoning_effort"] == "off" else thinks:
                    yield out(piece, "stop")
            elif said == "stubborn":
                for piece in ("<thi", "nk>\\nclick 9\\n", "</think>\\n", "click 1"):
                    yield out(piece, "stop")
            elif said == "lost":
                for piece in ("<think>\\n", "click 9\\n", "click 8\\n"):
                    yield out(piece, "length" if "8" in piece else None)
            elif said == "remember":
                p = self._vision_cache
                yield out(json.dumps([len(p._memory_cache), len(p._memory_grid), len(p._memory_entry_bytes), p._memory_bytes]))
            elif said == "endless":
                while True:
                    await asyncio.sleep(0.01)
                    yield out("x ")
            elif said == "silent":
                await asyncio.sleep(60)
            elif said.startswith("boom"):
                raise ValueError("cannot read: " + said)
            elif said == "die":
                os._exit(3)
            else:
                words = said.split()
                for n, word in enumerate(words[:kw["max_tokens"]], 1):
                    yield out(word + " ", "length" if n == kw["max_tokens"] and len(words) > n else "stop" if n == len(words) else None)
        finally:
            note("end " + said.split()[0])
''',
}


def fake_engine(folder):
    for name, text in FAKE.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    python = llm.engine_paths(folder)[0]
    python.parent.mkdir(parents=True)
    # (it notes what it was started with: Python itself takes __PYVENV_LAUNCHER__ out of what a script would see)
    python.write_text(f'#!/bin/sh\necho "${{__PYVENV_LAUNCHER__-unset}}" > "$TMPDIR/launcher"\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return folder


def fake_model(folder, kind="qwen4_moe", quant=True, size=20_000_000):
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"model_type": kind, **({"quantization": {"bits": 6}} if quant else {})}))
    if size:
        head = json.dumps({"__metadata__": {"format": "mlx"}}).encode()
        scratch.sized(folder / "model.safetensors", struct.pack("<Q", len(head)) + head, size)
    return folder


def user(text):
    return [{"role": "user", "content": text}]


def trouble(do):
    try:
        do()
    except Trouble as e:
        return str(e)
    raise AssertionError("no Trouble")


def until(true, what, seconds=10):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, f"never happened: {what}"
        time.sleep(0.01)


# --- which models can run
library = root / "models"
good = fake_model(library / "Qwen4" / "six-bit")
fake_model(library / "full", quant=False)
fake_model(library / "speech", kind="qwen3_asr")
fake_model(library / "half", size=0)
(library / "notes").mkdir()
found = {m["name"]: m for m in models.scan(library)}
assert set(found) == {"six-bit", "full", "speech", "half"}, found
assert found["six-bit"]["why"] == "" and found["six-bit"]["size_gb"] == 0.02, found["six-bit"]
assert "MLX" in found["full"]["why"] and "Qwen4" in found["speech"]["why"] and "missing" in found["half"]["why"], found

engine = fake_engine(root / "engine")
os.environ["WAUDIO_LLM_ENGINE"] = str(engine)
os.environ["__PYVENV_LAUNCHER__"] = "/nonexistent/python"  # as the app's engine has: must not reach oMLX's Python
tmp = osd.data_dir() / "mac-driver" / "tmp"
assert str(tmp).startswith(str(root)), tmp
cfg = {"model": str(good), "fast_reading": True, "unload_after_minutes": 30, "thinking": "off"}  # (the stand-in thinks only at "ponder")
now = [1000.0]
local = llm.LocalLlm(cfg, clock=lambda: now[0])
calls = lambda: (tmp / "calls").read_text().split("\n")[:-1]

# --- load, and what the engine was set up with
assert local.snapshot() == {"loaded": False, "loading": False, "problem": "", "engine": True, "model": "", "memory_gb": None,
                            "cannot_compress": False}
local.load()
assert local.loaded and local.snapshot()["memory_gb"] == 47.0, local.snapshot()
assert calls() == ["start 1", "end 1", "start Answer:", "end Answer:"], calls()  # warmed up: a screen, then a picture
# an engine that fails on pictures still loads: mac-driver then works from the list alone
local.unload()
(tmp / "blind").write_text("")
local.load()
assert local.loaded, local.snapshot()
local.unload()
(tmp / "blind").rename(tmp / "seeing")
(tmp / "calls").write_text("")
local.load()
setup = json.loads((tmp / "setup.json").read_text())
assert setup["settings"] == {"a8_prefill_enabled": True, "a8_prefill_min_tokens": 128, "mtp_enabled": True, "trust_remote_code": True,
                             "enable_thinking": False, "turboquant_kv_enabled": True, "turboquant_kv_scheme": "affine8", "turboquant_kv_bits": 8.0}, setup
assert setup["scheduler"]["hot_cache_max_size"] == 8 * 1024**3, setup
assert setup["scheduler"]["hot_cache_only"] is True and setup["thinking"] is False and setup["chatty"] == [], setup
never = Path(setup["scheduler"]["paged_ssd_cache_dir"])
assert setup["picture_cache"] is None and not never.exists() and not never.is_relative_to(tmp), setup
env = setup["env"]
assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1" and env["PYTHONPYCACHEPREFIX"] == ""
assert env["TMPDIR"] == str(tmp) and (tmp / "launcher").read_text() == "unset\n", env
assert all(env[k].startswith(str(tmp)) for k in ("HF_HOME", "HF_MODULES_CACHE", "OMLX_BASE_PATH")), env

# --- messages and pictures arrive whole; each picture square, so a place in it is the same in pixels and in thousandths
def drawn(size, box, noise=False):
    im = Image.effect_noise(size, 200).convert("RGB") if noise else Image.new("RGB", size, "white")
    ImageDraw.Draw(im).rectangle(box, fill=(255, 0, 0))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=95)
    return out.getvalue()


jpeg, other = drawn((2800, 1400), (2100, 1050, 2450, 1225), noise=True), drawn((400, 900), (0, 0, 40, 90))
assert len(jpeg) > 3_000_000, len(jpeg)
talk = [{"role": "system", "content": "rules 規則"},
        {"role": "user", "content": [{"type": "picture", "jpeg": jpeg}, {"type": "text", "text": "one"}]},
        {"role": "assistant", "content": "click 1"},
        {"role": "user", "content": [{"type": "picture", "jpeg": other}, {"type": "text", "text": "echo"}]}]
answer = local.stream(talk)
data = "data:image/jpeg;base64"
assert json.loads(answer.text) == [["system", "rules 規則"], ["user", data, [1000, 1000], [[812, 812]]], ["user", "one"],
                                   ["assistant", "click 1"], ["user", data, [1000, 1000], [[50, 50]]], ["user", "echo"]]
assert talk[1]["content"][0]["jpeg"] is jpeg, "the caller's messages were changed"
# a part of a picture, enlarged: the box at 750-875 across and down fills the lower right of the part from 688
closer = local.stream([{"role": "user", "content": [{"type": "picture", "jpeg": jpeg, "part": (688, 688, 125, 125)},
                                                    {"type": "text", "text": "echo"}]}])
assert json.loads(closer.text)[0] == ["user", data, [1000, 1000], [[812, 812]]], closer.text
closer = local.stream([{"role": "user", "content": [{"type": "picture", "jpeg": jpeg, "part": (750, 750, 125, 125)},
                                                    {"type": "text", "text": "echo"}]}])
assert json.loads(closer.text)[0] == ["user", data, [1000, 1000], [[812, 812], [650, 325], [50, 50]]], closer.text
closer = local.stream([{"role": "user", "content": [{"type": "picture", "jpeg": jpeg, "part": (688, 688, 125, 125), "side": 704},
                                                    {"type": "text", "text": "echo"}]}])
assert json.loads(closer.text)[0] == ["user", data, [704, 704], [[812, 812]]], closer.text
asked = json.loads((tmp / "asked.json").read_text())
assert asked == {"max_tokens": 300, "temperature": 0.0, "top_p": 1.0, "top_k": 0, "repetition_penalty": 1.0,
                 "presence_penalty": 0.0, "chat_template_kwargs": {"reasoning_effort": "off"}}, asked

# --- text comes piece by piece, in order; reading ahead asks for one token
pieces = []
answer = local.stream(user("open the work folder"), on_text=pieces.append)
assert pieces == ["open ", "the ", "work ", "folder "] and answer.text == "".join(pieces), pieces
assert (answer.stopped, answer.prompt_tokens, answer.reused_tokens) == (False, 100, 40) and 0 <= answer.first_s <= answer.total_s
assert local.read(user("a screen")) is None
assert json.loads((tmp / "asked.json").read_text())["max_tokens"] == 1

# --- the advanced settings of an answer count from the next one; what it thinks is never handed on
cfg.update(thinking="low", temperature=0.7, top_p=0.9, top_k=20, answer_tokens=1000)
pieces, answer = [], None
answer = local.stream(user("ponder"), on_text=pieces.append)
assert "".join(pieces) == answer.text == "click 1" and answer.first_s is not None, (pieces, answer)
assert json.loads((tmp / "asked.json").read_text()) == {
    "max_tokens": 1000 + llm.THINKING_TOKENS, "thinking_budget": llm.THINKING_TOKENS, "temperature": 0.7, "top_p": 0.9, "top_k": 20,
    "repetition_penalty": 1.0, "presence_penalty": 0.0, "chat_template_kwargs": {"reasoning_effort": "low"}}
local.read(user("a screen"))  # read ahead as it will be asked, or it is read twice
asked = json.loads((tmp / "asked.json").read_text())
assert asked["max_tokens"] == 1 and asked["chat_template_kwargs"] == {"reasoning_effort": "low"}, asked
assert local.stream(user("ponder"), think=False).text.strip() == "click 1"
easy = json.loads((tmp / "asked.json").read_text())
assert easy["chat_template_kwargs"] == {"reasoning_effort": "off"} and "thinking_budget" not in easy, easy
for key, nonsense in (("thinking", True), ("temperature", "hot"), ("top_p", 0), ("top_k", True), ("answer_tokens", 10**9)):
    cfg[key] = nonsense  # a file edited by hand: the usual value
assert local.stream(user("ponder")).text == "click 1"
for level in ("low", "off"):  # cut off before it had thought to the end, or thinking though told not to: no word of it
    cfg["thinking"], pieces = level, []
    answer = local.stream(user("lost"), on_text=pieces.append)
    assert (answer.text, pieces, answer.cut) == ("", [], True), (level, answer, pieces)
    assert local.stream(user("stubborn"), on_text=pieces.append).text == "".join(pieces) == "click 1", (level, pieces)
cfg["thinking"] = True
local.stream(user("ponder"))
asked = json.loads((tmp / "asked.json").read_text())
assert (asked["max_tokens"], asked["temperature"], asked["top_p"], asked["top_k"]) == (300 + llm.THINKING_TOKENS, 0.0, 1.0, 0), asked
assert asked["chat_template_kwargs"] == {"reasoning_effort": "low"}, asked
for key in ("temperature", "top_p", "top_k", "answer_tokens"):
    del cfg[key]
cfg["thinking"] = "off"
local.stream(user("no thoughts"))
assert "thinking_budget" not in json.loads((tmp / "asked.json").read_text())


# --- stop: while it writes, while it is still reading, and before it starts
def stopped_in(text, after):
    """A call stopped `after` seconds in -> (its answer, how long it took to come back once stopped)."""
    stop, at, got = threading.Event(), [], []
    timer = threading.Timer(after, lambda: (at.append(time.monotonic()), stop.set()))
    timer.start()
    answer = local.stream(user(text), on_text=got.append, stop=stop.is_set, max_tokens=100000)
    return answer, time.monotonic() - at[0], got


answer, took, got = stopped_in("endless", 0.3)
assert answer.stopped and got and took < 0.15, (answer, took)
assert calls()[-2:] == ["start endless", "end endless"], "the engine's request was not dropped"
answer, took, got = stopped_in("silent", 0.3)
assert answer.stopped and answer.text == "" and answer.first_s is None and took < 0.15, (answer, took)
assert calls()[-1] == "end silent", calls()
assert not local.stream(user("open the work folder")).cut
answer = local.stream(user("open the work folder"), max_tokens=2)
assert answer.cut and answer.text == "open the ", answer
before = calls()
assert local.stream(user("never"), stop=lambda: True).stopped and calls() == before

# --- a second call waits for the first; one that is stopped while waiting comes back
stop, first, second = threading.Event(), threading.Event(), []
running = threading.Thread(target=lambda: local.stream(user("endless"), on_text=lambda t: first.set(), stop=stop.is_set, max_tokens=100000))
running.start()
assert first.wait(10)
assert local.stream(user("skipped"), stop=lambda: True).stopped
waiting = threading.Thread(target=lambda: second.append(local.stream(user("second"))))
waiting.start()
waiting.join(0.3)
assert waiting.is_alive() and not second, "the second call didn't wait"
stop.set()
running.join(10)
waiting.join(10)
assert second[0].text == "second ", second
assert calls()[-4:] == ["start endless", "end endless", "start second", "end second"], calls()

# --- kept awake: a small graphics task while on, none after
touches = lambda: len((tmp / "touches").read_text()) if (tmp / "touches").exists() else 0
assert touches() == 0
local.awake(True).join(10)
until(lambda: touches() >= 2, "a tick every half second")
local.awake(False).join(10)
local.read(user("after"))  # the worker has had the "off" by now: calls go in order
quiet = touches()
time.sleep(1.2)  # two ticks' time: nothing may happen in it
assert touches() == quiet, (quiet, touches())

# --- the end of a session: what was said and shown is forgotten before anything else is asked, the model stays
picture = [{"role": "user", "content": [{"type": "picture", "jpeg": other}, {"type": "text", "text": "look"}]}]
local.stream(picture)
assert local.stream(user("once more")).reused_tokens == 40 and json.loads(local.stream(user("remember")).text) == [1, 1, 1, 14]
pid, before = local.worker.pid, len(calls())
local.awake(True).join(10)
assert not any("on gpu" in c for c in calls()[before:]), "forgotten as a session begins"
local.awake(False).join(10)
assert [c.rsplit("_", 1)[0] for c in calls()[before:]] == ["reset on gpu", "cleared on gpu"], calls()[before:]
assert local.loaded and local.worker.pid == pid and local.snapshot()["memory_gb"] == 46.0, local.snapshot()
answer = local.stream(user("remember"))
assert answer.reused_tokens == 0 and json.loads(answer.text) == [0, 0, 0, 0], answer
local.stream(user("and"))
assert calls()[-2:] == ["start and", "end and"] and local.stream(user("so on")).reused_tokens == 40, "forgotten once, not at every call"
local.to_forget, before = True, len(calls())  # the next session asks before the thread above came to it
local.read(user("next"))
assert [c.split()[0] for c in calls()[before:]] == ["reset", "cleared", "start", "end"], calls()[before:]
(tmp / "clings").touch()  # one that can't forget is unloaded: that forgets too
local.awake(False).join(10)
assert not local.loaded
(tmp / "clings").rename(tmp / "lets-go")
assert local.stream(user("a new one")).text == "a new one " and local.worker.pid != pid

# --- idle unload: after the set time without use, never during a session, never when set to 0
now[0] += 29 * 60
local.idle()
assert local.loaded
local.awake(True).join(10)
now[0] += 3600
local.idle()
assert local.loaded, "unloaded during a session"
local.awake(False).join(10)
local.idle()
assert local.loaded, "the session's end counts as a use"
cfg["unload_after_minutes"] = 0
now[0] += 24 * 3600
local.idle()
assert local.loaded
cfg["unload_after_minutes"] = 30
local.idle()
assert not local.loaded and local.snapshot()["memory_gb"] is None

# --- a worker that died loads again, mid-call or while idle
(tmp / "calls").write_text("")
local.load()
pid = local.worker.pid
assert "stopped unexpectedly" in trouble(lambda: local.stream(user("die")))
assert not local.loaded
assert local.stream(user("again")).text == "again " and local.worker.pid != pid
os.kill(local.worker.pid, signal.SIGKILL)
local.worker.proc.wait(10)
assert not local.loaded and local.stream(user("once more")).text == "once more "

# --- the model's own error: its kind only, never what it was given
class Kept(logging.Handler):
    lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


kept = Kept()
logging.getLogger("waudio").addHandler(kept)
assert "couldn't answer" in trouble(lambda: local.stream(user("boom SECRETWORDS")))
assert any("ValueError" in line for line in kept.lines) and not any("SECRETWORDS" in line for line in kept.lines), kept.lines
assert local.loaded
local.unload()
assert not local.loaded

# --- a ticker that ended is started again
local.load()
(tmp / "break-gpu").touch()
local.awake(True).join(10)
until((tmp / "break-gpu-done").exists, "a tick that fails")
local.read(user("the ticker has ended by now"))
ended = touches()
local.worker.call("awake", {"on": True})
until(lambda: touches() > ended, "ticking again")
local.awake(False).join(10)


# --- a session that starts just as idle() looks keeps the model
class Arriving:
    def __init__(self, lock):
        self.lock = lock

    def acquire(self, **kw):
        local.keep_awake = True
        return self.lock.acquire(**kw)

    def release(self):
        self.lock.release()


real, local.lock = local.lock, Arriving(local.lock)
now[0] += 3600
local.idle()
local.lock, local.keep_awake = real, False
assert local.loaded, "unloaded under a starting session"

# --- a changed model or fast reading counts at the next load, not before
other_model = fake_model(library / "other")
pid = local.worker.pid
cfg.update(model=str(other_model), fast_reading=False)
assert local.snapshot()["model"] == str(good), "the chosen model is not the loaded one"
local.read(user("still the old one"))
local.load()
setup = json.loads((tmp / "setup.json").read_text())
assert local.worker.pid == pid and setup["model"] == str(good) and setup["settings"]["a8_prefill_enabled"] is True
local.unload()
local.load()
setup = json.loads((tmp / "setup.json").read_text())
assert setup["model"] == str(other_model) and setup["settings"]["a8_prefill_enabled"] is False, setup
cfg.update(model=str(good), fast_reading=True)
local.unload()

# --- and so do the advanced settings of the engine; one it can't do for this model is said
KEYS = ("mtp_enabled", "mtp_fixed_depth", "turboquant_kv_enabled", "turboquant_kv_scheme", "turboquant_kv_bits", "a8_prefill_min_tokens")
for own, want, cache, stiff in (
        ({"draft": "2", "compress_bits": 8, "cache_gb": 16, "fast_reading_from": 512}, [True, 2, True, "affine8", 8.0, 512], 16, False),
        ({"draft": 9, "compress_bits": "4", "cache_gb": -1, "fast_reading_from": None}, [True, None, True, "affine8", 8.0, 128], 8, False),
        ({"draft": "off", "compress_bits": 4}, [False, None, True, "affine4", 4.0, 128], 8, True),
        ({"compress_bits": 0}, [True, None, False, None, None, 128], 8, False)):  # (not asked for: nothing to say)
    if stiff:
        (tmp / "stiff").write_text("")
    cfg.update(own)
    local.load()
    setup = json.loads((tmp / "setup.json").read_text())
    assert [setup["settings"].get(k) for k in KEYS] == want and setup["scheduler"]["hot_cache_max_size"] == cache * 1024**3, (own, setup)
    assert local.snapshot()["cannot_compress"] is stiff, own
    local.unload()
    assert local.snapshot()["cannot_compress"] is False
    for key in own:
        del cfg[key]
(tmp / "stiff").rename(tmp / "supple")


# --- a load under way: a call stopped during it comes back at once and the load goes on; an unload ends it
def slow_load():
    (tmp / "calls").write_text("")
    (tmp / "slow").touch()


loading_pid = lambda: next((int(c.split()[1]) for c in calls() if c.startswith("loading ")), 0)


def in_thread(do):
    got = []
    thread = threading.Thread(target=lambda: got.append(do()), daemon=True)
    thread.start()
    return thread, got


for method in (local.stream, local.read):
    slow_load()
    stop = threading.Event()
    thread, got = in_thread(lambda: method(user("during the load"), stop=stop.is_set))
    until(loading_pid, "the load")
    assert local.loading and local.snapshot()["loading"] and thread.is_alive() and local.snapshot()["model"] == str(good)
    at = time.monotonic()
    stop.set()
    thread.join(10)
    assert time.monotonic() - at < 0.15 and local.loading and not local.loaded, time.monotonic() - at
    assert got == [None] if method == local.read else got[0].stopped and got[0].text == "", got
    pid = loading_pid()
    (tmp / "slow").unlink()
    local.load()
    assert local.loaded and local.worker.pid == pid, "the load didn't go on"
    local.unload()

slow_load()
loader, _ = in_thread(local.load)
until(loading_pid, "the load")
waiting, got = in_thread(lambda: local.stream(user("waiting for the load")))
until(local.lock.locked, "the call to be waiting")
queued, later = in_thread(lambda: local.stream(user("behind it")))
queued.join(0.2)
pid, at = loading_pid(), time.monotonic()
ending, _ = in_thread(local.unload)
ending.join(10)
assert not ending.is_alive() and time.monotonic() - at < 1, "the unload waited for the load"
for thread in (loader, waiting, queued):
    thread.join(10)
    assert not thread.is_alive()
assert got[0].stopped and later[0].stopped and not local.loaded and not local.loading and local.snapshot()["problem"] == ""
assert [c for c in calls() if c.startswith(("loading", "start waiting", "start behind"))] == [f"loading {pid}"], calls()
try:
    os.kill(pid, 0)
    raise AssertionError("the loading worker still runs")
except ProcessLookupError:
    pass
(tmp / "slow").unlink()

# --- a folder that can't be made is told in the owner's words
(root / "full").mkdir()
(root / "full" / "Library").write_text("a file where the folder should go")
os.environ["HOME"] = str(root / "full")
assert "can't make its folder" in trouble(llm.LocalLlm(cfg).load)
os.environ["HOME"] = str(root / "home")

# --- why it can't load, in the owner's words; the last one stays in the snapshot until a load works
poor = llm.LocalLlm(cfg)
poor.budget = budget.Budget({}, total=lambda: 128 * budget.GIB, free=lambda: 0.02, pressure=lambda: 1)  # no room
poor.budget.add("llm", "the language model", lambda: poor.loaded, poor.size, lambda: 0, lambda: poor.idling, poor.release)
message = trouble(poor.load)
assert "Not enough memory for the language model" in message and poor.snapshot()["problem"] == message and not poor.loaded, message
assert not poor.budget.loads, "a refused load holds no room"
# the text already read that its worker keeps in memory counts too, as it was loaded
weights = budget.estimate(str(good))
for cache, fits in ((8, False), (2, True)):
    one = llm.LocalLlm({**cfg, "cache_gb": cache})
    one.budget = budget.Budget({}, total=lambda: 10 * budget.GIB, free=lambda: 100.0, pressure=lambda: 1)  # 6 GB may be used
    one.budget.add("llm", "the language model", lambda: one.loaded, one.size, lambda: 0, lambda: one.idling, one.release)
    if not fits:
        assert "needs about 8 GB" in trouble(one.load), one.problem
        continue
    one.load()
    one.cfg["cache_gb"] = 32  # counts from the next load
    assert one.size() == weights + 2 and one.budget.held() == {"llm": weights + 2}, (one.size(), weights)
    assert json.loads((tmp / "setup.json").read_text())["scheduler"]["hot_cache_max_size"] == 2 * 1024**3
    one.unload()
assert "no model" in trouble(llm.LocalLlm({"model": str(library / "gone")}).load)
assert "can't run" in trouble(llm.LocalLlm({"model": str(library / "speech")}).load)
os.environ["WAUDIO_LLM_ENGINE"] = str(root / "nothing")
assert "packaging/macos/README.md" in trouble(local.load) and local.snapshot()["engine"] is False
os.environ["WAUDIO_LLM_ENGINE"] = str(engine)
sandbox, llm.SANDBOX = llm.SANDBOX, str(root / "no-sandbox-exec")
assert "sandbox" in trouble(local.load) and not local.loaded
llm.SANDBOX = sandbox
local.load()
assert local.snapshot()["problem"] == ""
local.unload()

# --- the sandbox really refuses: a connection, and a write outside its folder
import socket

server = socket.create_server(("127.0.0.1", 0))
assert not str(root).startswith("/private/var/folders"), "this check needs an outside place the profile doesn't allow"
probe = f"""import socket
for what, do in (("connect", lambda: socket.create_connection(("127.0.0.1", {server.getsockname()[1]}), 5)),
                 ("outside", lambda: open({str(root / "outside")!r}, "w")), ("inside", lambda: open({str(tmp / "inside")!r}, "w"))):
    try: do(); print(what, "done")
    except PermissionError: print(what, "refused")
"""
argv = llm.command(engine, tmp.resolve())[0]
boxed = argv[:argv.index(str(llm.engine_paths(engine)[0]))] + [sys.executable, "-c", probe]
said = subprocess.run(boxed, capture_output=True, text=True, timeout=20).stdout.split("\n")[:3]
assert said == ["connect refused", "outside refused", "inside done"], said
assert not (root / "outside").exists() and (tmp / "inside").exists()
free = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=20).stdout.split("\n")[0]
assert free == "connect done", "the probe's connection fails without the sandbox too"
server.close()

# --- the copy script takes only the tried version, and touches nothing otherwise
newer = root / "newer"
(newer / "omlx").mkdir(parents=True)
(newer / "omlx" / "_version.py").write_text('__version__ = "0.9.0"\n')
script = Path(__file__).resolve().parents[2] / "packaging" / "macos" / "copy_llm_engine.py"
r = subprocess.run([sys.executable, str(script), "--from", str(newer), "--to", str(root / "copy")], capture_output=True, text=True, timeout=30)
assert r.returncode == 1 and "0.9.0" in r.stderr and not (root / "copy").exists(), r

# --- a new copy replaces the old one only once it is in place
import importlib.util

spec = importlib.util.spec_from_file_location("copy_llm_engine", script)
copier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(copier)
trashed = []
copier.trash = lambda path: trashed.append(Path(path).rename(root / f"trashed-{len(trashed)}"))
target, building = root / "swap" / "engine", root / "swap" / ".engine.new"
for folder, word in ((target, "old"), (building, "new")):
    folder.mkdir(parents=True)
    (folder / "which").write_text(word)
rename = Path.rename


def failing(self, to):
    if self == building:
        raise OSError("no")
    return rename(self, to)


Path.rename = failing
try:
    copier.swap_in(building, target)
    raise AssertionError("the failure was swallowed")
except OSError:
    pass
finally:
    Path.rename = rename
assert (target / "which").read_text() == "old" and not trashed, "the old copy is not back"
copier.swap_in(building, target)
assert (target / "which").read_text() == "new" and len(trashed) == 1 and (trashed[0] / "which").read_text() == "old"

print("ok: mac-driver's language model")
