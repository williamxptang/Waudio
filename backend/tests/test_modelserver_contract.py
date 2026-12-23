#!/usr/bin/env python3
"""The model server's contract (backend/waudio/modelserver/contract.json, packaging/linux/CONTRACT.md): the server serves
every live service it lists and says which it offers at GET /v1/contract without starting the LLM; the hub sends and
reads only what it lists; the names, LLM paths, sound and errors the server uses are the contract's; the written
contract says what the data says. The hub runs without the server's code (server split phase 2): it starts and serves
with every module of the server unimportable and imports none of them, and its copies of the contract and of the
speech-call reader and WAV helpers answer as the server's own do, until the server moves to its own repo. The server
runs without the app's code (server split phase 3): its folder alone, copied into an empty tree, serves its contract, an
LLM call and a page read by its own model worker, loading nothing of the app; none of its modules imports the app's;
its copies of the app's code are that code but for what the server left out; its name and version are the app's.
Its names are the contract's (server split phase 4): renamed, the same folder still serves and reads only the
contract's paths and headers.

  python3 backend/tests/test_modelserver_contract.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import ast, base64, collections, functools, http.client, inspect, io, json, os, re, shutil, socket, struct, subprocess, sys, tempfile, textwrap, wave
from pathlib import Path
from scratch import free_port
from front_kit import ask as door_ask, close_doors, door, records
from hub_kit import ask, hub, png, server, stop_all, wav_clip
from modelserver_kit import HERE, ROOT
from waudio import VERSION
from waudio.hub import backends, server_contract, speechcall
from waudio.modelserver import config, contract, front, speech

BACKEND = ROOT / "backend"
C = contract.load()
LIVE = [s for s in C["services"] if s["status"] == "live"]


def paths_of(s):
    """A service's paths (the llama-server row lists several)."""
    return s["path"].split()


def served(method, path):
    """Is (method, path) a live service the contract lists?"""
    return any(path in paths_of(s) and s["method"] in (method, "ANY") for s in LIVE)


def fields(words):
    """The field names a contract entry lists in its first {…}, nested ones left out: "{text, language: x, raw}" ->
    {text, language, raw}; "server {state}, engines {name: {role}}" -> {state}."""
    depth, top = 0, ""
    for ch in words[words.index("{"):]:
        depth += (ch == "{") - (ch == "}")
        if depth == 1 and ch != "{":
            top += ch
        if depth == 0:
            break
    return {m.group(1) for part in top.split(",") if (m := re.match(r"\s*([a-z_]+)", part))}


def own_error(body):
    """Is this an error the server made itself (the contract's shape: {"error": {"code", "message", "type"}})?"""
    try:
        e = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return False
    return isinstance(e, dict) and {"code", "message", "type"} <= set(e)


