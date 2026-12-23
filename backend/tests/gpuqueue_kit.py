"""Shared setup for the GPU queue's checks (test_modelserver_gpuqueue.py: order and waits; _gpuqueue_controls.py: the
owner's controls; _memory.py, _home.py, _status.py, _waits.py, _failures.py, _sleep.py): a running server whose front door has an LLM (GPU), read-aloud (GPU)
and dictation (CPU) stand-ins at a tenth of the model server's measured times, on one 8 GB card that can't hold the LLM and
read-aloud together; its free memory is what the engines hold (as nvidia-smi would say), and the most it ever held is
kept (`peak`). Every server made here is in `servers`, to stop at the end.
"""
import http.client, json, threading, time
from modelserver_kit import SCRATCH, free_port, http_engine, made, wait_for, MARKER
from speech_kit import voices_folder
from waudio.modelserver import config
from waudio.modelserver.ledger import Ledger
from waudio.modelserver.supervisor import Supervisor

CARD_MIB = 8192
LLM_MIB, TTS_MIB, ASLEEP_MIB = 7400, 4400, 2300  # the model server's measured figures (phase 1)
servers = []


class Arrivals:
    """The queue's arrival numbers (its `seq`), counted: a check waits until a call has really come to the queue."""
    def __init__(self):
        self.n = 0
        self.lock = threading.Lock()

    def __next__(self):
        with self.lock:
            self.n += 1
            return self.n - 1


def server(llm_flags=(), tts_flags=(), llm=None, tts=None, lag_s=0.0, llm_modes=None, mode_models=None, llm_ready=True,
           held=False, **srv):
    """A running server: an LLM (GPU), read-aloud (GPU) and dictation (CPU) stand-ins on one card; every engine call
    recorded with its time. The card's free memory is what the engines hold, as nvidia-smi would say. llm_ready: wait
    for the LLM to be ready (else only for the front door and dictation). held: the LLM's answers are held until the
    check calls d["let_go"]() (so what happens during a running call never races its end)."""
    voices = voices_folder()
    record = SCRATCH / f"queue-{time.time_ns()}.jsonl"
    record.write_text("")
    answers = SCRATCH / f"answer-{time.time_ns()}"  # held: the LLM answers once this is there
    if held:
        llm_flags = (*llm_flags, "--answer-when", str(answers))
    engines = {
        "llm": http_engine("--record", str(record), "--start-s", "1.1", *llm_flags, device="gpu", gpu_mib=LLM_MIB,
                           role="llm", **{"start_timeout_s": 5, "slots": 2, "call_s": 1.0, "ready_s": 1.1, **(llm or {})}),
        "read-aloud": http_engine("--record", str(record), "--voices-dir", str(voices), "--start-s", "0.5", *tts_flags,
                                  device="gpu", role="tts", autostart=False, unload="/v1/unload", load="/v1/load",
                                  **{"gpu_mib": TTS_MIB, "call_s": 0.5, "ready_s": 0.5, **(tts or {})}),
        "dictation": http_engine("--record", str(record), "--asr-say", "language English<asr_text>hello", role="asr", env=MARKER),
    }
    if llm_modes:  # {mode: its extra flags}: the LLM's modes, each its own cmd (the first one it starts in)
        engines["llm"]["modes"] = {m: {"cmd": engines["llm"]["cmd"] + list(flags), "about": f"the {m} way",
                                       **({"model": (mode_models or {})[m]} if m in (mode_models or {}) else {})}
                                   for m, flags in llm_modes.items()}
    port = free_port()
    cfg = config.parse({"server": {"status_file": str(SCRATCH / f"q-{time.time_ns()}" / "status.json"),
                                   "check_every_s": 0.2, "health_failures": 2, "listen": f"127.0.0.1:{port}",
                                   "voices_dir": str(voices), "wait_s": 20, **srv}, "engines": engines})
    sup = None
    peak = {"mib": 0}

    holding_at = {}  # engine -> when it last held its whole memory (lag_s: nvidia-smi shows a freeing late)

    def held():
        total, now = 0, time.monotonic()
        for n, e in sup.engines.items():
            if e.spec.device != "gpu":
                continue
            if e.state in ("starting", "ready", "loading", "unloading", "stopping") or e.ending:
                holding_at[n] = now
                total += e.spec.gpu_mib
            elif now - holding_at.get(n, -1e9) < lag_s:
                total += e.spec.gpu_mib
            elif e.state == "unloaded":
                total += e.spec.unloaded_gpu_mib
        peak["mib"] = max(peak["mib"], total)
        return total

    sup = Supervisor(cfg, ledger=Ledger(cfg, gpu_free=lambda card=0: CARD_MIB - held(), ram_free=lambda: 30000))
    made.append(sup)
    stop = threading.Event()
    t = threading.Thread(target=sup.run, args=(stop,), daemon=True)
    t.start()
    servers.append((stop, t))
    def llm_came():  # ready, or ready and already emptied as idle (a short gpu_free_after_s)
        return sup.engines["llm"].state == "ready" or "llm" in sup.queue.freed_why

    assert wait_for(lambda: sup.front is not None and (not llm_ready or llm_came())
                    and sup.engines["dictation"].state == "ready", within=8), sup.engines["llm"].reason
    sup.queue.seq = Arrivals()  # no call has come yet
    watching = threading.Event()

    def watch():  # the card is never over-full, sampled often
        while not watching.is_set():
            held()
            time.sleep(0.01)

    threading.Thread(target=watch, daemon=True).start()
    servers.append((watching, None))
    return {"sup": sup, "port": port, "record": record, "peak": peak, "stop": stop, "let_go": answers.touch}


def calls(d, path=None):
    out = [json.loads(l) for l in d["record"].read_text().splitlines() if l.strip()]
    return [c for c in out if "method" in c and (path is None or c["path"].split("?")[0] == path)]


def call(port, method, path, body=None, headers=None, timeout=30):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    t = time.monotonic()
    c.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
    r = c.getresponse()
    out = {"status": r.status, "headers": {k.lower(): v for k, v in r.getheaders()}, "body": r.read(),
           "s": time.monotonic() - t}
    c.close()
    return out


def chat(port, text, **kw):
    return call(port, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": text}]}, **kw)


def read(port, text, **kw):
    return call(port, "POST", "/v1/audio/speech", {"input": text, "voice": "tom"}, **kw)


def start(d, maker):
    """Send maker's call from its own thread and wait until it has come to the queue. -> the thread (its result:
    `.got`, None until it is answered)."""
    before = d["sup"].queue.seq.n
    th = threading.Thread(target=lambda: setattr(th, "got", maker()), daemon=True)
    th.got = None
    th.start()
    assert wait_for(lambda: d["sup"].queue.seq.n > before, within=5), "the call came to the queue"
    return th


def waiting(d):
    return len(d["sup"].queue.waiting[0])


def in_order(d, makers, meanwhile=None, gaps=()):
    """Send the calls in makers, each once the one before has come to the queue (gaps: seconds more after each); then
    meanwhile(threads), what a check looks at while the LLM's answers are held; then let them go. -> the calls'
    results, in order."""
    threads = []
    for i, m in enumerate(makers):
        threads.append(start(d, m))
        time.sleep(gaps[i] if gaps else 0)
    if meanwhile:
        meanwhile(threads)
    d["let_go"]()
    for th in threads:
        th.join(40)
    return [th.got for th in threads]


def stop_all():
    for stop, t in servers:
        stop.set()
    for stop, t in servers:
        if t is not None:
            t.join(15)
