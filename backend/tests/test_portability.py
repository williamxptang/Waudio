#!/usr/bin/env python3
"""Mac-only code stays where it may be: the portable app (backend/waudio) uses MLX and macOS's own
APIs, commands and folders only in the places made for them — platforms/ (per OS), browser_os/macos.py,
and the model runners that declare macOS (engine/models RUNNERS and TTS_RUNNERS, engine/ocr's page
reader). Anywhere else, one would break the app on another computer. And off the Mac, a voice model says
why it can't run, the settings refuse it, and loading one raises that reason before any model library.

  python3 backend/tests/test_portability.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import ast, re, sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "waudio"
sys.path.insert(0, str(PKG.parent))
from waudio.engine import models  # noqa: E402
from waudio.mac_driver import COMMANDS  # noqa: E402

MAC_LIBS = {"mlx", "mlx_audio", "mlx_lm", "mlx_vlm", "AppKit", "Quartz", "Foundation", "objc", "PyObjCTools",
            "AVFoundation", "CoreAudio", "Cocoa", "ApplicationServices"}
MAC_STRINGS = re.compile(  # a macOS command (the whole argument, or followed by its flags) or folder, or a
    # model / Apple library named for a dynamic import ("mlx.core"; plain "mlx" is a weights format)
    r"^(osascript|pbcopy|pbpaste|afplay|say|screencapture|caffeinate|defaults|launchctl|open|codesign|pmset|ioreg|"
    r"mdfind|sw_vers)($| -)|^-R$|/System/Library|~/Library|/Library/|Group Containers|"
    r"^(mlx|mlx_audio|mlx_lm|mlx_vlm|AppKit|Quartz|Foundation|objc|PyObjCTools|AVFoundation)\.\w")


def mac_runners():
    """Runner modules (engine/models) whose every platform is macOS."""
    tables = [models.RUNNERS] + ([models.TTS_RUNNERS] if hasattr(models, "TTS_RUNNERS") else [])
    return {PKG / "engine" / "models" / f"{name}.py" for t in tables for name, r in t.items() if r["platforms"] == {"darwin"}}


def allowed(path):
    rel = path.relative_to(PKG)
    return (rel.parts[0] == "platforms" or rel == Path("browser_os/macos.py") or path in mac_runners()
            or rel == Path("engine/ocr/vlm.py")  # READER_RUNNER: macOS only (test_ocr_levels)
            or rel == Path("mac_driver/qwen4.py")  # the worker of this Mac's own language model: runs only there (llm.py)
            or rel in (Path("priority.py"), Path("modelserver/priority.py")))  # wire_model only looks MLX up among loaded
    # modules, never imports it (test_priority); the model server's copy is the same code (test_modelserver_contract)


def command_words(tree, commands):
    """ids of the strings that are mac-driver's own command names ("open", "say"): compared with something, or in a
    tuple of nothing but such names that is compared or a constant of the module. The same words anywhere else, as in
    an argument list, are the shell's."""
    ok = set()

    def names(node):
        parts = node.elts if isinstance(node, ast.Tuple) and len(node.elts) > 1 else [node]
        if all(isinstance(p, ast.Constant) and p.value in commands for p in parts):
            ok.update(map(id, parts))
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare):
            for side in (n.left, *n.comparators):
                names(side)
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Tuple):
            names(n.value)
    return ok


def uses(path):
    """[(line, what)] Mac-only imports and command / folder strings in a file (docstrings and comments aside)."""
    tree = ast.parse(path.read_text())
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    if path.parent.name == "mac_driver":
        docs |= command_words(tree, COMMANDS)
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            found += [(n.lineno, a.name) for a in n.names if a.name.split(".")[0] in MAC_LIBS]
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0 and n.module.split(".")[0] in MAC_LIBS:
            found.append((n.lineno, n.module))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and MAC_STRINGS.search(n.value):
            found.append((n.lineno, repr(n.value[:50])))
    return found


