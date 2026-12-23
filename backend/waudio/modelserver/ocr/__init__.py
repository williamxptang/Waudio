"""Page reading (OCR): which models are in [ocr] models_dir (Settings → Model → OCR), and the setups
that read a page with them (SETUPS). A page is read in a model worker (page.py, through
worker/remote.RemoteOcr); this module and blocks.py only read files: no model library comes in.

describe(folder) -> dict for the settings page, or None if the folder holds no OCR model:

    page reader   a vision-language model that reads a page or a block (config.json model_type in
                  READERS): an MLX build, or the original PyTorch weights
    layout        finds a page's blocks and their reading order    } PaddleOCR models, known by
    text finder   finds the lines of text                          } inference.yml Global.model_name;
    text reader   reads one line                                   } ONNX, or Paddle format to convert

scan(root) finds them, nearest first.
(The model server's own copy of the app's engine/ocr/__init__.py (without its model-folder scanner, describe and scan, the Mac settings page's) (server split phase 3): the server runs without the app's code.)
"""
import json, re, sys
from pathlib import Path


DEFAULT_DIR = "~/Documents/Speech/OCR"  # [ocr] models_dir when config.toml has none (the OCR page knows it too)
READERS = {"glm_ocr": "GLM-OCR", "paddleocr_vl": "PaddleOCR-VL"}  # config.json model_type -> family
ROLES = (("DocLayout", "layout"), ("_det", "text finder"), ("_rec", "text reader"))  # in model_name -> role
MODEL_NAME = re.compile(r"^\s*model_name:\s*['\"]?([\w.\-]+)", re.M)

# The ways to read a page, one per kind of computer (OCR research, 51 test pages). Folders are in
# [ocr] models_dir. Every setup finds blocks with LAYOUT; PP-OCR (DET, REC) reads the lines.
LAYOUT = "onnx/layout-PP-DocLayoutV3"
DET, REC = "onnx/6-PP-OCRv6_small_det", "onnx/6-PP-OCRv6_small_rec"
SETUPS = {
    "glm": {"name": "GLM-OCR 4-bit", "reader": "GLM-OCR/GLM-OCR-mlx-4bit", "family": "GLM-OCR",
            "note": "GLM-OCR 4-bit block by block, with the levers (Mac, M1): 88 %, 3.9 s a page"},
    "paddle-vl": {"name": "PaddleOCR-VL-1.5 int8", "reader": "PaddleOCR-VL-1.5/PaddleOCR-VL-1.5-mlx-int8", "family": "PaddleOCR-VL",
                  "note": "PaddleOCR-VL-1.5 int8 block by block, with the levers (for comparison): 83 %, 4.6 s a page"},
    "ppocr": {"name": "PP-OCRv6 small", "reader": None, "note": "PP-OCRv6 small, CPU only (Pi): 80 %, 0.5 s a page"},
    "custom": {"name": "", "reader": None, "note": "the page reader chosen on Settings → Model → OCR (Custom)"},
}
# Settings → Model → OCR → Performance: each level is a setup (and a route), measured on 51 pages (M5)
LEVELS = {
    "low": {"setup": "ppocr", "route": None, "score": 80.2, "seconds": 0.5, "memory_gb": 2.0,
            "says": "PP-OCRv6 small on the CPU"},
    "standard": {"setup": "glm", "route": 0.95, "score": 83.5, "seconds": 1.8, "memory_gb": 3.0,
                 "says": "GLM-OCR 4-bit, fast mode: PP-OCR keeps the text blocks it is ≥ 95 % sure of"},
    "high": {"setup": "glm", "route": None, "score": 87.7, "seconds": 3.9, "memory_gb": 3.0,
             "says": "GLM-OCR 4-bit reads every block"},
}
# The one page-reader runner (vlm.py, mlx-vlm): MLX builds, on Apple Silicon Macs. Elsewhere the
# levels and the Custom choice that need a page reader say why they can't run; Low (PP-OCR on ONNX)
# runs everywhere.
READER_RUNNER = {"formats": {"mlx"}, "platforms": {"darwin"}}
PLATFORM = sys.platform


def reader_cant_run(fmt="mlx"):
    """Why a page reader can't run here: never on the model server, which reads pages with PP-OCR alone (its page
    reader runner, vlm.py, is the Mac app's), whatever machine it is on."""
    return "The model server reads pages with PP-OCR alone; page readers (MLX) run in the Mac app."


