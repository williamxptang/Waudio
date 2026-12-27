"""The language model's own settings (Settings → Model → LLM → This Mac: advanced): what each may be, and what [llm] says.
Nothing of any engine or machine is in here."""

# [llm] in config.toml: key -> (what it is unless you change it, the choices, or a (least, most)
# range). The page's choices and server/driver_api.py's check are these too.
OPTIONS = {
    "thinking": ("low", ["off", "low", "high", "xhigh"]),  # the levels Qwen4 itself knows
    "temperature": (0.0, (0.0, 2.0)),
    "top_p": (1.0, (0.05, 1.0)),
    "top_k": (0, [0, 10, 20, 40, 100]),
    "answer_tokens": (300, [100, 300, 1000, 2000, 4000]),
    "context_tokens": (9000, [6000, 9000, 16000, 32000, 64000]),
    # these four count from the next load
    "draft": ("auto", ["off", "auto", "1", "2", "3", "4"]),
    "compress_bits": (8, [0, 8, 4]),
    "cache_gb": (8, [2, 4, 8, 16, 32]),
    "fast_reading_from": (128, [32, 64, 128, 256, 512, 1024]),
}


def allowed(key, value):
    """Whether [llm] may hold this. (True is not the number 1.)"""
    default, choices = OPTIONS[key]
    if isinstance(value, bool) != isinstance(default, bool):
        return False
    if isinstance(choices, tuple):
        return isinstance(value, (int, float)) and choices[0] <= value <= choices[1]
    return value in choices


def option(cfg, key):
    """What [llm] says, or the usual value where it says nothing usable (a file edited by hand)."""
    value = cfg.get(key)
    return value if allowed(key, value) else OPTIONS[key][0]
