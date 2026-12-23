"""Speech → text. See engine.py (Engine), safeguards.py, script.py, models/.

Engine and its names load on first use (PEP 562): a part of the package that needs none of them (the model server's
speech helpers: asr_text, safeguards, spoken) is imported without numpy."""
_ENGINE = ("SAMPLE_RATE", "Engine", "Result", "keyboard_choice")


def __getattr__(name):
    if name in _ENGINE:
        from . import engine
        return getattr(engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
