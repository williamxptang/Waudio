"""The language models in a folder, for Settings → Model → LLM → This Mac, and why one can't run here.

    scan(root) -> [{"path", "name", "size_gb", "model_type", "why"}]     why: "" = this engine can run it
"""
import json
from pathlib import Path

from ..engine import models

RUNNABLE = {"qwen4_moe"}  # config.json "model_type" values the worker has been tried with (add new ones here)


def look(folder):
    """One folder -> its entry, or None if it holds no model."""
    folder = Path(folder)
    try:
        config = json.loads((folder / "config.json").read_text())
    except (OSError, ValueError):
        return None
    kind = config.get("model_type") if isinstance(config, dict) else None
    if not kind:
        return None
    size = sum(p.stat().st_size for p in folder.glob("*.safetensors") if p.is_file())
    why = ""
    if kind not in RUNNABLE:
        why = "Only Qwen4 mixture-of-experts models run here for now."
    elif not config.get("quantization") or models.weights_format(folder) == "pt":
        why = "Only the smaller MLX versions of a model run here."
    elif size < 10_000_000:  # none, or only the placeholders of a download not finished
        why = "Its model files are missing."
    return {"path": str(folder), "name": folder.name, "size_gb": round(size / 1e9, 2), "model_type": kind, "why": why}


def scan(root):
    return models.scan(root, look=look)
