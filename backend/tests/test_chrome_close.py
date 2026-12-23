#!/usr/bin/env python3
"""The extension tests' throwaway Chrome (browser/tools/chrome.mjs) leaves no profile behind when it closes outside a
test run (to the Trash): not when one of Chrome's helpers outlives it for a moment and still writes into the profile
(close() waits for it), nor when a helper never ends (close() stops it). Inside a test run (testscratch: the run's own
folder) the profile stays in that folder, and no helper of it runs on. A script that closes its Chrome ends at once
(close()'s waits never hold node: they held every check that drives Chrome ~5 s). A stand-in Chrome (a shell script, as $CHROME,
that quits when told over DevTools) plays them, so no real Chrome is needed.

  python3 backend/tests/test_chrome_close.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
# needs: node
import os, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from waits import nothing_more_for

ROOT = Path(__file__).resolve().parents[2]
CHROME_MJS = ROOT / "browser" / "tools" / "chrome.mjs"
# quits when told to over DevTools (its pipe, fd 3), as Chrome does on Browser.close; its helper (its own process, the
# profile in its command line, as Chrome's helpers have) writes into the profile after HELPER_WRITES_AFTER seconds
FAKE = """#!/bin/bash
for a in "$@"; do case "$a" in --user-data-dir=*) d="${a#--user-data-dir=}";; esac; done
perl -e 'select(undef, undef, undef, $ARGV[1]); mkdir $ARGV[0]; mkdir "$ARGV[0]/late"' "$d" "$HELPER_WRITES_AFTER" &
touch "$d/up" "$d/made-by-$$"
printf '%s\n' "$@" > "$d/args-$$"
head -c 1 <&3 > /dev/null && touch "$TOLD"
"""
CLOSE = (f"import {{ launch }} from {str(CHROME_MJS)!r}; import {{ existsSync }} from 'node:fs'; const c = await launch();"
         " if (!await c.until(async () => existsSync(c.profile + '/up'), 5000, 10)) throw new Error('the stand-in never came up');"
         " await c.close(); console.log(c.profile);")


def closed_with_helper_writing_after(seconds, tmp, run=None):
    """Launch and close the stand-in Chrome whose helper writes after `seconds`: the profile's path. run: a test run's
    folder it closes inside (else outside any run)."""
    fake = Path(tmp) / "chrome"
    fake.write_text(FAKE)
    fake.chmod(0o700)
    env = {k: v for k, v in scratch.stand_in_trash().items() if k != "TEST_SCRATCH_RUN"}  # (its Trash: the run's)
    if run:
        env.update(TEST_SCRATCH_RUN=str(run), TMPDIR=str(run))
    told = Path(tmp) / f"told-{seconds}-{bool(run)}"
    p = subprocess.run(["node", "--input-type=module", "-e", CLOSE], capture_output=True, text=True, timeout=30,
                       env={**env, "CHROME": str(fake), "HELPER_WRITES_AFTER": str(seconds), "TOLD": str(told)})
    assert p.returncode == 0, p.stdout + p.stderr
    assert told.exists(), "told to close over DevTools (a Chrome stopped by a signal leaves a copy of its app behind)"
    return p.stdout.strip()


def left_behind(profile):
    """Whether the profile is still there; a left one goes to the Trash (never deleted outright) after a look."""
    if not Path(profile).exists():
        return None
    what = sorted(os.listdir(profile))
    subprocess.run(["trash", profile], env=scratch.stand_in_trash())  # into the run's own Trash
    return what


def helpers_of(profile):
    return subprocess.run(["pgrep", "-f", re.escape(profile)], capture_output=True, text=True).stdout.split()


def a_helper_writing_just_after_chrome_quits_leaves_no_profile(tmp):
    profile = closed_with_helper_writing_after(1.0, tmp)  # after the profile went to the Trash, as close() was
    nothing_more_for(1.5)  # past the helper's write
    assert profile and (left := left_behind(profile)) is None, f"left behind: {profile}: {left}"


def a_helper_that_never_ends_is_stopped_and_leaves_no_profile(tmp):
    profile = closed_with_helper_writing_after(30, tmp)
    assert profile and (left := left_behind(profile)) is None, f"left behind: {profile}: {left}"
    assert not helpers_of(profile), f"still running: {helpers_of(profile)}"


def inside_a_test_run_the_profile_stays_in_its_folder_and_no_helper_runs_on(tmp):
    run = Path(tempfile.mkdtemp(dir=tmp))  # a test run's folder, as testscratch makes it
    profile = closed_with_helper_writing_after(30, tmp, run)
    assert profile and Path(profile).parent == run and Path(profile).is_dir(), (profile, run)  # the run's folder holds it
    assert not helpers_of(profile), f"still running: {helpers_of(profile)}"



def a_script_that_closes_its_chrome_ends_at_once(tmp):
    """Once close() returns, nothing of it keeps node running: the script ends within a moment, not after close()'s
    longest wait (5 s)."""
    fake = Path(tmp) / "chrome"
    fake.write_text(FAKE)
    fake.chmod(0o700)
    env = {k: v for k, v in scratch.stand_in_trash().items() if k != "TEST_SCRATCH_RUN"}
    timed = CLOSE.replace("console.log(c.profile);", "const closed = Date.now(); process.on('exit', () => console.log(Date.now() - closed));")
    p = subprocess.run(["node", "--input-type=module", "-e", timed], capture_output=True, text=True, timeout=30,
                       env={**env, "CHROME": str(fake), "HELPER_WRITES_AFTER": "0.1", "TOLD": str(Path(tmp) / "told-exit")})
    assert p.returncode == 0, p.stdout + p.stderr
    assert int(p.stdout.split()[-1]) < 1000, f"node ran on {p.stdout.split()[-1]} ms after close()"



tmp = tempfile.mkdtemp()  # the stand-in Chrome's folder (in the run's)
a_helper_writing_just_after_chrome_quits_leaves_no_profile(tmp)
a_helper_that_never_ends_is_stopped_and_leaves_no_profile(tmp)
inside_a_test_run_the_profile_stays_in_its_folder_and_no_helper_runs_on(tmp)
a_script_that_closes_its_chrome_ends_at_once(tmp)
print("chrome close checks: ok")