def call(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    data = json.dumps(body).encode() if body is not None else None
    c.request(method, path, body=data, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    out = (r.status, r.read())
    c.close()
    return out


def the_server_says_what_it_offers_without_starting_the_llm():
    d = door(autostart=False)  # its one engine, the LLM, stopped
    status, headers, body = door_ask(d["port"], "GET", contract.PATH)
    assert status == 200, (status, body)
    got = json.loads(body)
    assert got["version"] == C["contract"] and got["server_version"] == VERSION and got["server"], got
    assert set(got) == fields(contract.service("contract")["answer"]), sorted(got)
    assert got["services"]["chat"] == "live", got  # its engine's role
    assert got["services"]["transcriptions"] == "off" and got["services"]["ocr"] == "off", got  # roles no engine has
    assert got["services"]["embeddings"] == "planned" and got["services"]["search"] == "planned", got
    assert set(got["services"]) == {s["name"] for s in C["services"]}, got
    assert d["sup"].engines["llm"].state == "stopped", d["sup"].engines["llm"].state  # never started for it
    assert not records(d), records(d)  # and never reached it
    assert door_ask(d["port"], "POST", contract.PATH, {})[0] == 405
    for path in (contract.PATH + "/", contract.PATH + "?x=1"):  # its slash and a query: the same answer
        assert json.loads(door_ask(d["port"], "GET", path)[2])["version"] == C["contract"], path
    status, headers, body = door_ask(d["port"], "HEAD", contract.PATH)
    assert status == 200 and body == b"" and int(headers["content-length"]) > 0, (status, headers, body)
    status, _, body = door_ask(d["port"], "GET", "/status")  # how a caller tells a server with a contract from an older one
    assert status == 200 and json.loads(body)["contract"] == C["contract"], body[:300]
    assert not records(d) and d["sup"].engines["llm"].state == "stopped"


def raw(port, data):
    """Bytes sent as they are; -> the answer's status and body."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(data)
        got = b""
        while chunk := sock.recv(65536):
            got += chunk
    head, _, body = got.partition(b"\r\n\r\n")
    return int(head.split()[1]), body


def the_servers_own_errors_take_the_contracts_shape():
    d = door(autostart=False)
    status, headers, body = door_ask(d["port"], "GET", "/props")  # a quick path while the LLM isn't ready
    e = json.loads(body)["error"]
    assert status == 503 and e["code"] == 503 and e["type"] == "unavailable_error" and e["message"], body
    assert int(headers["retry-after"]) >= 1 and headers[contract.header("state").lower()] == "stopped", headers
    status, headers, body = door_ask(d["port"], "GET", "/nothing")
    assert status == 404 and json.loads(body)["error"]["type"] == "invalid_request_error", body
    for data in (b"TRACE / HTTP/1.1\r\nHost: x\r\n\r\n", b"GET / HTTP/9.9\r\n\r\n"):  # the standard library's own errors (a method, a version)
        status, body = raw(d["port"], data)
        e = json.loads(body)["error"]
        assert status >= 400 and e["code"] == status and e["type"] == "invalid_request_error", (data, status, body)
    assert not records(d)


def every_live_service_in_the_contract_is_served(p):
    """Each live path answers as a served path, never 404 (a role this server has)."""
    port = p["port"]
    voice = json.loads(call(port, "GET", "/v1/audio/voices")[1])["voices"][0]
    bodies = {
        ("POST", "/gpu"): {"free_after": 600},
        ("POST", "/v1/audio/transcriptions"): {"audio": base64.b64encode(wav_clip(0.5)).decode()},
        ("POST", "/v1/audio/speech"): {"input": "Hi.", "voice": voice, "response_format": "pcm"},
        ("POST", contract.service("ocr")["path"]): {"image": base64.b64encode(png()).decode()},
        ("POST", "/v1/chat/completions"): {"messages": [{"role": "user", "content": "hi"}]},
        ("POST", "/v1/completions"): {"prompt": "hi"},
    }
    said = json.loads(call(port, "POST", "/v1/audio/transcriptions", bodies[("POST", "/v1/audio/transcriptions")])[1])
    assert set(said) == fields(contract.service("transcriptions")["answer"]), sorted(said)  # every field, nothing more
    status = json.loads(call(port, "GET", "/status")[1])
    listed = contract.service("status")["answer"].split(": ", 1)[1]  # "server {…}, time, … contract (its version)"
    while re.search(r"\{[^{}]*\}|\([^()]*\)", listed):
        listed = re.sub(r"\{[^{}]*\}|\([^()]*\)", "", listed)  # nested fields and notes left out: the names alone
    listed = {part.split()[0] for part in listed.split(",") if part.strip()}
    gpu = any(e["device"] == "gpu" for e in status["engines"].values())
    assert set(status) == listed - (set() if gpu else {"gpu_free_mib"}), sorted(set(status) ^ listed)  # each, both ways
    assert fields(contract.service("status")["answer"]) <= set(status["server"]), status["server"]  # server {…}
    engine_fields = set(re.search(r"engines \{name: \{([^}]*)\}", contract.service("status")["answer"]).group(1).split(", "))
    assert len(engine_fields) >= 5 and all(engine_fields <= set(e) for e in status["engines"].values()), \
        (engine_fields, status["engines"])
    tried = 0
    for s in LIVE:
        for path in paths_of(s):
            method = "GET" if s["method"] == "ANY" else s["method"]  # llama-server's own paths: any method passes
            status, body = call(port, method, path, bodies.get((method, path)))
            # an LLM path is the LLM's to answer: passed on to it is served (the stand-in LLM knows fewer paths than
            # llama-server). Every error the server makes itself has the contract's shape (checked above), so an
            # error without it came from the engine: the call was passed on.
            passed = s.get("role") == "llm" and not own_error(body)
            assert passed or status not in (404, 405), (s["name"], path, status, body[:200])
            assert status < 500, (s["name"], path, status, body[:200])
            tried += 1
    assert tried >= 30, tried


def every_gpu_control_answers_as_the_contract_says():
    """Each control on a server whose LLM is on the GPU with two modes answers with one of the contract's shapes, every
    shape seen; the refusals it lists come as listed."""
    g = server(llm_modes={"lite": (), "fast": ()})
    port, words = g["port"], contract.service("gpu controls")["answer"]
    shapes = [frozenset(fields(words[i:])) for i, ch in enumerate(words) if ch == "{"]
    assert len(shapes) == 5, shapes
    seen = set()
    for control in ({"free_after": 600}, {"reserve": 60}, {"reserve": None}, {"free_after": -1},
                    {"mode": {"llm": "fast"}}, {"pin": "llm"}, {"pin": None}, {"free": "llm"}):
        status, body = call(port, "POST", "/gpu", control)
        assert status == 200 and frozenset(json.loads(body)) in shapes, (control, status, body)
        seen.add(frozenset(json.loads(body)))
    assert seen == set(shapes), sorted(map(sorted, set(shapes) - seen))
    assert call(port, "POST", "/gpu", {"pin": "nobody"})[0] == 400  # a control it can't take
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", "/gpu", b"pin", {"Content-Type": "text/plain"})
    r = c.getresponse()
    assert r.status == 415 and own_error(r.read()), r.status  # not JSON
    c.close()
    assert call(port, "PUT", "/gpu", {})[0] == 405
    d = door(control_from=["10.9.9.9"])  # this caller isn't one of the owner's control addresses
    assert door_ask(d["port"], "POST", "/gpu", {"free_after": 600})[0] == 403


def an_engine_that_fails_a_call_says_its_state(p):
    """The OCR worker can't read the page: a 503 with when to try again and what the engine is doing."""
    c = http.client.HTTPConnection("127.0.0.1", p["port"], timeout=20)
    c.request("POST", contract.service("ocr")["path"], json.dumps({"image": base64.b64encode(png(1, 1)).decode()}),
              {"Content-Type": "application/json"})
    r = c.getresponse()
    body = r.read()
    c.close()
    assert r.status == 503 and json.loads(body)["error"]["type"] == "unavailable_error", (r.status, body)
    assert int(r.getheader("Retry-After")) >= 1 and r.getheader(contract.header("state")) == "ready", r.getheaders()


def the_hub_sends_and_reads_only_what_the_contract_lists(p):
    h = hub({"asr": ["server"], "tts": ["server"], "ocr": ["server"]}, server_port=p["relay"].port)
    token = h.callers.add("contract")
    assert ask(h, "POST", "/v1/audio/transcriptions", {"audio": base64.b64encode(wav_clip(0.5)).decode()},
               token)["status"] == 200
    assert ask(h, "POST", "/v1/audio/speech", {"input": "Hi.", "voice": "rose"}, token)["status"] == 200
    own = contract.service("ocr")["path"]
    assert ask(h, "POST", own, {"image": base64.b64encode(png()).decode()}, token)["status"] == 200
    wire = bytes(p["relay"].sent)
    asked = re.findall(rb"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (/\S*) HTTP/1\.[01]\r\n((?:[^\r\n]+\r\n)*)\r\n", wire)
    assert {(m, t.split(b"?")[0]) for m, t, _ in asked} >= {
        (b"POST", b"/v1/audio/transcriptions"), (b"POST", b"/v1/audio/speech"), (b"POST", own.encode())}, \
        [(m, t) for m, t, _ in asked]  # the three calls went through the relay (the LLM is Wbridge's: never the model server's)
    request_headers = {v["name"].lower() for v in C["headers"].values() if v["on"] == "request"}
    for method, target, head in asked:
        path = target.decode().split("?", 1)[0]
        assert served(method.decode(), path), f"the hub called {method.decode()} {path}: not in the contract"
        sent = {l.split(b":", 1)[0].decode().lower() for l in head.split(b"\r\n") if l}
        ours = {n for n in sent if n.startswith("x-")}
        assert ours <= request_headers, f"the hub sent {sorted(ours - request_headers)}: not in the contract"
        if method == b"POST":  # a service call says how long it waits and its class
            assert request_headers <= ours, f"{path}: the hub left out {sorted(request_headers - ours)}"
    answers = re.findall(rb"HTTP/1\.[01] \d{3}[^\r\n]*\r\n((?:[^\r\n]+\r\n)*)\r\n", wire)
    answer_headers = {v["name"].lower() for v in C["headers"].values() if v["on"] == "answer"}
    said = {l.split(b":", 1)[0].decode().lower() for head in answers for l in head.split(b"\r\n") if l}
    assert len(answers) >= 4 and "content-type" in said, (len(answers), said)  # the answers were read
    assert {n for n in said if n.startswith("x-")} <= answer_headers, said
    assert {"x-sample-rate", "x-sample-format"} <= said, said  # read-aloud's sound says its format


def the_names_the_server_and_hub_use_are_the_contracts():
    for key, server_name, hub_name in (("wait", front.WAIT_HEADER, backends.WAIT_HEADER),
                                       ("priority", front.PRIORITY_HEADER, backends.PRIORITY_HEADER),
                                       ("state", front.STATE_HEADER, backends.STATE_HEADER)):
        assert server_name == hub_name == contract.header(key), (key, server_name, hub_name, contract.header(key))
    assert front.OCR_PATH == contract.service("ocr")["path"]
    assert contract.service("contract")["path"] == contract.PATH
    assert list(config.PRIORITIES) == C["priorities"], (config.PRIORITIES, C["priorities"])
    # every state the server can say: each engine state it sets, and the GPU kept free
    states = set()
    for f in (ROOT / "backend" / "waudio" / "modelserver").glob("*.py"):  # an engine's _set(state, …), wherever it is called
        states |= {n.args[0].value for n in ast.walk(ast.parse(f.read_text())) if isinstance(n, ast.Call)
                   and getattr(n.func, "attr", "") == "_set" and n.args and isinstance(n.args[0], ast.Constant)}
    assert len(states) >= 8, states
    assert states | {"reserved"} == set(C["states"]), (sorted(states | {"reserved"}), C["states"])


def the_request_fields_are_the_ones_the_server_reads():
    """Every field the contract lists for dictation and read-aloud is read and kept by the server, and none other."""
    speak = {"input": "Hi", "voice": "v", "persona": "p", "mood": True, "seed": 3, "temperature": 0.5, "top_p": 0.5,
             "top_k": 5, "response_format": "wav"}
    hear = {"audio": base64.b64encode(wav_clip(0.3)).decode(), "stream": True, "language": "en", "context": "c",
            "prefix": "x", "strict": True, "max_tokens": 9, "response_format": "text"}
    for name, path, body in (("speech", "/v1/audio/speech", speak), ("transcriptions", "/v1/audio/transcriptions", hear)):
        assert set(body) == fields(contract.service(name)["ask"]), (name, sorted(set(body) ^ fields(contract.service(name)["ask"])))
        kept = speech.parse_request(path, json.dumps(body).encode(), "application/json")
        kept = {**{k: v for k, v in kept.items() if k != "sampling"}, **kept.get("sampling", {})}
        if "file" in kept:
            kept["audio"] = kept.pop("file")  # the sound, decoded
        assert set(kept) == set(body), (name, sorted(set(kept) ^ set(body)))  # each listed field read, nothing more


def the_llm_paths_and_the_sound_are_the_contracts():
    assert set(front.LLM_PATHS) == set(C["llm"]["passed"]), sorted(set(front.LLM_PATHS) ^ set(C["llm"]["passed"]))
    assert set(front.QUICK) == set(C["llm"]["quick"]), sorted(set(front.QUICK) ^ set(C["llm"]["quick"]))
    listed = {(s["method"], p) for s in LIVE for p in paths_of(s)}
    assert {("GET", p) for p in front.MODELS} <= listed, front.MODELS
    assert {p for _, p in listed} >= set(front.SPEECH) | {front.OCR_PATH}, front.SPEECH
    llama = set(paths_of(contract.service("llama-server")))
    assert {p for p in front.LLM_PATHS if p not in ("/v1", "/models", "/props")} <= llama | {"/v1/health"}, \
        sorted(set(front.LLM_PATHS) - llama)
    sound = C["sound"]
    assert speech.SAMPLE_RATE == sound["rate"], speech.SAMPLE_RATE
    head = speech.wav_stream_header()
    assert len(head) == 44 and head[:4] == b"RIFF" and head[8:12] == b"WAVE", head
    assert struct.unpack("<I", head[4:8])[0] == struct.unpack("<I", head[40:44])[0] == 0xFFFFFFFF, head
    assert struct.unpack("<H", head[22:24])[0] == sound["channels"] and struct.unpack("<I", head[24:28])[0] == sound["rate"]


def the_written_contract_says_what_its_data_says():
    text = (ROOT / "packaging" / "linux" / "CONTRACT.md").read_text()
    assert f"(version {C['contract']})" in text
    assert C["headers"] and C["services"] and C["states"] and C["priorities"], C  # every loop below has rows
    for h in C["headers"].values():
        assert f"`{h['name']}`" in text, h["name"]
    for s in C["services"]:
        assert paths_of(s), s
        for path in paths_of(s):
            if path == "*":
                continue
            # in code after its method (`POST /gpu`), or alone for a path any method may use (`/slots`)
            said = f"`{path}`" if s["method"] == "ANY" else f"`{s['method']} {path}`"
            assert said in text, (s["name"], said)
    named = [(s, name) for s in C["services"] for words in (s.get("ask", ""), s.get("answer", ""))
             if "{" in words for name in fields(words)]  # each field a service asks for or answers with
    assert len(named) >= 30, named
    pairs = [(s, words[i:]) for s in C["services"] for words in (s.get("ask", ""), s.get("answer", ""))
             for i, ch in enumerate(words) if ch == "{" and words[:i].count("{") == words[:i].count("}")]  # every outer {…}
    assert len(pairs) >= 15, len(pairs)
    for s, words in pairs:  # each {…} a service lists is one of its own row's {…} in code, with the same fields
        said = f"`{s['method']} {paths_of(s)[0]}`"
        row = next((l for l in text.splitlines() if l.startswith("|") and said in l), None)
        assert row, (s["name"], said)
        written = [fields(code) for code in re.findall(r"`([^`]*\{[^`]*)`", row)]
        assert fields(words) in written, (s["name"], sorted(fields(words)), written)
    assert C["llm"]["passed"] and C["llm"]["quick"], C["llm"]
    for label, key in (("What is passed", "passed"), ("Quick paths", "quick")):  # each list in its own line, exactly
        line = next((l for l in text.splitlines() if l.startswith(f"- **{label}:**")), None)
        assert line, label
        rest = text.split(line, 1)[1].split("\n- ", 1)[0]  # the item runs on over its wrapped lines
        said = set(re.findall(r"`(/[A-Za-z0-9/_-]*)`", line + rest))  # (not "/v1/…", a pattern)
        assert said == set(C["llm"][key]), (label, sorted(said ^ set(C["llm"][key])))
    assert f"{C['sound']['rate']:,} samples a second" in text and f"`{C['sound']['format']}`" in text
    for state in C["states"]:
        assert f"`{state}`" in text, state
    for word in C["priorities"]:
        assert f"`{word}`" in text, word


# A hub started and called in a Python where the model server's code can't be imported at all.
WITHOUT_SERVER = r'''
import importlib.abc, json, sys, http.client, tempfile
from pathlib import Path


class NoServer(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "waudio.modelserver" or name.startswith("waudio.modelserver."):
            raise ImportError("the model server's code isn't here: " + name)


sys.meta_path.insert(0, NoServer())
sys.path.insert(0, sys.argv[1])
from waudio.hub.server import Hub
port = int(sys.argv[2])
h = Hub({"port": port, "tokens": "required", "asr": ["mac"], "tts": ["mac"]}, Path(tempfile.mkdtemp()))
h.start()
token = h.callers.add("guard")
out = {}
for path, body in (("/v1/audio/transcriptions", {"language": "en"}), ("/v1/audio/speech", {"voice": "rose"})):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", path, json.dumps(body), {"Content-Type": "application/json", "Authorization": "Bearer " + token})
    r = c.getresponse()
    out[path] = (r.status, r.read().decode())
    c.close()
h.close()
out["server code loaded"] = sorted(m for m in sys.modules if m.startswith("waudio.modelserver"))
print(json.dumps(out))
'''


def the_hub_starts_and_serves_without_the_servers_code():
    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / "without_server.py"
        script.write_text(WITHOUT_SERVER)
        run = subprocess.run([sys.executable, str(script), str(BACKEND), str(free_port())], capture_output=True,
                             text=True, timeout=60, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["server code loaded"] == [], out
    status, body = out["/v1/audio/transcriptions"]  # the request read by the hub's own reader: no audio, said so
    assert status == 400 and "no audio" in body, out
    status, body = out["/v1/audio/speech"]
    assert status == 400 and "no text to read" in body, out


def no_hub_module_imports_the_servers_code():
    hub = BACKEND / "waudio" / "hub"
    files = sorted(hub.glob("*.py"))
    assert len(files) >= 10, files
    found = []
    for f in files:
        for n in ast.walk(ast.parse(f.read_text())):
            names = []
            if isinstance(n, ast.ImportFrom):
                names = [("." * n.level) + (n.module or "")] + [f"{'.' * n.level}{n.module or ''}.{a.name}" for a in n.names]
            elif isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            found += [f"{f.name}:{n.lineno}: {name}" for name in names if "modelserver" in name.split(".")]
    assert not found, found


def the_hubs_contract_is_the_servers():
    server = BACKEND / "waudio" / "modelserver" / "contract.json"
    assert server_contract.FILE.read_bytes() == server.read_bytes(), "hub/server_contract.json differs from the server's"
    assert server_contract.PRIORITIES == ("live", "normal", "background"), server_contract.PRIORITIES
    assert server_contract.OCR_PATH.startswith("/v1/") and server_contract.OCR_PATH.endswith("/ocr"), server_contract.OCR_PATH


def wav(seconds, rate=16000, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\0" * width * channels * int(seconds * rate))
    return out.getvalue()


def answer(read, *args):
    """What a reader makes of a request: its result, or its refusal's words."""
    try:
        return ("ok", read(*args))
    except ValueError as e:
        return ("refused", str(e))


def the_hubs_speech_reader_answers_as_the_servers():
    audio = base64.b64encode(wav(0.5)).decode()
    hear, say = "/v1/audio/transcriptions", "/v1/audio/speech"
    asks = [
        (hear, {"audio": audio}), (hear, {"audio": audio, "language": "en", "stream": "true", "max_tokens": "40",
                                          "prompt": "a note", "prefix": "Hi", "strict": 1, "response_format": "text"}),
        (hear, {}), (hear, {"audio": "not base64!"}), (hear, {"audio": audio, "language": "klingon"}),
        (hear, {"audio": audio, "response_format": "srt"}), (hear, {"audio": audio, "max_tokens": 99999}),
        (hear, {"audio": audio, "context": speech.MEDIA}), (hear, {"audio": audio, "strict": "maybe"}),
        (say, {"input": "Hello there.", "voice": "rose"}),
        (say, {"input": "Hi.", "voice": "rose", "persona": "  a   calm  voice ", "mood": True, "seed": 7,
               "temperature": 0.5, "top_p": 0.9, "top_k": 40, "response_format": "wav"}),
        (say, {"voice": "rose"}), (say, {"input": "Hi."}), (say, {"input": "x " * 400, "voice": "rose"}),
        (say, {"input": "你好" * 100, "voice": "rose"}), (say, {"input": "Hi.", "voice": "rose", "persona": "p" * 1001}),
        (say, {"input": "Hi.", "voice": "rose", "top_k": 1.5}), (say, {"input": "Hi.", "voice": "rose", "seed": None}),
        (say, {"input": "Hi.", "voice": "rose", "response_format": "mp3"}),
        # each limit on both sides of its edge, and the odd values each field can get
        (hear, {"audio": audio, "max_tokens": 4096}), (hear, {"audio": audio, "max_tokens": 4097}),
        (hear, {"audio": audio, "max_tokens": 0}), (hear, {"audio": audio, "max_tokens": "12"}),
        (hear, {"audio": audio, "language": "auto"}), (hear, {"audio": audio, "language": "English"}),
        (hear, {"audio": audio, "stream": "maybe"}), (hear, {"audio": audio, "language": 5}),
        (hear, {"audio": audio, "prefix": speech.MEDIA}), (hear, {"audio": audio, "prompt": speech.MEDIA}),
        (say, {"input": "Hi.", "voice": "rose", "persona": "p" * 1000}),
        (say, {"input": "Hi.", "voice": "rose", "persona": " ".join(["p"] * 501)}),
        (say, {"input": "a" * 600, "voice": "rose"}), (say, {"input": "a" * 601, "voice": "rose"}),
        (say, {"input": "你" * 180, "voice": "rose"}), (say, {"input": "你" * 181, "voice": "rose"}),
        (say, {"input": "你" * 51 + "a" * 50, "voice": "rose"}), (say, {"input": "你" * 50 + "a" * 51, "voice": "rose"}),
        (say, {"input": "你" * 151 + "a" * 150, "voice": "rose"}),
        (say, {"input": "你" * 120 + "a" * 120, "voice": "rose"}),  # half: not mostly CJK, so 44 s is over its 42 s
        (say, {"input": "Hi.", "voice": "rose", "seed": -1}), (say, {"input": "Hi.", "voice": "rose", "seed": 2 ** 31 - 1}),
        (say, {"input": "Hi.", "voice": "rose", "seed": 2 ** 31}), (say, {"input": "Hi.", "voice": "rose", "seed": "7"}),
        (say, {"input": "Hi.", "voice": "rose", "temperature": 2.0}), (say, {"input": "Hi.", "voice": "rose", "temperature": 2.01}),
        (say, {"input": "Hi.", "voice": "rose", "temperature": -0.01}), (say, {"input": "Hi.", "voice": "rose", "top_p": 1.01}),
        (say, {"input": "Hi.", "voice": "rose", "top_p": 0.0}), (say, {"input": "Hi.", "voice": "rose", "top_k": 1000}),
        (say, {"input": "Hi.", "voice": "rose", "top_k": 1001}), (say, {"input": "Hi.", "voice": "rose", "top_k": True}),
        (say, {"input": "Hi.", "voice": "rose", "temperature": "0.5"}), (say, {"input": "Hi.", "voice": "rose", "mood": "maybe"}),
        (say, {"input": 5, "voice": "rose"}), (say, {"input": "Hi.", "voice": 5}), (say, {"input": "   ", "voice": "rose"}),
        (hear, {"audio": audio, "response_format": ""}), (hear, {"audio": audio, "response_format": None}),
        (say, {"input": "Hi.", "voice": "rose", "response_format": ""}), (say, {"input": "Hi.", "voice": "rose", "response_format": None}),
        (hear, {"audio": audio, "stream": "on"}), (hear, {"audio": audio, "stream": "no"}), (hear, {"audio": audio, "stream": "0"}),
        (hear, {"audio": audio, "strict": "false"}), (hear, {"audio": audio, "strict": ""}), (hear, {"audio": audio, "strict": "yes"}),
        (say, {"input": "Hi.", "voice": "rose", "mood": 0}), (say, {"input": "Hi.", "voice": "rose", "mood": "FALSE"}),
        # mostly CJK only once the spaces around it are left out: 44 s, inside the CJK 54 s
        (say, {"input": " " * 10 + "你" * 120 + "a" * 119 + " " * 10, "voice": "rose"}),
        (hear, {"audio": audio, "context": "hotwords"}), (hear, {"audio": audio, "context": "a", "prompt": "b"}),
        (hear, {"audio": audio, "prompt": "b"}), (hear, {"audio": audio, "language": "Auto"}),
        (hear, {"audio": audio, "max_tokens": " 7 "}), (hear, {"audio": audio, "max_tokens": "٧"}),
        (hear, {"audio": 5}), (hear, {"audio": "QUJD=="}), (hear, {"audio": audio, "max_tokens": ""}),
        (say, {"input": "Hi.", "voice": "rose", "seed": True}), (say, {"input": "Hi.", "voice": "rose", "seed": ""}),
        (say, {"input": "Hi.", "voice": "rose", "temperature": ""}),
        (say, {"voice": "", "persona": "p" * 1001}), (say, {"input": "Hi.", "persona": "p" * 1001, "response_format": "x"}),
    ]
    assert len(asks) >= 65, len(asks)
    for path, body in asks:
        data = json.dumps(body).encode()
        hub, server = answer(speechcall.parse_request, path, data, "application/json"), \
            answer(speech.parse_request, path, data, "application/json")
        assert hub == server, (path, body, hub, server)
    forms = [speech.multipart({"language": "en"}, [("file", "a.wav", wav(0.3), "audio/wav")]),
             speech.multipart({"language": "en"}),  # no sound
             speech.multipart({"input": "Hi.", "voice": "rose", "seed": "9"})]
    odd = speech.multipart({"x": "y"})
    forms.append((odd[0].replace(b'name="x"\r\n', b'name="x"\r\nContent-Type: text/plain; charset=nonesuch\r\n'), odd[1]))
    assert len(forms) == 4
    for (data, ctype), path in zip(forms, (hear, hear, say, hear)):
        assert answer(speechcall.parse_request, path, data, ctype) == answer(speech.parse_request, path, data, ctype), data[:80]
    form_bad = speech.multipart({"language": "x"}, [("file", "a.wav", wav(0.3), "audio/wav")])
    form_bad = (form_bad[0].replace(b'name="language"\r\n\r\nx', b'name="language"\r\n\r\n\xff\xfe'), form_bad[1])
    for (data, ctype), path in ((form_bad, hear), ((b"not a form at all", "multipart/form-data; boundary=zz"), hear),
                                ((b"", "multipart/form-data; boundary=zz"), say)):  # a field that isn't UTF-8, no form
        assert answer(speechcall.parse_request, path, data, ctype) == answer(speech.parse_request, path, data, ctype), data[:60]
    cased = speech.multipart({"language": "  en  "}, [("file", "a.wav", wav(0.3), "audio/wav")])
    nameless = (cased[0].replace(b'name="language"', b'x="language"'), cased[1])
    for (data, ctype) in ((cased[0], cased[1].replace("multipart/form-data", "Multipart/Form-Data")), nameless):
        assert answer(speechcall.parse_request, hear, data, ctype) == answer(speech.parse_request, hear, data, ctype), ctype
    for data in (b"[1]", b"not json", b"", None):  # (no body at all: {})
        assert answer(speechcall.parse_request, say, data, "application/json") == \
            answer(speech.parse_request, say, data, "application/json"), data


def code_of(thing):
    """A function's or class's code as a syntax tree, its docstrings left out (a copy may say where it came from)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(thing)))
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr) \
                and isinstance(n.body[0].value, ast.Constant) and isinstance(n.body[0].value.value, str):
            n.body = n.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def same_code(hub, server, renamed=()):
    """Two functions or classes written the same way, but for the names given (old, new)."""
    want = code_of(server)
    assert all(old in want for old, _ in renamed), renamed  # each rename names something really there
    return code_of(hub) == functools.reduce(lambda code, pair: code.replace(*pair), renamed, want)


def the_hubs_copies_are_the_servers_code():
    """Until the server moves, each copy is the server's own code, word for word but for the names it had to change: a
    drift no request above happens to try is caught here."""
    from waudio.hub import callwatch
    pairs = [(speechcall.parse_request, speech.parse_request, (("Attribute(value=Name(id='ReadAloud', ctx=Load()), "
                                                                  "attr='persona_text', ctx=Load())",
                                                                  "Name(id='persona_text', ctx=Load())"),)),
             (speechcall.wav_seconds, speech.wav_seconds, ()), (speechcall.wav_bytes, speech.wav_bytes, ()),
             (speechcall.wav_stream_header, speech.wav_stream_header, ()),
             (speechcall.spoken_seconds, speech.spoken_seconds, ()),
             (callwatch.Watch, front._Caller, (("name='_Caller'", "name='Watch'"),))]
    for hub_code, server_code, renamed in pairs:
        assert same_code(hub_code, server_code, renamed), f"{hub_code.__qualname__} isn't the server's {server_code.__qualname__}"
    assert inspect.getsource(speechcall.persona_text).replace("def persona_text(persona):", "") == \
        textwrap.dedent(inspect.getsource(speech.ReadAloud.persona_text)).replace("@staticmethod\ndef persona_text(persona):", "")
    for name in ("MEDIA", "SAMPLING_RANGE", "READ_SEED", "MAX_TOKENS", "MAX_PIECE_S", "MAX_PERSONA", "SAMPLE_RATE"):
        assert getattr(speechcall, name) == getattr(speech, name), name
    assert [(p.pattern, p.flags, w) for p, w in speechcall.SECONDS] == [(p.pattern, p.flags, w) for p, w in speech.SECONDS]


# A model server started from its own folder alone (argv: that tree's backend folder, the front door's port, the
# stand-in LLM's port, the stand-in engine script): the app's code isn't there at all.
SERVER_ALONE = r'''
import base64, http.client, json, sys, tempfile, threading, time
from pathlib import Path
backend, port, llm_port, standin = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
sys.path.insert(0, backend)
from waudio.modelserver import config, contract, identity
from waudio.modelserver.ledger import Ledger
from waudio.modelserver.supervisor import Supervisor
worker = Path(backend).parent / "worker.py"
status = Path(tempfile.mkdtemp()) / "status.json"
calls = status.with_name("calls.jsonl")
cfg = config.parse({"server": {"status_file": str(status), "check_every_s": 0.2, "listen": f"127.0.0.1:{port}",
                               "call_log": str(calls)},
                    "engines": {"llm": {"kind": "http", "cmd": [sys.executable, standin, "--host", "127.0.0.1", "--port",
                                                                  str(llm_port)], "port": llm_port, "device": "cpu",
                                        "ram_mib": 10, "start_timeout_s": 10, "health_timeout_s": 0.5, "stop_grace_s": 2,
                                        "role": "llm", "autostart": True},
                                "ocr": {"kind": "worker", "worker": {"kind": "ocr"}, "device": "cpu", "ram_mib": 10,
                                        "start_timeout_s": 20, "cmd": [sys.executable, str(worker)], "role": "ocr",
                                        "autostart": True},
                                # the server's real model worker, started as its settings start it (-m, in the folder
                                # its client picks): no models here, so it must fail on that, not on its own code
                                "page": {"kind": "worker", "worker": {"kind": "ocr", "setup": "ppocr",
                                                                      "models_dir": tempfile.mkdtemp()},
                                         "device": "cpu", "ram_mib": 10, "start_timeout_s": 30, "autostart": True,
                                         "cmd": [sys.executable, "-m", "waudio.modelserver.worker"]}}})
sup = Supervisor(cfg, ledger=Ledger(cfg, gpu_free=lambda card=0: 8000, ram_free=lambda: 30000))
stop = threading.Event()
t = threading.Thread(target=sup.run, args=(stop,), daemon=True)
t.start()
end = time.monotonic() + 30
while time.monotonic() < end and not (sup.front is not None and sup.engines["page"].state == "failed"
                                      and all(sup.engines[n].state == "ready" for n in ("llm", "ocr"))):
    time.sleep(0.1)
out = {"states": {n: e.state for n, e in sup.engines.items()}, "page": sup.engines["page"].reason}


def call(method, path, body=None, headers=()):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **dict(headers)})
    r = c.getresponse()
    got = (r.status, r.read().decode("utf-8", "replace"), dict(r.getheaders()))
    c.close()
    return got


png = base64.b64decode(sys.stdin.read())
out["contract"] = call("GET", contract.PATH)
# with the contract's wait header (the server's own: read here, never passed on to the LLM) and priority header (from
# this Mac, an owner's control address: taken)
out["chat"] = call("POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]},
                   {contract.header("wait"): "20", contract.header("priority"): "background"})
out["ocr"] = call("POST", contract.service("ocr")["path"], {"image": base64.b64encode(png).decode()})
out["models"] = call("GET", "/v1/models")
# the LLM stopped, and a caller that won't wait (the contract's wait header at 0): answered at once, not started and
# waited for as the server's own wait_s (30 s) would
sup.stop("llm")
t0 = time.monotonic()
out["no wait"] = call("POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]},
                      {contract.header("wait"): "0"}) + (time.monotonic() - t0,)
stop.set()
t.join(20)
out["priorities"] = [json.loads(l).get("priority") for l in calls.read_text().splitlines()
                     if json.loads(l).get("path") == "/v1/chat/completions"]
out["identity"] = [identity.NAME, identity.VERSION]
out["app code loaded"] = sorted(m for m in sys.modules if m.startswith("waudio") and m != "waudio"
                                and not m.startswith("waudio.modelserver"))
print(json.dumps(out))
'''
# the model worker it starts: the server's own worker code, with a stand-in page reader
ALONE_WORKER = r'''
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))
from waudio.modelserver.worker.__main__ import main


class Ocr:
    methods = ("read",)

    def __init__(self, start):
        self.info = {}

    def read(self, args, arrays, call):
        h, w = arrays[0].shape[:2]
        return {"blocks": [{"label": "text", "kind": "text", "text": f"a page {w} x {h}"}]}, []


main({"ocr": Ocr})
'''


def alone_tree():
    """The server's folder copied into a tree with nothing else of the app (an empty package above it, a VERSION of
    its own)."""
    tree = Path(tempfile.mkdtemp())
    shutil.copytree(BACKEND / "waudio" / "modelserver", tree / "backend" / "waudio" / "modelserver",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (tree / "backend" / "waudio" / "__init__.py").write_text("")  # the package above: nothing of the app in it
    return tree


def run_alone(tree):
    """The server in that tree, started as SERVER_ALONE starts it: what it answered."""
    (tree / "VERSION").write_text("9.9.9\n# the server's own\n")
    (tree / "worker.py").write_text(ALONE_WORKER)
    (tree / "alone.py").write_text(SERVER_ALONE)
    run = subprocess.run([sys.executable, "-I", str(tree / "alone.py"), str(tree / "backend"), str(free_port()),
                          str(free_port()), str(HERE / "standin_engine.py")], input=base64.b64encode(png(6, 3)).decode(),
                         capture_output=True, text=True, timeout=120, cwd=tree,
                         env={**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, "PYTHONDONTWRITEBYTECODE": "1"})
    assert run.returncode == 0, run.stderr[-3000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def the_server_runs_from_its_own_folder_alone():
    """Its folder alone: it serves its contract, an LLM call and a page read through its own model worker, and loads no
    app module."""
    out = run_alone(alone_tree())
    assert out["states"] == {"llm": "ready", "ocr": "ready", "page": "failed"}, out
    # the server's own worker started from the copied folder and got as far as its models (none here)
    assert "No module named" not in out["page"] and "onnx/layout-PP-DocLayoutV3" in out["page"], out["page"]
    assert out["app code loaded"] == [], out
    status, body, _ = out["contract"]
    assert status == 200 and json.loads(body)["server_version"] == "9.9.9", out["contract"]  # its own VERSION
    assert out["identity"] == [C["headers"]["wait"]["name"].split("-")[1], "9.9.9"], out["identity"]
    assert out["chat"][0] == 200, out["chat"]
    status, body, _ = out["ocr"]
    assert status == 200 and "a page 6 x 3" in body, out["ocr"]  # read by the server's own worker code


def renaming_the_server_changes_no_name_its_callers_use():
    """The same folder alone, its name changed (identity.NAME, what a rename of the app or the server changes): it
    says the new name, and still serves the contract's paths and says the contract's headers, none with the new name."""
    tree = alone_tree()
    ident = tree / "backend" / "waudio" / "modelserver" / "identity.py"
    line = 'NAME = contract.header("wait").split("-")[1]  # X-<name>-Wait\n'
    assert ident.read_text().count(line) == 1, "identity.py's name line moved: rename it here the new way"
    ident.write_text(ident.read_text().replace(line, 'NAME = "Renamed"\n'))
    out = run_alone(tree)
    assert out["identity"] == ["Renamed", "9.9.9"], out["identity"]
    status, body, _ = out["contract"]
    assert status == 200 and json.loads(body)["server"] == "Renamed model server", out["contract"]  # the rename took
    status, body, _ = out["ocr"]
    assert status == 200 and "a page 6 x 3" in body, out["ocr"]  # the contract's page path, not one with the new name
    status, _, headers = out["models"]
    assert status == 200 and headers.get(contract.header("state")) == "ready", out["models"]  # the contract's header
    status, body, _ = out["chat"]  # the contract's wait header was read here, not passed on to the LLM
    passed = json.loads(body)["echo"]["headers"]
    assert status == 200 and contract.header("wait").lower() not in passed, out["chat"]
    assert out["priorities"][:1] == ["background"], out["priorities"]  # the contract's priority header was read
    status, _, headers, took = out["no wait"]  # and its wait header: 0 is an answer at once, not the server's 30 s
    assert status == 503 and took < 10 and headers.get(contract.header("state")) != "ready", out["no wait"]
    said = [name for answer in ("contract", "chat", "ocr", "models", "no wait") for name in out[answer][2]]
    assert said and not [name for name in said if "renamed" in name.lower()], said


def no_server_module_imports_the_apps_code():
    server = BACKEND / "waudio" / "modelserver"
    files = sorted(server.rglob("*.py"))
    assert len(files) >= 25, files
    found = []
    for f in files:
        depth = len(f.relative_to(server).parts) - 1  # how far below the server's own folder this file sits
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.ImportFrom) and n.level > depth + 1:
                found.append(f"{f.relative_to(server)}:{n.lineno}: {'.' * n.level}{n.module or ''}")
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                [n.module or ""] if isinstance(n, ast.ImportFrom) and n.level == 0 else []
            found += [f"{f.relative_to(server)}:{n.lineno}: {m}" for m in names
                      if m.split(".")[0] == "waudio" and not m.startswith("waudio.modelserver")]
    assert not found, found


# Each copy of the app's code in the server: (copy, original, what the server changed on purpose as exact edits of the
# original's text (old, new), top-level names it left out). With those edits made, the copy must be the original, word
# for word but for docstrings; its imports must bring in the same names (from the same module when it is a package
# outside the app; the app's own modules are now the server's copies).
COPIES = [
    ("procname.py", "procname.py", (), ()), ("priority.py", "priority.py", (), ()),
    ("asr_text.py", "engine/asr_text.py", (), ()), ("safeguards.py", "engine/safeguards.py", (), ()),
    ("spoken.py", "engine/spoken.py", (), ()), ("images.py", "engine/images.py", (), ()),
    ("breeze.py", "engine/breeze.py", (), ()),
    ("worker/protocol.py", "worker/protocol.py", (), ()),
    ("worker/client.py", "worker/client.py", (  # it starts the server's own worker, from the folder above its package
        ('BACKEND = Path(__file__).resolve().parents[2]', 'BACKEND = Path(__file__).resolve().parents[__package__.count(".") + 1]'),
        ('return [str(exe), "-m", "waudio.worker"], {"__PYVENV_LAUNCHER__": sys.executable}',
         'return [str(exe), "-m", __package__], {"__PYVENV_LAUNCHER__": sys.executable}'),
        ('return [sys.executable, "-m", "waudio.worker"], {}', 'return [sys.executable, "-m", __package__], {}')), ()),
    ("worker/__main__.py", "worker/__main__.py", (  # the OCR handler only, its own log name
        ('HANDLERS = {"asr": Asr, "tts": Tts, "ocr": Ocr}', 'HANDLERS = {"ocr": Ocr}'),
        ("from .. import NAME, VERSION, priority", "from .. import priority\nfrom ..identity import NAME, VERSION"),
        ('log = logging.getLogger("waudio.worker")', 'log = logging.getLogger(__package__)')), ("Asr", "Tts")),
    ("ocr/__init__.py", "engine/ocr/__init__.py", (  # no page reader on the server, and not the Mac's model scanner
        ('''    if PLATFORM not in READER_RUNNER["platforms"]:
        return "Page readers run only on Apple Silicon Macs for now (MLX); Low reads with PP-OCR alone."
    if fmt not in READER_RUNNER["formats"]:
        return "Not an MLX build (original weights) — the MLX builds beside it are the ones for this Mac."
    return ""''', '''    return "The model server reads pages with PP-OCR alone; page readers (MLX) run in the Mac app."'''),
        ("\nfrom .. import models\n", "\n")),  # (the model scanner's own import)
     ("describe", "scan", "_size_mb")),
    ("ocr/page.py", "engine/ocr/page.py", (), ()), ("ocr/blocks.py", "engine/ocr/blocks.py", (), ()),
    ("ocr/levers.py", "engine/ocr/levers.py", (), ()), ("ocr/layout.py", "engine/ocr/layout.py", (), ()),
    ("ocr/ppocr.py", "engine/ocr/ppocr.py", (), ()),
]


def without_docstrings(tree):
    for d in ast.walk(tree):
        if isinstance(d, (ast.Module, ast.FunctionDef, ast.ClassDef)) and d.body and isinstance(d.body[0], ast.Expr) \
                and isinstance(d.body[0].value, ast.Constant) and isinstance(d.body[0].value.value, str):
            d.body = d.body[1:] or [ast.Pass()]
    return tree


def reached(n, package, app):
    """What an import statement brings in, resolved: [(the module, the name, its alias)]. app: an app file, whose own
    modules are named as the server's copies of them (waudio.engine.ocr.page -> ocr.page, waudio.worker.client ->
    worker.client, the app's NAME and VERSION -> identity); a server file's are named inside the server."""
    if isinstance(n, ast.Import):
        return [(a.name, a.name, a.asname) for a in n.names]
    base = n.module or ""
    if n.level:
        parts = package.split(".")
        base = ".".join(parts[:len(parts) - (n.level - 1)] + ([n.module] if n.module else []))
    out = []
    for a in n.names:
        target = base
        if app and base == "waudio":
            target = "identity" if a.name in ("NAME", "VERSION") else ""
        elif app and base == "waudio.engine":  # the engine package's own modules: the server's top level
            target = ""
        elif app and base.startswith("waudio."):
            target = re.sub(r"^waudio\.(engine\.)?", "", base)
        elif not app and (base == "waudio.modelserver" or base.startswith("waudio.modelserver.")):
            target = base[len("waudio.modelserver."):] if base != "waudio.modelserver" else ""
        out.append((target, a.name, a.asname))
    return out


def imported(tree, module, app):
    """Every import in the module, resolved (reached()), with the function or class it sits in, counted: for a plain
    message when two copies differ."""
    package = module.rsplit(".", 1)[0]
    within = {}  # each import -> the function or class it sits in, by its qualified name ("top" at the module's level)

    def visit(node, where):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                within[id(child)] = where
            named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            visit(child, (child.name if where == "top" else f"{where}.{child.name}") if named else where)
    visit(tree, "top")
    return collections.Counter((within[id(n)], *r) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                               for r in reached(n, package, app))


def code(tree, module, app):
    """The module as one text, each import kept where it stands but written as what it reaches (reached()): so an
    import pointed inside the server reads as the app's did, and one moved, even within its block, reads differently."""
    package = module.rsplit(".", 1)[0]

    class Resolve(ast.NodeTransformer):
        def visit_Import(self, n):
            return ast.Expr(ast.Constant(f"import {reached(n, package, app)}"))
        visit_ImportFrom = visit_Import
    return ast.dump(Resolve().visit(tree))


def the_servers_copies_are_the_apps_code():
    server, app = BACKEND / "waudio" / "modelserver", BACKEND / "waudio"
    assert len(COPIES) == 16
    for copy, original, edits, left_out in COPIES:
        theirs = (app / original).read_text()
        assert all(theirs.count(old) == 1 for old, _ in edits), (copy, edits)  # each edit names one real place
        theirs = functools.reduce(lambda text, edit: text.replace(*edit), edits, theirs)
        mine_tree, theirs_tree = without_docstrings(ast.parse((server / copy).read_text())), without_docstrings(ast.parse(theirs))
        theirs_tree.body = [n for n in theirs_tree.body if getattr(n, "name", None) not in left_out]
        assert {n.name for n in ast.parse((app / original).read_text()).body if hasattr(n, "name")} >= set(left_out), copy
        mod = lambda root, rel: root + "." + rel[:-3].replace("/", ".")  # (worker/client.py -> <root>.worker.client)
        imports_mine = imported(mine_tree, mod("waudio.modelserver", copy), app=False)
        imports_theirs = imported(theirs_tree, mod("waudio", original), app=True)
        assert imports_mine == imports_theirs, (copy, sorted((imports_mine - imports_theirs) + (imports_theirs - imports_mine)))
        assert code(mine_tree, mod("waudio.modelserver", copy), app=False) == code(theirs_tree, mod("waudio", original), app=True), \
            f"{copy} isn't the app's {original} with the server's edits"
    copied = {c for c, *_ in COPIES} | {"identity.py", "worker/__init__.py"}
    own = {f.relative_to(server).as_posix() for f in server.rglob("*.py")}
    assert {f for f in own if f.startswith(("worker/", "ocr/"))} <= copied, sorted(own - copied)


def the_server_reads_its_version_and_never_a_page_reader():
    """Its version: the nearest VERSION file above it that is a version; and no page reader on the server (vlm.py
    isn't there), said plainly wherever it runs."""
    from waudio.modelserver import identity
    from waudio.modelserver.ocr import reader_cant_run
    tree = Path(tempfile.mkdtemp())
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "VERSION").write_text("1.2.3\n# a changelog line\n")
    (tree / "a" / "VERSION").write_text("something else\n")  # nearer, but not a version: passed by
    assert identity._version(tree / "a" / "b") == "1.2.3"
    (tree / "VERSION").write_text("not one either\n")
    assert identity._version(tree / "a" / "b") == "unknown"
    assert reader_cant_run() and reader_cant_run("mlx"), reader_cant_run()


def the_servers_name_and_version_are_the_apps():
    import waudio
    from waudio.modelserver import identity
    assert (identity.NAME, identity.VERSION) == (waudio.NAME, waudio.VERSION), (identity.NAME, identity.VERSION)



def the_hubs_wav_helpers_answer_as_the_servers():
    for audio in (wav(1.0), wav(0.25, 24000), wav(0.5)[:500], wav(0.5, channels=2), wav(0.5, width=1),
                  wav(0.5, 8000, 2, 1)[:3000], b"not a wav", b""):
        assert speechcall.wav_seconds(audio) == speech.wav_seconds(audio), audio[:20]
    assert speechcall.wav_stream_header() == speech.wav_stream_header()
    for pcm, rate in ((b"", 24000), (b"\x01\x02" * 100, 24000), (b"\x00\x00" * 8, 16000)):
        assert speechcall.wav_bytes(pcm, rate) == speech.wav_bytes(pcm, rate), (len(pcm), rate)
    assert speechcall.SAMPLE_RATE == speech.SAMPLE_RATE
    for text in ("Hello there.", "你好世界", "안녕하세요", "Привет", "12 34", ""):
        assert speechcall.spoken_seconds(text) == speech.spoken_seconds(text), text


try:
    no_server_module_imports_the_apps_code()
    the_servers_copies_are_the_apps_code()
    the_servers_name_and_version_are_the_apps()
    the_server_reads_its_version_and_never_a_page_reader()
    the_server_runs_from_its_own_folder_alone()
    renaming_the_server_changes_no_name_its_callers_use()
    no_hub_module_imports_the_servers_code()
    the_hubs_contract_is_the_servers()
    the_hubs_speech_reader_answers_as_the_servers()
    the_hubs_wav_helpers_answer_as_the_servers()
    the_hubs_copies_are_the_servers_code()
    the_hub_starts_and_serves_without_the_servers_code()
    the_names_the_server_and_hub_use_are_the_contracts()
    the_written_contract_says_what_its_data_says()
    the_llm_paths_and_the_sound_are_the_contracts()
    the_request_fields_are_the_ones_the_server_reads()
    the_server_says_what_it_offers_without_starting_the_llm()
    the_servers_own_errors_take_the_contracts_shape()
    p = server()
    every_live_service_in_the_contract_is_served(p)
    an_engine_that_fails_a_call_says_its_state(p)
    every_gpu_control_answers_as_the_contract_says()
    the_hub_sends_and_reads_only_what_the_contract_lists(p)
finally:
    close_doors()
    stop_all()
print("model server contract checks: ok")
