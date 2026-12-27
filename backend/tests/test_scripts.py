#!/usr/bin/env python3
"""The project's shell scripts never delete: what they replace or remove goes to the Trash (`trash`),
so a wrong path can be put back. A delete command (rm, rmdir, unlink as a word anywhere, find -delete,
git clean) in a tracked .sh file fails; the same word in a comment or in another word (perform,
unlinked, rm.txt) does not. Every mktemp names its folder through TMPDIR (`mktemp "${TMPDIR:-/tmp}/name.XXXXXX"`):
macOS's own mktemp may not follow TMPDIR, and a test run's temp files belong in the run's folder. In the test harness
(backend/tests, browser/tools, frontend/tools) one permanent removal of whole folders is allowed: the shared test kit's
sweep of its finished run folders under /tmp/ts (testscratch.py, the owner's "Exception: test scratch", 2026-12-11);
any other there is a failure. (The app removing its own temp folders at run time is the app's own behaviour.)

  python3 backend/tests/test_scripts.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import re, subprocess
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]

# the command as a word anywhere (sudo rm, xargs rm, -exec rm, /bin/rm, \rm …), find -delete, git clean
DELETE = re.compile(r"(?<![\w.-])(rm|rmdir|unlink)(?![\w.-])|\s-delete\b|\bgit\s+clean\b")


def deletes(text):
    """(line number, line) of every delete command, comments left out."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)#.*$", "", line)
        if DELETE.search(code):
            out.append((n, line.strip()))
    return out


MKTEMP = re.compile(r"(?<![\w.-])mktemp(?![\w.-])")


def bare_mktemps(text):
    """(line number, line) of every mktemp that doesn't name its folder through TMPDIR, comments left out."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)#.*$", "", line)
        if MKTEMP.search(code) and not re.search(r"mktemp\s+(-d\s+)?[\"']?\$\{?TMPDIR", code):
            out.append((n, line.strip()))
    return out


def the_scan_finds_a_bare_mktemp():
    cases = ["F=$(mktemp)", "D=$(mktemp -d)", "X=$(mktemp -t waudio)", "Y=$(mktemp /tmp/a.XXXXXX)"]
    assert cases
    for line in cases:
        assert bare_mktemps(line), line
    assert not bare_mktemps('F=$(mktemp "${TMPDIR:-/tmp}/a.XXXXXX")') and not bare_mktemps('D=$(mktemp -d "$TMPDIR/b.XXXXXX")') \
        and not bare_mktemps("# mktemp is fine in a comment")


def no_script_has_a_bare_mktemp():
    scripts = [ROOT / p for p in subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True,
                                                 text=True, check=True).stdout.split()]
    assert scripts, "no tracked .sh file found"
    found = [f"{p.relative_to(ROOT)}:{n}: {l}" for p in scripts for n, l in bare_mktemps(p.read_text())]
    assert not found, "a mktemp that doesn't name its folder through TMPDIR:\n  " + "\n  ".join(found)


def the_scan_finds_a_delete():
    cases = ['rm -rf "$OUT"', 'if [ -e x ]; then rm -f "$F"; fi', "  rmdir old", "x && unlink y",
             "find . -name '*.tmp' -delete", "for f in a b; do rm $f; done", "sudo rm x", "FOO=1 rm x",
             "/bin/rm x", "\\rm x", "ls | xargs rm", "find . -exec rm {} +", "git clean -fd", 'x=$(rm a)']
    assert cases
    for line in cases:
        assert deletes(line), line
    assert not deletes('trash "$OUT"  # never rm -rf') and not deletes("perform the build") \
        and not deletes("echo removed; unlinked=1") and not deletes("cp rm.txt firm-rm.log")


# removing a whole folder for good, in Python or JavaScript
FOLDER_GONE = re.compile(r"\brmtree\s*\(|\brmSync\s*\(|\brmdirSync\s*\(|(?<![\w.])rm\s*\(|\.rm\s*\(|\brmdir\s*\("
                         r"|\[\s*[\"']rm[\"']")  # (TemporaryDirectory's own cleanup aside: kept by decision)
SWEEP_ONLY = {"backend/tests/testscratch.py"}  # the kit's sweep: its finished run folders under /tmp/ts, nothing else
#: the sweep's two removals, word for word: the run folder, and the same
#: folder once more after a test left in it a folder it may not write to; a third, or one of anything else, fails
SWEEP_REMOVAL = "shutil.rmtree(gone, ignore_errors=True)"
#: files of an optional test kit carried byte for byte (pinned to its release), each allowed its removals for good by name
#: (the owner's word, 2026-12-12, "Allow, by name"), one reason each; one more in one, or one in any other file, still
#: fails. Every one lies under /tmp/ts (the test-scratch exception; the kit lists each with its reason)
KIT_REMOVALS = {
    "backend/tests/selftest.py": ("the kit's self-test removes the keep- folder it made, inside its own run under /tmp/ts",
                                  "its own project folders under /tmp/ts in which no run lives, once every check "
                                  "passed (remove_own_folders)"),
    "backend/tests/harness/fixture_footprint.py": "carried inert (a pytest tool): its scratch checkout in its run folder",
    "backend/tests/harness/memory_budget.py": "carried inert (a pytest plug-in): its own state folder",
    "backend/tests/harness/subtest_order.py": "carried inert (it runs pytest): its own gate folder",
}


def folder_removals(text):
    """(line number, line) of every call that removes a whole folder for good, comments left out."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)(#|//).*$", "", line)
        if FOLDER_GONE.search(code):
            out.append((n, line.strip()))
    return out


