#!/usr/bin/env python3
"""Copies oMLX's engine out of the oMLX app into Waudio's data folder, for mac-driver's language model.

    python3 packaging/macos/copy_llm_engine.py [--from oMLX.app/Contents/Resources] [--to folder]

What goes: oMLX's Python, its code, its licence files and only the libraries the engine imports (with their
package details), as APFS clones (no space until one side changes), and a manifest.json. Only the oMLX version
the worker was tried with is taken. It is built beside the target, checked there (the engine imports from the copy,
with the original out of reach of Python's path), then swapped in whole; an older copy goes to the Trash. Run it
again after installing a new Waudio that asks for another oMLX version. Nothing is downloaded.
"""
import argparse, datetime, hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path

TESTED = "0.8.7"
APP = "/Applications/oMLX.app/Contents/Resources"
BACKEND = Path(__file__).resolve().parents[2] / "backend"
SITE = Path("Python/framework-mlx-base/lib/python3.11/site-packages")
PYTHON = Path("Python/cpython-3.11")
# in the engine's own Python: import what the worker uses, and say which files that took
PROBE = """import json, sys
from waudio.mac_driver import qwen4
qwen4.parts(everything=True)
print(json.dumps([f for m in list(sys.modules.values())
                  for f in [getattr(m, "__file__", None), *list(getattr(m, "__path__", []))] if isinstance(f, str)]))
"""


class Refused(Exception):
    pass


def version(source):
    try:
        found = re.search(r'__version__ = "([^"]+)"', (source / "omlx" / "_version.py").read_text())
    except OSError:
        found = None
    if not found:
        raise Refused(f"No oMLX in {source}. Give --from the Resources folder inside oMLX.app.")
    return found.group(1)


def imported(root):
    """The files the worker's imports take, run by root's Python with root's code and libraries."""
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/"), "PYTHONNOUSERSITE": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "PYTHONPATH": os.pathsep.join(map(str, (BACKEND, root, root / SITE)))}
    r = subprocess.run([str(root / PYTHON / "bin" / "python3"), "-c", PROBE], env=env, cwd=BACKEND,
                       capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise Refused(f"The engine in {root} doesn't import:\n{r.stderr[-3000:]}")
    return [Path(f) for f in json.loads(r.stdout.splitlines()[-1])]


def libraries(site, files):
    """Names in site that hold those files, and the package details (dist-info) of each."""
    names = {f.relative_to(site).parts[0] for f in files if f.is_relative_to(site) and f != site}
    for info in site.glob("*.dist-info"):
        try:
            owned = {line.split(",")[0].split("/")[0] for line in (info / "RECORD").read_text().splitlines()}
        except OSError:
            continue
        if names & owned:
            names.add(info.name)
    return sorted(names)


def clone(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/bin/cp", "-c", "-R", str(source), str(target)], check=True)


def manifest(root, omlx):
    files = sorted([str(p.relative_to(root)), p.lstat().st_size] for p in root.rglob("*") if p.is_symlink() or p.is_file())
    return {"omlx": omlx, "date": datetime.date.today().isoformat(), "bytes": sum(size for _, size in files),
            "sha256": hashlib.sha256(json.dumps(files).encode()).hexdigest(), "files": files}


def trash(path):
    subprocess.run(["trash", str(path)], check=True)


def swap_in(building, target):
    """building becomes target; an earlier copy goes to the Trash only once the new one is in its place."""
    old = target.parent / f".{target.name}.old"
    if old.exists():
        trash(old)
    if target.exists():
        target.rename(old)
    try:
        building.rename(target)
    except BaseException:
        if old.exists():
            old.rename(target)
        raise
    if old.exists():
        trash(old)


def copy(source, target):
    source, target = source.resolve(), target.expanduser().resolve()
    omlx = version(source)
    if omlx != TESTED:
        raise Refused(f"That is oMLX {omlx}; this copy was tried with {TESTED} only. Nothing was changed.")
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise Refused("The copy can't go inside what it is copied from.")
    if target.exists() and not (target / "manifest.json").is_file() and any(target.iterdir()):
        raise Refused(f"{target} holds something else: it isn't an earlier copy of the engine. Nothing was changed.")
    names = libraries(source / SITE, imported(source))
    building = target.parent / f".{target.name}.new"
    if building.exists():
        trash(building)
    building.mkdir(parents=True)
    try:
        clone(source / "omlx", building / "omlx")
        clone(source / PYTHON, building / PYTHON)
        for name in names:
            clone(source / SITE / name, building / SITE / name)
        for folder in (source, source.parent):  # the app's own licence and notice, where it has them
            for text in [*folder.glob("LICENSE*"), *folder.glob("NOTICE*")]:
                shutil.copy2(text, building / text.name)
        if not (building / "NOTICE").exists():
            (building / "NOTICE").write_text(
                f"oMLX {omlx} (https://github.com/jundot/omlx), Apache License 2.0, copied unchanged from the oMLX app\n"
                "on this Mac. Each library keeps its own licence in its package details (site-packages/*.dist-info).\n")
        stray = [f for f in imported(building) if f.is_relative_to(source)]
        if stray:
            raise Refused(f"The copy still reads from the original: {stray[0]}")
        written = manifest(building, omlx)
        (building / "manifest.json").write_text(json.dumps(written))
        swap_in(building, target)
    except BaseException:
        if building.exists():
            trash(building)
        raise
    return names, written


def main(argv=None):
    sys.path.insert(0, str(BACKEND))
    from waudio import NAME
    p = argparse.ArgumentParser(description="Copy oMLX's engine for mac-driver's language model.")
    p.add_argument("--from", dest="source", default=APP, type=Path, help="oMLX.app/Contents/Resources")
    p.add_argument("--to", default=Path(f"~/Library/Application Support/{NAME}/mac-driver/engine"), type=Path)
    a = p.parse_args(argv)
    try:
        names, written = copy(a.source, a.to)
    except Refused as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Copied oMLX {written['omlx']}'s engine to {a.to.expanduser()}: {len(names)} libraries and package "
          f"folders, {len(written['files'])} files, {written['bytes'] / 1e6:.0f} MB (clones: they share the disk's space).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
