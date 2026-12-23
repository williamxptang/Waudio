#!/usr/bin/env python3
"""The owner's mode for an engine on the model server, kept and named (backend/waudio/modelserver/config.py,
gpuqueue.py; stand-ins from gpuqueue_kit.py): the owner's mode is kept across a restart, and kept at once (before it is
applied); a choice taken back before it applies is what is kept; each choice names its model (its own, else the
engine's); a mode without a value takes the engine's own.

  python3 backend/tests/test_modelserver_modes_kept.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, threading, time
from modelserver_kit import SCRATCH, timed, wait_for
from gpuqueue_kit import call, chat, read, server, stop_all



def the_owners_mode_is_kept_across_a_restart():
    d = server(llm_modes={"lite": (), "fast": ("--answer-s", "0")})
    p, q = d["port"], d["sup"].queue
    assert call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})["status"] == 200
    assert wait_for(lambda: q.modes()["llm"]["mode"] == "fast", within=10)
    from waudio.modelserver import config
    status_file = d["sup"].cfg.status_file
    assert config.kept_modes(status_file) == {"llm": "fast"}
    llm = d["sup"].cfg.engines["llm"]
    again = config.parse({"server": {"status_file": status_file, "listen": "127.0.0.1:9"}, "engines": {"llm": {
        "kind": "http", "cmd": llm.modes["lite"]["cmd"], "port": llm.port, "device": "gpu", "gpu_mib": llm.gpu_mib,
        "ram_mib": llm.ram_mib, "start_timeout_s": 5, "modes": llm.modes}}})
    assert again.engines["llm"].mode == "fast" and again.engines["llm"].cmd == llm.modes["fast"]["cmd"]


def the_owners_choice_is_kept_before_it_is_applied():
    from waudio.modelserver import config
    d = server(llm_modes={"lite": (), "fast": ()}, held=True)
    p, q = d["port"], d["sup"].queue
    running = threading.Thread(target=lambda: chat(p, "a long answer"), daemon=True)
    running.start()
    assert wait_for(lambda: q.snapshot()["0"]["running"].get("llm"), within=5)
    call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})
    assert config.kept_modes(d["sup"].cfg.status_file) == {"llm": "fast"}, "a restart meanwhile keeps the choice"
    d["let_go"]()
    running.join(10)


def a_choice_taken_back_before_it_applies_is_what_is_kept():
    from waudio.modelserver import config
    d = server(llm_modes={"lite": (), "fast": ()}, held=True)
    p, q = d["port"], d["sup"].queue
    running = threading.Thread(target=lambda: chat(p, "a long answer"), daemon=True)
    running.start()
    assert wait_for(lambda: q.snapshot()["0"]["running"].get("llm"), within=5)
    call(p, "POST", "/gpu", {"mode": {"llm": "fast"}})
    call(p, "POST", "/gpu", {"mode": {"llm": "lite"}})  # back to where it is, before fast was applied
    assert config.kept_modes(d["sup"].cfg.status_file) == {"llm": "lite"}, "a restart must never start fast"
    d["let_go"]()
    running.join(10)


def each_choice_names_its_model_its_own_else_the_engines():
    """What each choice runs, as the owner named it (the Model pages' cards): a mode's own model, else the engine's,
    else that choice's own model file (never the file of the mode the engine happens to be in)."""
    d = server(llm={"model": "Base 30B"}, llm_modes={"lite": (), "fast": ()}, mode_models={"fast": "Fast 8B"})
    assert d["sup"].queue.modes()["llm"]["models"] == {"lite": "Base 30B", "fast": "Fast 8B"}, d["sup"].queue.modes()
    d = server(llm_modes={"lite": ("-m", "/models/Qwen3-8B-Q4.gguf"), "fast": ("-m", "/models/Qwen3-30B-Q4-00001-of-00002.gguf")})
    assert d["sup"].queue.modes()["llm"]["models"] == {"lite": "Qwen3-8B-Q4", "fast": "Qwen3-30B-Q4"}, \
        ("no names: each its own file's, never the one it runs in now", d["sup"].queue.modes())


def a_mode_without_a_value_takes_the_engines_own():
    from waudio.modelserver.config import EngineSpec
    spec = EngineSpec(name="llm", kind="http", cmd=["a"], cwd="", env={}, port=1, health="/health", health_timeout_s=1,
                      unload="", load="", device="gpu", card=0, gpu_mib=1, ram_mib=1000, start_timeout_s=5,
                      stop_grace_s=1, unload_timeout_s=1, autostart=False, worker={}, role="llm", slots=4,
                      modes={"lite": {"cmd": ["lite"]}, "fast": {"cmd": ["fast"], "slots": 3, "ram_mib": 1800}})
    spec.with_mode("fast")
    spec.with_mode("lite")
    assert (spec.slots, spec.ram_mib) == (4, 1000), "never the last mode's"



try:
    timed(the_owners_mode_is_kept_across_a_restart)
    timed(the_owners_choice_is_kept_before_it_is_applied)
    timed(a_choice_taken_back_before_it_applies_is_what_is_kept)
    timed(each_choice_names_its_model_its_own_else_the_engines)
    timed(a_mode_without_a_value_takes_the_engines_own)
finally:
    stop_all()
print("model server mode kept checks: ok")