def default_level():
    """High where the page reader runs, else Low (asked each time: never a value fixed at import)."""
    return "high" if not reader_cant_run() else "low"
PROMPTS = {  # each page reader's own block prompts (their model cards), by block kind (blocks.kind)
    "GLM-OCR": {"text": "Text Recognition:", "table": "Table Recognition:", "formula": "Formula Recognition:"},
    "PaddleOCR-VL": {"text": "OCR:", "table": "Table Recognition:", "formula": "Formula Recognition:"},
}


def paths(setup, models_dir, reader=None):
    """The model folders a setup reads with: {"layout", "det", "rec"} (+ "reader"; `reader` — a folder,
    absolute or in models_dir — is the custom setup's). A folder that isn't there raises
    FileNotFoundError naming it."""
    if setup not in SETUPS:
        raise ValueError(f"no OCR setup {setup!r} (there are {', '.join(SETUPS)})")
    if setup == "custom" and not reader:
        raise ValueError("the custom OCR setup needs its page reader folder")
    root = Path(models_dir).expanduser()
    want = {"layout": LAYOUT, "det": DET, "rec": REC}
    if reader or SETUPS[setup]["reader"]:
        want["reader"] = str(reader_path(reader, root)) if reader else SETUPS[setup]["reader"]
    found = {k: root / v for k, v in want.items()}
    for k, p in found.items():
        if not p.is_dir():
            raise FileNotFoundError(f"the OCR setup {setup!r} needs {want[k]} in {root}")
    return found


def reader_path(reader, models_dir):
    """A page reader folder as written in [ocr] reader (absolute, ~/…, or inside models_dir) -> its Path."""
    p = Path(str(reader)).expanduser()
    return p if p.is_absolute() else Path(models_dir).expanduser() / p


def family_of(folder):
    """A page reader folder's family (GLM-OCR, PaddleOCR-VL) from its config.json, or None."""
    try:
        return READERS.get(json.loads((Path(folder) / "config.json").read_text()).get("model_type"))
    except (OSError, ValueError, AttributeError):
        return None


def reader_family(setup, folder):
    """Which prompts a setup's page reader gets: the setup's own family, or (custom) the folder's own.
    A folder this app has no prompts for raises ValueError."""
    family = SETUPS[setup].get("family") or family_of(folder)
    if family not in PROMPTS:
        raise ValueError(f"{Path(folder).name} is not a page reader this app knows (GLM-OCR, PaddleOCR-VL)")
    return family


def chosen(cfg):
    """[ocr] level / reader -> {"level", "setup", "reader", "route"}: what reads a page. A level picks
    its setup; Custom reads with the chosen page reader, or PP-OCR alone when none is chosen."""
    level = cfg.get("level") or default_level()
    if level in LEVELS:
        return {"level": level, "setup": LEVELS[level]["setup"], "reader": None, "route": LEVELS[level]["route"]}
    reader = str(cfg.get("reader") or "").strip()
    if reader:  # as the page and the worker see it: ~ expanded, a name inside models_dir made whole
        reader = str(reader_path(reader, cfg.get("models_dir") or DEFAULT_DIR))
    return {"level": "custom", "setup": "custom" if reader else "ppocr", "reader": reader or None, "route": None}


def level_models(models_dir):
    """Each level -> {"uses": [the folders it reads with], "missing": [those not in models_dir],
    "why": why it can't run on this computer, or ""}."""
    root = Path(models_dir).expanduser()
    out = {}
    for name, level in LEVELS.items():
        reader = SETUPS[level["setup"]]["reader"]
        rel = [LAYOUT, DET, REC] + ([reader] if reader else [])
        out[name] = {"uses": [str(root / r) for r in rel], "missing": [r for r in rel if not (root / r).is_dir()],
                     "why": reader_cant_run() if reader else ""}
    return out


def page_text(page):
    """A page result (page.py) -> {"text": its blocks' text in reading order, "blocks": [{label, kind, text}]}: what
    the model server's front door and the Mac's hub hand out."""
    blocks = [{"label": b.get("label"), "kind": b.get("kind"), "text": b.get("text", "")}
              for b in (page.get("blocks") if isinstance(page, dict) else page) or [] if isinstance(b, dict)]
    return {"text": "\n\n".join(b["text"] for b in blocks if b["text"]), "blocks": blocks}
