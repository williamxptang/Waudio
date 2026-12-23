#!/usr/bin/env python3
"""The run's one settled profile for the extension tests' throwaway Chrome (browser/tools/chrome.mjs): a maker of it
that died (killed while it made it) is taken over at once, not waited for; a clone of it that fails is said and recorded
in the run's folder for the runner's report. A stand-in Chrome (a shell script, as $CHROME) plays it.
# needs: node

  python3 backend/tests/test_chrome_template.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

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



def launch_in(run, seconds=30):
    """One stand-in Chrome launched and closed inside the test run `run`: -> (node's exit, its stderr, seconds taken)."""
    fake = Path(tmp) / "chrome"
    fake.write_text(FAKE)
    fake.chmod(0o700)
    one = (f"import {{ launch }} from {str(CHROME_MJS)!r}; const c = await launch(); await c.close();")
    env = {**scratch.stand_in_trash(), "TEST_SCRATCH_RUN": str(run), "TMPDIR": str(run), "CHROME": str(fake),
           "HELPER_WRITES_AFTER": "0", "TOLD": str(Path(tmp) / "told-one")}
    t = time.monotonic()
    p = subprocess.run(["node", "--input-type=module", "-e", one], capture_output=True, text=True, timeout=seconds, env=env)
    return p.returncode, p.stderr, time.monotonic() - t


def a_maker_of_the_settled_profile_that_died_never_holds_up_the_run():
    """A Chrome killed while it made the run's settled profile leaves its mark (its pid): the next one takes the making
    over at once (not a minute's wait for a profile that never comes), and makes it."""
    run = Path(tempfile.mkdtemp(dir=tmp))
    dead = subprocess.Popen(["true"]); dead.wait()  # a pid that has ended
    (run / "chrome-template.making").write_text(str(dead.pid))
    code, err, took = launch_in(run)
    assert code == 0 and took < 20, (code, err[-300:], took)
    assert (run / "chrome-template" / "Default").is_dir() and (run / "chrome-template" / "made-by").exists(), sorted(os.listdir(run))


def a_settled_profile_that_cant_be_cloned_is_recorded_for_the_runner():
    """A clone that fails (here: a file of the settled profile no one may read) starts a new profile, said, and kept in
    the run's folder (chrome-copies) for the runner's report."""
    run = Path(tempfile.mkdtemp(dir=tmp))
    assert launch_in(run)[0] == 0 and (run / "chrome-template" / "Default").is_dir()  # the settled profile, made
    locked = run / "chrome-template" / "locked"
    locked.write_text("x")
    locked.chmod(0)
    try:
        code, err, _ = launch_in(run)
    finally:
        locked.chmod(0o600)  # (readable again: the run's folder can be cleared)
    noted = (run / "chrome-copies").read_text() if (run / "chrome-copies").exists() else ""
    assert code == 0 and "couldn't be cloned" in noted and "couldn't be cloned" in err, (code, noted, err[-300:])


tmp = tempfile.mkdtemp()  # the stand-in Chrome's folder (in the run's)
a_maker_of_the_settled_profile_that_died_never_holds_up_the_run()
a_settled_profile_that_cant_be_cloned_is_recorded_for_the_runner()
print("chrome template checks: ok")
