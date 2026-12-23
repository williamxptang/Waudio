#!/usr/bin/env python3
"""The model server's settings and memory ledger (backend/waudio/modelserver/config.py, ledger.py): the model server example
settings read; a mistake in the settings is refused with a plain reason that names it (an unknown key, a missing one,
a wrong kind of value, two engines on one port, a card that doesn't exist, a mode it doesn't have, a mode's cmd
listening beyond this machine) and nothing starts; an engine is admitted
only if the GPU or RAM it needs is free with the margin kept, counting what engines still starting will take; a GPU
whose memory can't be read admits nothing, and a stuck reading (nvidia-smi that never lets go) counts as unreadable
within its limit; a refusal names who holds the memory.

  python3 backend/tests/test_modelserver_config.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from waudio.modelserver import config
from waudio.modelserver.config import ConfigError
from waudio.modelserver import ledger as ledger_module
from waudio.modelserver.ledger import Ledger

EXAMPLE = ROOT / "packaging" / "linux" / "modelserver.example.toml"


def base():
    return {"server": {"status_file": "status.json"},
            "engines": {"tts": {"kind": "http", "cmd": ["breeze-server", "--host", "127.0.0.1"], "port": 8137, "device": "gpu",
                                "gpu_mib": 4300, "ram_mib": 900, "start_timeout_s": 30}}}


def refused(data, *words):
    try:
        config.parse(data)
    except ConfigError as e:
        msg = str(e)
        assert words, msg  # a refusal is checked by the words its reason holds
        for w in words:
            assert w in msg, (w, msg)
        return msg
    raise AssertionError(f"accepted: {data}")


def the_server_example_reads_with_its_four_engines():
    cfg = config.load(EXAMPLE)
    assert set(cfg.engines) == {"llm", "dictation", "read-aloud", "ocr"}, cfg.engines
    assert cfg.gpus == "single"
    llm = cfg.engines["llm"]
    assert llm.kind == "http" and llm.device == "gpu" and llm.cmd[0].endswith("start-lite.sh"), llm
    assert set(llm.modes) == {"lite", "fast"} and llm.mode == "lite", "lite by default, fast the owner's option"
    assert llm.modes["fast"]["cmd"][0].endswith("start-fast.sh") and all(m["about"] for m in llm.modes.values())
    assert "127.0.0.1" in llm.cmd and str(llm.port) in llm.cmd, "the LLM listens on this machine only"
    assert cfg.engines["dictation"].device == "cpu" and cfg.engines["ocr"].kind == "worker"
    assert cfg.role("ocr") == "ocr" and cfg.role("llm") == "llm", "each role has its engine"
    for e in cfg.engines.values():  # every engine has measured memory and a start deadline
        assert e.ram_mib > 0 and e.start_timeout_s > 0, e
        assert (e.gpu_mib > 0) == (e.device == "gpu"), e
    # the OCR engine runs the server's own model worker, and no engine runs any other of this repo's Python modules (the
    # app's: they leave Waudio with the server split)
    assert cfg.engines["ocr"].cmd[-2:] == ["-m", "waudio.modelserver.worker"], cfg.engines["ocr"].cmd
    run_as_module = [c[i + 1] for e in cfg.engines.values() for c in [e.cmd, *[m["cmd"] for m in e.modes.values()]]
                     for i in range(len(c) - 1) if c[i] == "-m"]
    assert run_as_module and all(m.split(".")[0] != "waudio" or m.startswith("waudio.modelserver") for m in run_as_module), \
        run_as_module


def defaults_are_filled_in():
    cfg = config.parse(base())
    e = cfg.engines["tts"]
    assert e.health == "/health" and e.stop_grace_s > 0 and e.unload_timeout_s > 0 and e.autostart is False and e.card == 0
    assert cfg.margin_gpu_mib > 0 and cfg.margin_ram_mib > 0 and cfg.check_every_s > 0 and cfg.health_failures >= 1


def an_engine_is_named_as_the_owner_names_it_else_by_its_model_file():
    """What the Mac's pages and callers see for an engine's model: its mode's own name, else the engine's, else its
    model file's name (no folders, no extension, no shard number); "" when its command names no model file. Each model
    choice (mode) by its own, whichever mode the engine is in now."""
    d = base()
    e = d["engines"]["tts"]
    HOSTED = ["breeze-server", "--host", "127.0.0.1"]
    cases = [  # (the engine's model, its modes, its mode now, its command's extra words, the name)
        ("Breeze 2", {}, "", [], "Breeze 2"),
        ("", {}, "", ["-m", "/opt/models/Qwen4-35B-A3B-IQ4_XS-00001-of-00002.gguf"], "Qwen4-35B-A3B-IQ4_XS"),
        ("", {}, "", [], ""),
        ("Engine's", {"a": {"cmd": HOSTED, "model": "Mode's"}, "b": {"cmd": HOSTED}}, "a", [], "Mode's"),
        ("Engine's", {"a": {"cmd": HOSTED, "model": "Mode's"}, "b": {"cmd": HOSTED}}, "b", [], "Engine's"),
    ]
    assert cases
    for model, modes, mode, extra, name in cases:
        e.update(model=model, modes=modes, mode=mode, cmd=["breeze-server", "--host", "127.0.0.1", *extra])
        spec = config.parse(d).engines["tts"]
        assert spec.model_name() == name, (model, mode, extra, spec.model_name())
    # each choice its own file's name when none is given, whichever mode the engine is in now
    lite, fast = ([*HOSTED, "-m", f"/m/{n}.gguf"] for n in ("Qwen3-8B-Q4", "Qwen3-30B-Q4"))
    e.update(model="", modes={"lite": {"cmd": lite}, "fast": {"cmd": fast}}, mode="lite", cmd=lite)
    spec = config.parse(d).engines["tts"]
    assert (spec.model_name("lite"), spec.model_name("fast"), spec.model_name()) == ("Qwen3-8B-Q4", "Qwen3-30B-Q4", "Qwen3-8B-Q4")


def an_unnamed_engine_is_named_by_the_model_file_it_runs_wherever_its_command_says_it():
    """No name given: the model file after -m, else one on its own (not a flag's value), else the one a script it runs
    names (its comments skipped); a worker by its setup. Never a program's module (python -m …) or the engine's id."""
    folder = Path(tempfile.mkdtemp())
    script = folder / "start-lite.sh"
    script.write_text('#!/bin/bash\n# was /old/Old-Model-Q4.gguf\nM="/m/Qwen4-35B-A3B-IQ4_XS-00001-of-00002.gguf"\n'
                      'exec llama-server -m "$M" "$@"\n')
    plain = folder / "notes.txt"
    plain.write_text("/m/Not-A-Script.gguf\n")  # a file that isn't a script is never read for a model
    program = folder / "engine.py"
    program.write_text('#!/usr/bin/env python3\nMODEL = "/m/Its-Own-Stand-In.gguf"\n')  # a program's source: never read
    cases = [  # (the http engine's command, the name)
        (["llama-server", "-m", "/m/Qwen3-ASR-1.7B-Q8_0.gguf", "--mmproj", "/m/mmproj-Q8_0.gguf", "--host", "127.0.0.1"],
         "Qwen3-ASR-1.7B-Q8_0"),
        (["breeze-server", "/m/breeze-tts-2-q8_0.gguf", "--host", "127.0.0.1"], "breeze-tts-2-q8_0"),
        (["llama-server", "--mmproj", "/m/mmproj-Q8_0.gguf", "--host", "127.0.0.1"], ""),  # a flag's value: not its model
        ([str(script), "--host", "127.0.0.1"], "Qwen4-35B-A3B-IQ4_XS"),
        ([str(plain), "--host", "127.0.0.1"], ""),
        ([str(program), "--host", "127.0.0.1"], ""),
        (["/venv/bin/python3", str(script), "--host", "127.0.0.1"], ""),  # the script isn't what the command runs
        (["/venv/bin/python3", "-m", "pkg.worker", "--host", "127.0.0.1"], ""),  # a module, not a model
        (["uv", "run", "python", "-m", "pkg.worker", "--host", "127.0.0.1"], ""),  # whatever runs it
        (["/opt/x/server.bin", "--host", "127.0.0.1"], ""),  # the program itself, not its model
        (["start-lite.sh", "--host", "127.0.0.1"], ""),  # a script by a bare name: never looked for in the current folder
        (["mlx-server", "--model", "/m/Qwen3-8B-4bit", "--host", "127.0.0.1"], "Qwen3-8B-4bit"),  # a model folder
        (["llama-server", "--model=/m/Gemma-3-4B-Q4.gguf", "--host", "127.0.0.1"], "Gemma-3-4B-Q4"),
        (["llama-server", "--mmproj=/m/mmproj-Q8_0.gguf", "--host", "127.0.0.1"], ""),  # a flag's value, = form
    ]
    assert cases
    d = base()
    here = os.getcwd()
    os.chdir(folder)  # the script by its bare name is right here: still never read
    try:
        for cmd, name in cases:
            d["engines"]["tts"].update(cmd=cmd)
            assert config.parse(d).engines["tts"].model_name() == name, (cmd, config.parse(d).engines["tts"].model_name())
    finally:
        os.chdir(here)
    workers = [  # (the worker's start settings, the name)
        ({"kind": "ocr", "setup": "ppocr", "models_dir": "/m/OCR"}, "PP-OCRv6 small"),
        ({"kind": "ocr", "setup": "custom", "models_dir": "/m/OCR", "reader": "GLM-OCR/GLM-OCR-mlx-8bit"}, "GLM-OCR-mlx-8bit"),
        ({"kind": "ocr", "setup": "glm", "models_dir": "/m/OCR"}, "GLM-OCR 4-bit"),
        ({"kind": "ocr", "setup": "paddle-vl", "models_dir": "/m/OCR"}, "PaddleOCR-VL-1.5 int8"),
        ({"kind": "ocr", "setup": "custom", "models_dir": "/m/OCR"}, ""),  # no page reader given: nothing to name
    ]
    assert workers
    for worker, name in workers:
        d = base()
        d["engines"]["ocr"] = {"kind": "worker", "cmd": ["/venv/bin/python", "-m", "pkg.worker"], "worker": worker,
                               "role": "ocr", "device": "cpu", "ram_mib": 1000, "start_timeout_s": 60}
        assert config.parse(d).engines["ocr"].model_name() == name, (worker, config.parse(d).engines["ocr"].model_name())


def an_old_settings_file_with_a_home_engine_still_reads():
    """gpu_home and gpu_home_after_s (no longer used: an idle card is emptied instead) are read, whatever they say."""
    d = base()
    d["server"].update(gpu_home="nope", gpu_home_after_s=0)
    cfg = config.parse(d)
    assert cfg.gpu_home == "nope" and cfg.gpu_free_after_s == 60.0, cfg


def the_owners_gpu_choices_kept_at_once_are_all_kept():
    """Two GPU choices kept at the same moment (the idle time and a reservation, from two calls) both survive."""
    import threading
    status = Path(tempfile.mkdtemp()) / "status.json"
    go = threading.Barrier(2)
    real = config.kept_gpu

    def slow_read(path):  # a slow disk: the read and the write of a change far apart, as they can be
        out = real(path)
        time.sleep(0.02)
        return out

    def keep(**v):
        go.wait()
        config.keep_gpu(status, **v)
    config.kept_gpu = slow_read
    try:
        threads = [threading.Thread(target=keep, kwargs={"free_after_s": 5.0}),
                   threading.Thread(target=keep, kwargs={"reserved_until": 0.0})]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    finally:
        config.kept_gpu = real
    assert config.kept_gpu(status) == {"free_after_s": 5.0, "reserved_until": 0.0}, config.kept_gpu(status)


def a_mistake_is_refused_with_a_reason_that_names_it():
    cases = [  # (what goes wrong, words the reason must hold)
        (lambda d: d["engines"]["tts"].update(gpu_mb=1), ["tts", "gpu_mb"]),  # a typo
        (lambda d: d["engines"]["tts"].update(model="/opt/models/breeze.gguf"), ["tts", "model", "never a path"]),
        (lambda d: d["engines"]["tts"].update(modes={"a": {"cmd": ["x"], "model": "C:\\models\\a"}}), ["tts", "modes.a", "model"]),
        (lambda d: d["engines"]["tts"].pop("port"), ["tts", "port"]),
        (lambda d: d["engines"]["tts"].update(device="npu"), ["tts", "device", "npu"]),
        (lambda d: d["engines"]["tts"].update(start_timeout_s="soon"), ["tts", "start_timeout_s"]),
        (lambda d: d["server"].update(gpus="dual"), ["gpus", "dual"]),  # designed, not switched on in this build
        (lambda d: d["engines"]["tts"].pop("gpu_mib"), ["tts", "gpu_mib"]),  # a GPU engine without its measured memory
        (lambda d: d["engines"]["tts"].update(device="cpu"), ["tts", "gpu_mib"]),  # a CPU engine that asks for GPU
        (lambda d: d["engines"]["tts"].update(card=1), ["tts", "card 1"]),  # one card only
        (lambda d: d["engines"]["tts"].update(kind="worker"), ["tts", "worker"]),  # a worker needs its start settings
        (lambda d: d["engines"]["tts"].update(role="asr"), ["tts", "LLAMA_MEDIA_MARKER"]),  # dictation's marker unset
        (lambda d: d["engines"]["tts"].update(health_timeout_s=0), ["tts", "time limit"]),
        (lambda d: d["engines"]["tts"].update(health="health"), ["tts", "health", "/"]),
        (lambda d: d["engines"]["tts"].update(unload="/v1/unload"), ["tts", "pair"]),
        (lambda d: d["engines"]["tts"].update(env={"THREADS": 12}), ["tts", "env"]),
        (lambda d: d["engines"]["tts"].update(mode="fast"), ["tts", "mode", "modes"]),  # a mode with none to choose from
        (lambda d: d["engines"]["tts"].update(modes={"lite": {"cmd": ["x", "--host", "127.0.0.1"]}}, mode="fast"),
         ["tts", "fast", "lite"]),
        (lambda d: d["engines"]["tts"].update(modes={"fast": {"cmd": ["x", "--host", "0.0.0.0"]}}), ["tts", "127.0.0.1"]),
        (lambda d: d["engines"]["tts"].update(modes={"fast": {"cmd": ["x", "--host", "127.0.0.1"], "gpu": 1}}),
         ["tts", "modes.fast", "gpu"]),
        (lambda d: d["engines"].update(asr={**d["engines"]["tts"], "device": "cpu", "gpu_mib": 0}), ["asr", "8137", "tts"]),
        (lambda d: d["engines"]["tts"].update(cmd=["breeze-server"]), ["tts", "127.0.0.1"]),  # reachable from the network
        (lambda d: d["engines"]["tts"].update(cmd=["breeze-server", "127.0.0.1"]), ["tts", "--host"]),  # not its host
        (lambda d: d["engines"]["tts"].update(cmd=["breeze-server", "--host", "127.0.0.1", "--host=0.0.0.0"]), ["tts", "--host"]),
        (lambda d: d["engines"]["tts"].update(start_timeout_s=float("nan")), ["tts", "time limit"]),
        (lambda d: d["engines"]["tts"].update(stop_grace_s=float("inf")), ["tts", "time limit"]),
        (lambda d: d["server"].update(status_file="status.lock"), ["status_file", ".lock"]),  # it would be its own lock
        (lambda d: d["server"].update(status_file=""), ["status_file"]),
        (lambda d: d["engines"].update(ocr={"kind": "worker", "worker": {"kind": "ocr"}, "cmd": ["python"], "device": "cpu",
                                            "ram_mib": 10, "start_timeout_s": 5, "unload": "/u", "load": "/l"}), ["ocr", "worker", "unload"]),
        (lambda d: d["engines"]["tts"]["cmd"].extend(["--port", "8138"]), ["tts", "8138", "8137"]),  # its cmd says another port
        (lambda d: d["engines"].update(llm={**d["engines"]["tts"], "port": 8090, "cmd": ["x", "--host", "127.0.0.1"],
                                            "role": "llm"}, tts={**d["engines"]["tts"], "role": "llm"}), ["role", "llm", "also"]),
        (lambda d: d["engines"].update(ocr={"kind": "worker", "worker": {"kind": "ocr"}, "cmd": ["python"], "device": "cpu",
                                            "ram_mib": 10, "start_timeout_s": 5, "role": "llm"}), ["ocr", "http engine"]),
        (lambda d: d["server"].update(listen="8080"), ["listen", "host:port"]),
        (lambda d: d["server"].update(listen="0.0.0.0:\u00b2"), ["listen", "host:port"]),  # a digit to Python, not a port
        (lambda d: d["server"].update(listen="0.0.0.0:8137"), ["listen", "8137", "tts"]),  # an engine's port
        (lambda d: d["server"].update(wait_s=float("nan")), ["wait_s"]),
        (lambda d: d["engines"]["tts"].update(role="tts"), ["voices_dir", "tts"]),  # read-aloud needs the voices
        (lambda d: d["engines"]["tts"].update(role="speech"), ["tts", "role", "speech"]),
        (lambda d: d["server"].update(voices_dir="/v") or d["engines"]["tts"].update(role="tts", cmd=["breeze-server",
         "--host", "127.0.0.1", "--voices-dir", "/elsewhere"]), ["--voices-dir", "/elsewhere"]),  # two folders
        (lambda d: d["server"].update(voices_dir="/v") or d["engines"]["tts"].update(role="tts"), ["--voices-dir"]),
        (lambda d: d["engines"]["tts"].update(slots=0), ["tts", "slots"]),  # the GPU queue's settings
        (lambda d: d["engines"]["tts"].update(call_s=0), ["tts", "call_s"]),
        (lambda d: d["engines"]["tts"].update(ready_s=float("nan")), ["tts", "ready_s"]),
        (lambda d: d["engines"]["tts"].update(loaded="/props"), ["tts", "loaded"]),
        (lambda d: d["engines"]["tts"].update(loaded="props !is_sleeping"), ["tts", "loaded"]),
        (lambda d: d["engines"]["tts"].update(unload="/sleep", load="/tokenize {content}"), ["tts", "load", "JSON"]),
        (lambda d: d["engines"]["tts"].update(unloaded_gpu_mib=2300), ["tts", "unloaded_gpu_mib"]),  # without unload
        (lambda d: d["engines"]["tts"].update(unload="/sleep", load="/w", unloaded_gpu_mib=4300), ["tts", "unloaded_gpu_mib"]),
        (lambda d: d["server"].update(default_priority="urgent"), ["default_priority", "urgent", "live"]),
        (lambda d: d["server"].update(gpu_free_after_s=float("nan")), ["gpu_free_after_s"]),
        (lambda d: d["server"].update(control_from=["10.0.0"]), ["control_from", "10.0.0"]),
        (lambda d: d["server"].update(control_from=[5]), ["control_from", "5"]),
        (lambda d: d["engines"]["tts"].update(role="ocr"), ["tts", "worker"]),  # a page reader is a model worker
        (lambda d: d.update(surprise={}), ["surprise"]),
    ]
    assert cases
    for change, words in cases:
        d = base()
        change(d)
        refused(d, *words)


def a_load_is_admitted_only_with_the_margin_free():
    cfg = config.parse(base())
    tts = cfg.engines["tts"]
    free = {"gpu": 8000, "ram": 20000}
    led = Ledger(cfg, gpu_free=lambda card=0: free["gpu"], ram_free=lambda: free["ram"])
    ok, why = led.admit(tts, holders=[])
    assert ok and why == "", why
    free["gpu"] = tts.gpu_mib + cfg.margin_gpu_mib - 1  # one MiB short of the margin
    ok, why = led.admit(tts, holders=["llm"])
    assert not ok and "GPU" in why and str(tts.gpu_mib) in why and "llm" in why, why
    free["gpu"] = 8000; free["ram"] = tts.ram_mib + cfg.margin_ram_mib - 1
    ok, why = led.admit(tts, holders=[])
    assert not ok and "RAM" in why, why
    ok, why = led.admit(tts, holders=[], gpu_only=True)  # loading back an unloaded engine: its RAM is already held
    assert ok, why


def an_engine_still_starting_has_its_need_reserved():
    d = base()
    d["engines"]["llm"] = {**d["engines"]["tts"], "port": 8090, "gpu_mib": 3000}
    cfg = config.parse(d)
    led = Ledger(cfg, gpu_free=lambda card=0: 7000, ram_free=lambda: 30000)  # the LLM hasn't taken its memory yet
    assert led.admit(cfg.engines["tts"], holders=[])[0]
    ok, why = led.admit(cfg.engines["tts"], holders=["llm"], starting=[cfg.engines["llm"]])
    assert not ok and "GPU" in why, why  # 7000 - 3000 (reserved) - 4300 < 300; without the reservation it would fit


def a_gpu_whose_memory_cant_be_read_admits_nothing():
    cfg = config.parse(base())
    led = Ledger(cfg, gpu_free=lambda card=0: None, ram_free=lambda: 30000)
    ok, why = led.admit(cfg.engines["tts"], holders=[])
    assert not ok and "can't be read" in why, why


def a_stuck_gpu_reading_counts_as_unreadable_within_its_limit():
    """A stand-in nvidia-smi that never lets go of its output (a child keeps it open, as a hung driver call would keep
    the reading from ending): the reading gives up at its limit and says "can't be read", and what it left is ended."""
    bin_ = Path(tempfile.mkdtemp(prefix="fake-nvidia-smi-"))
    fake = bin_ / "nvidia-smi"
    fake.write_text("#!/bin/bash\nsleep 30 &\necho $! > \"$(dirname \"$0\")/child\"\nsleep 30\n")
    fake.chmod(0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{bin_}:{path}"
    try:
        t = time.monotonic()
        free = ledger_module.gpu_free_mib(0)
        took = time.monotonic() - t
    finally:
        os.environ["PATH"] = path
    assert free is None and took < ledger_module.GPU_READ_S + 1.5, (free, took)
    child = int((bin_ / "child").read_text())
    for _ in range(40):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the reading's leftover child still runs")


def a_cpu_engine_needs_no_gpu():
    d = base()
    d["engines"]["dictation"] = {"kind": "http", "cmd": ["llama-server", "--host", "127.0.0.1"], "port": 8091, "device": "cpu", "ram_mib": 1100,
                                 "start_timeout_s": 30}
    cfg = config.parse(d)
    led = Ledger(cfg, gpu_free=lambda card=0: 0, ram_free=lambda: 30000)  # GPU full: a CPU engine still fits
    ok, why = led.admit(cfg.engines["dictation"], holders=["llm"])
    assert ok, why


the_server_example_reads_with_its_four_engines()
defaults_are_filled_in()
a_mistake_is_refused_with_a_reason_that_names_it()
an_engine_is_named_as_the_owner_names_it_else_by_its_model_file()
an_unnamed_engine_is_named_by_the_model_file_it_runs_wherever_its_command_says_it()
an_old_settings_file_with_a_home_engine_still_reads()
the_owners_gpu_choices_kept_at_once_are_all_kept()
a_load_is_admitted_only_with_the_margin_free()
an_engine_still_starting_has_its_need_reserved()
a_gpu_whose_memory_cant_be_read_admits_nothing()
a_cpu_engine_needs_no_gpu()
a_stuck_gpu_reading_counts_as_unreadable_within_its_limit()
print("model server config checks: ok")
