#!/usr/bin/env python3
# alone: it tells a clone from a copy by the disk's free space, which other files' writes would move
"""The extension tests' throwaway Chrome (browser/tools/chrome.mjs) inside a test run starts from the run's one settled
profile (made once, by the run's first Chrome; each later one an APFS clone of it), with Chrome's disk-writing
background work off; outside a run, a new empty profile. A stand-in Chrome (a shell script, as $CHROME) plays it.
# needs: node

  python3 backend/tests/test_chrome_profile.py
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



def inside_a_test_run_each_chrome_starts_from_one_settled_profile():
    """Inside a test run the first Chrome makes the run's settled profile once; every Chrome after starts from a clone of
    it (not a new profile it fills from nothing), with Chrome's disk-writing background work off: one --disable-features
    holding both that and a check's own; each really a clone (a full copy is said). Outside a run: a new, empty
    profile."""
    fake = Path(tmp) / "chrome"
    fake.write_text(FAKE)
    fake.chmod(0o700)
    run = Path(tempfile.mkdtemp(dir=tmp))
    two = (f"import {{ launch }} from {str(CHROME_MJS)!r}; import {{ readdirSync, writeFileSync }} from 'node:fs';"
           " import { randomBytes } from 'node:crypto';"
           " const seen = [];"
           " for (let i = 0; i < 2; i++) { const c = await launch(['--disable-features=TheChecksOwn']);"
           "   const want = process.env.TEST_SCRATCH_RUN ? 2 : 1;"  # its own mark, and inside a run the settled profile's
           "   if (!await c.until(async () => readdirSync(c.profile).filter(n => n.startsWith('args-')).length >= want, 5000, 10))"  # (written last)
           "     console.error('not all marks: ' + readdirSync(c.profile));"
           "   seen.push(readdirSync(c.profile)); await c.close(); console.log(c.profile);"
           # real data in the settled profile (a copy of zeros proves nothing): a clone of it takes no room, a copy 16 MB
           "   if (i === 0 && process.env.TEST_SCRATCH_RUN) writeFileSync(process.env.TEST_SCRATCH_RUN + '/chrome-template/blob', randomBytes(16e6)); }"
           " console.log(JSON.stringify(seen));")
    cases = [(True, run), (False, None)]  # (inside a run?, its folder)
    assert cases
    for inside, folder in cases:
        env = {k: v for k, v in scratch.stand_in_trash().items() if k != "TEST_SCRATCH_RUN"}  # (its Trash: the run's)
        if inside:
            env.update(TEST_SCRATCH_RUN=str(folder), TMPDIR=str(folder))
        else:
            env["TMPDIR"] = tmp
        p = subprocess.run(["node", "--input-type=module", "-e", two], capture_output=True, text=True, timeout=60,
                           env={**env, "CHROME": str(fake), "HELPER_WRITES_AFTER": "0", "TOLD": str(Path(tmp) / "told-two")})
        assert p.returncode == 0, p.stdout + p.stderr
        assert "copied, not cloned" not in p.stderr, p.stderr  # each profile really a clone (cp -c copies in full where it can't)
        seen = json.loads(p.stdout.strip().splitlines()[-1])
        second = [n for n in seen[1] if n.startswith("made-by-")]
        assert (len(second) == 2) == inside, (inside, seen[1])  # its own mark, and the settled profile's
        args = [n for n in seen[1] if n.startswith("args-")]
        assert args, seen[1]
        if inside:
            assert (folder / "chrome-template" / "Default").is_dir(), "the run's settled profile, made once"
            profile = Path(p.stdout.strip().splitlines()[1])
            told = [l for f in profile.glob("args-*") for l in f.read_text().splitlines() if l.startswith("--disable-features=")]
            assert any("TheChecksOwn" in l and "OptimizationHints" in l for l in told) and all(len(f.read_text().split("--disable-features=")) <= 2 for f in profile.glob("args-*")), told


tmp = tempfile.mkdtemp()  # the stand-in Chrome's folder (in the run's)
inside_a_test_run_each_chrome_starts_from_one_settled_profile()
print("chrome profile checks: ok")