def the_scan_finds_a_folder_removal():
    cases = ["shutil.rmtree(d)", "    shutil.rmtree(gone, ignore_errors=True)", "rmSync(dir, { recursive: true })",
             "fs.rmdirSync(x)", "import shutil; shutil.rmtree (p)", "await rm(dir, { recursive: true })",
             "fs.promises.rm(d, {recursive: true})", "fs.rmdir(d, cb)", "os.rmdir(d)", "Path(d).rmdir()",
             'subprocess.run(["rm", "-rf", d])']
    assert cases
    for line in cases:
        assert folder_removals(line), line
    assert not folder_removals("# shutil.rmtree is never used here") and not folder_removals("// rmSync: not here") \
        and not folder_removals("trash(folder)") and not folder_removals("perform(x)") and not folder_removals("confirm(x)")


def only_the_kits_sweep_removes_folders_for_good():
    """In the test harness: the kit's sweep is the one place that removes a folder for good (this file's own examples aside)."""
    files = [f for f in subprocess.run(["git", "ls-files", "backend/tests", "browser/tools", "frontend/tools"], cwd=ROOT,
                                       capture_output=True, text=True, check=True).stdout.splitlines()
             if f.endswith((".py", ".mjs", ".js")) and f != "backend/tests/test_scripts.py"]
    assert files, "no tracked test code found"
    found = {f: folder_removals((ROOT / f).read_text(errors="replace")) for f in files}
    found = {f: hits for f, hits in found.items() if hits}
    allowed = SWEEP_ONLY | set(KIT_REMOVALS)
    carried = [f for f in KIT_REMOVALS  # (the public copy leaves the harness out, so none of its files)
               if not f.startswith("backend/tests/harness/") or (ROOT / "backend/tests/harness_settings.py").is_file()]
    assert all((ROOT / f).is_file() for f in carried), "an allowed kit file is gone: take it off KIT_REMOVALS"
    assert set(found) <= allowed, "removes a folder for good, not through the Trash:\n  " + "\n  ".join(
        f"{f}:{n}: {l}" for f, hits in found.items() if f not in allowed for n, l in hits)
    reasons = {f: (why,) if isinstance(why, str) else why for f, why in KIT_REMOVALS.items()}
    more = {f: found.get(f, []) for f in carried if len(found.get(f, [])) != len(reasons[f])}
    assert not more, f"a kit file has more or fewer removals for good than KIT_REMOVALS names: {more}"
    sweep = found.get("backend/tests/testscratch.py", [])
    assert [line.split("  #")[0] for _, line in sweep] == [SWEEP_REMOVAL] * 2, f"the kit's two removals, in its sweep: {sweep}"


def no_script_deletes():
    scripts = [ROOT / p for p in subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True,
                                                 text=True, check=True).stdout.split()]
    assert scripts, "no tracked .sh file found"
    found = [f"{p.relative_to(ROOT)}:{n}: {l}" for p in scripts for n, l in deletes(p.read_text())]
    assert not found, "deletes instead of trash:\n  " + "\n  ".join(found)


the_scan_finds_a_delete()
no_script_deletes()
the_scan_finds_a_folder_removal()
only_the_kits_sweep_removes_folders_for_good()
the_scan_finds_a_bare_mktemp()
no_script_has_a_bare_mktemp()
print("script checks: ok")
