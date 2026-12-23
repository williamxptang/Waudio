"""The owner's options for one voice model (the ⚙︎ on its card: Settings → Model), kept on this Mac in [hub] model_options
under "<backend>:<model>". Nothing here is stored on the model server: the hub adds them to each call, and a program's own
value in its call wins (only what the call doesn't say is added).

    TTS_OPTIONS   temperature, top_p, top_k (read-aloud's sampling)

(The LLM has no options here: every LLM call goes to Wbridge, which keeps its own. An older config.toml's
model_options.llm is read and ignored.)
"""
import math
from pathlib import Path

TTS_OPTIONS = {"temperature": float, "top_p": float, "top_k": int}
RANGES = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (0, 1000)}


class OptionsError(ValueError):
    pass


def check(service, options, where="model_options"):
    """options for a model of this service ("tts"), checked whole: OptionsError naming the mistake."""
    known = TTS_OPTIONS if service == "tts" else {}
    if not isinstance(options, dict):
        raise OptionsError(f"{where} must be a table")
    unknown = sorted(set(options) - set(known))
    if unknown:
        raise OptionsError(f"{where}: unknown option {', '.join(unknown)} (known: {', '.join(known) or 'none'})")
    for k, typ in known.items():
        if k not in options:
            continue
        v = options[k]
        if typ is float and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if isinstance(v, bool) != (typ is bool) or not isinstance(v, typ):
            raise OptionsError(f"{where}: {k} must be {typ.__name__}")
        if k in RANGES:
            lo, hi = RANGES[k]
            if not (math.isfinite(v) and lo <= v <= hi):
                raise OptionsError(f"{where}: {k} must be from {lo:g} to {hi:g}")


def local_voice(hub, model):
    """The owner's options for a voice model on this Mac (its path), from [hub] as the TTS page keeps them: under
    "mac:" and the name the page shows it by (engine.tts.scan_models: its folder's name)."""
    if not model:
        return {}
    return ((hub.get("model_options") or {}).get("tts") or {}).get(f"mac:{Path(model).name}", {})