def off_the_mac_voice_models_say_why_and_load_no_library():
    import json, tempfile
    from types import SimpleNamespace
    from waudio import config
    from waudio.engine import tts
    from waudio.server.api import Api
    root = Path(tempfile.mkdtemp())
    for name, mtype in (("qwen", "qwen3_tts"), ("breeze", "breeze_tts")):
        (root / name).mkdir()
        (root / name / "config.json").write_text(json.dumps({"model_type": mtype, "quantization": {"bits": 4}}))
        scratch.sized(root / name / "model.safetensors", b"x" * 8, 11_000_000)
    api = Api(SimpleNamespace(cfg=config.load(config.EXAMPLE)))
    models.PLATFORM = "linux"
    try:
        tts.forget_scans()
        found = tts.scan_models(root)
        assert len(found) == 2 and all("Apple Silicon" in m["why"] for m in found), found
        for m in found:
            try:
                api.validate("read", "model", m["path"]); raise AssertionError(f"{m['name']} was accepted")
            except ValueError as e:
                assert "Apple Silicon" in str(e), e
            try:
                tts.TtsEngine({"model": m["path"]}).load(); raise AssertionError(f"{m['name']} loaded")
            except RuntimeError as e:
                assert "Apple Silicon" in str(e), e
        loaded = [m for m in sys.modules if m.split(".")[0] in {"mlx", "mlx_audio", "mlx_lm", "mlx_vlm"}]
        assert not loaded, f"a model library was loaded: {loaded[:3]}"
    finally:
        models.PLATFORM = sys.platform
        tts.forget_scans()
    assert all(m["why"] == "" for m in tts.scan_models(root))  # on this Mac they run


def off_the_mac_wbridge_starts_and_stops_nothing():
    """No Wbridge folder (NO_FOLDER) and no launchctl: Start refuses before it touches the stopped file, Stop refuses
    before any call or write, both in plain words."""
    import tempfile
    from waudio import wbridge
    from waudio import platforms as osd
    folder = Path(tempfile.mkdtemp())
    (folder / "stopped").write_text("")
    ran = []
    saved = getattr(osd, "wbridge_start_argv", None)
    osd.wbridge_start_argv = lambda uid, label: None  # as on Linux or Windows
    try:
        w = wbridge.Wbridge(folder=folder, run=lambda argv: ran.append(argv) or (0, ""))
        try:
            w.start(); raise AssertionError("Start must refuse where there is no launchctl")
        except ValueError as e:
            assert "isn't available on this computer" in str(e), e
        assert (folder / "stopped").exists() and not ran, "a refused Start left the stopped file alone and ran nothing"
        calls = []
        n = wbridge.Wbridge(folder=wbridge.NO_FOLDER)
        n.call = lambda *a, **k: calls.append(a)
        for when in ("now", "idle"):
            try:
                n.stop(when); raise AssertionError("Stop must refuse with no folder")
            except ValueError as e:
                assert "isn't available on this computer" in str(e), e
        assert not calls, calls
    finally:
        if saved is None:
            del osd.wbridge_start_argv
        else:
            osd.wbridge_start_argv = saved


off_the_mac_voice_models_say_why_and_load_no_library()
off_the_mac_wbridge_starts_and_stops_nothing()
files = sorted(PKG.rglob("*.py"))
assert files and mac_runners(), "no source files or no macOS runner found"
worker = PKG / "mac_driver" / "qwen4.py"  # allowed its libraries, and nothing else of the Mac's
assert uses(worker) and all(what.startswith("mlx") or "mlx_vlm" in what for _, what in uses(worker)), uses(worker)
leaks = {f"{p.relative_to(PKG)}:{line}": what for p in files if not allowed(p) for line, what in uses(p)}
assert not leaks, "Mac-only code outside its places:\n  " + "\n  ".join(f"{k}  {v}" for k, v in sorted(leaks.items()))
# in mac_driver "open" and "say" are command names, but a real call of the shell's is still seen
import tempfile  # noqa: E402
planted = Path(tempfile.mkdtemp()) / "mac_driver" / "planted.py"
planted.parent.mkdir()
for code, seen in (('if name in ("type", "say", "open"): pass', 0), ('A = ("open", "say")', 0), ('ok = name == "open"', 0),
                   ('subprocess.run(["open", "-a", name])', 1), ('subprocess.run(("say", text))', 1), ('os.system("open")', 1),
                   ('A = ["say", "hello"]', 1), ('A = ("open", "-a", "Mail")', 1), ('def f():\n    a = ("open", "say")\n    run(a)', 2),
                   ('run("say -v Samantha")', 1), ('open("x")', 0)):
    planted.write_text(code)
    assert len(uses(planted)) == seen, (code, uses(planted))
# and the check sees what it looks for: the places that may use them do
assert uses(PKG / "platforms" / "macos.py") and uses(PKG / "browser_os" / "macos.py")
print(f"portability checks: ok ({len(files)} files)")
