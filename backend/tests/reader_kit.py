"""The run the reader check files share (test_reader_follow.py, test_reader_change.py, test_reader_page.py,
test_reader_stop.py, test_reader_mood_age.py, and the page protection's bridge check): browser/tools/reader-test.mjs, one group at a
time, in a throwaway headless Chrome, and the Chrome profiles it must not leave behind. A helper module, not a check
file: the check files import it after scratch."""
import os, re, subprocess, tempfile
from pathlib import Path

from waits import SKIPPED_REALTIME, SLOW

ROOT = Path(__file__).resolve().parents[2]


def profiles():
    """The throwaway Chrome profiles in the temp folder (chrome.mjs: launch)."""
    prefix = re.search(r"PROFILE_PREFIX = '([^']+)'", (ROOT / "browser" / "tools" / "chrome.mjs").read_text()).group(1)
    return {p.name for p in Path(os.environ.get("TEST_SCRATCH_ORIG_TMPDIR") or tempfile.gettempdir()).glob(prefix + "*")}


def reads_aloud(group):
    """reader-test.mjs --only=group: page (test_reader_page.py), follow (test_reader_follow.py), change (test_reader_change.py), stop (test_reader_stop.py)."""
    before = profiles()
    p = subprocess.run(["node", str(ROOT / "browser" / "tools" / "reader-test.mjs"), f"--only={group}"],
                       capture_output=True, text=True, timeout=28 * SLOW)
    lines = p.stdout.splitlines()
    print(*(l for l in lines if l.startswith(SKIPPED_REALTIME)), sep="\n", flush=True)
    failed = "\n".join(l[:600] for l in lines if l.startswith("FAIL"))  # last: run.py shows the end of a long output
    assert p.returncode == 0 and "reader checks: ok" in p.stdout, f"{p.stdout[-3000:]}{p.stderr[-2000:]}\nfailed:\n{failed}"
    assert profiles() <= before, profiles() - before  # no profile of its own left in the system temp folder
