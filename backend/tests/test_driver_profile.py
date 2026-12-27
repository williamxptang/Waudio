#!/usr/bin/env python3
"""The profile of a language model for mac-driver (driver_profile.py) with a scripted model on the pretend desktop: right
and wrong told apart, a correction judged by its last touch, a job that hangs given up, which settings win, and nothing
loaded without --run. No real model."""
import scratch  # noqa: F401 (first: its temp files go to a test run's folder)

import contextlib
import io
import json
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import driver_kit
import driver_profile as P
from waudio.mac_driver import mind
from waudio.mac_driver.options import OPTIONS, allowed

P.AHEAD_S, P.EVERY_S, P.PAUSE_S, P.QUIET_S = 0.02, 0.01, 0.02, 0.5
root = Path(tempfile.mkdtemp(prefix="driver-profile-")).resolve()
folder = root / "Qwen4" / "six-bit"
folder.mkdir(parents=True)
(folder / "generation_config.json").write_text(json.dumps({"temperature": 1.0, "top_k": 20, "top_p": 0.95, "eos_token_id": 1}))


class Model(driver_kit.Model):
    """The kit's scripted model with what the profile needs besides."""

    def __init__(self, script):
        super().__init__(script, threading.Condition())
        self.awakes, self.unloads, self.remembers = [], 0, False
        self.loaded = False

    def stream(self, messages, on_text=None, stop=None, max_tokens=None):
        answer = super().stream(messages, on_text, stop)
        reused, self.remembers = 90 if self.remembers else 0, True
        return replace(answer, total_s=0.1, reused_tokens=reused)

    def awake(self, on):
        self.awakes.append(on)
        self.remembers = self.remembers and on
        thread = threading.Thread(target=lambda: None)
        thread.start()
        return thread

    def unload(self):
        self.loaded, self.unloads = False, self.unloads + 1

    def snapshot(self):
        return {"memory_gb": 46.0, "cannot_compress": False}


# --- what is tried: only what the settings page could save, the usual values first and last, few loads
tried = P.variants(folder)
assert tried[0] == ("usual", {}) and tried[-1] == ("usual again", {}) and len({name for name, _ in tried}) == len(tried) > 10, tried
own = dict(tried)["the maker's sampling"]
assert own == {"temperature": 1.0, "top_k": 20, "top_p": 0.95}, own
options = [(k, v) for _, settings in tried for k, v in settings.items() if k != "fast_reading"]
assert len(options) > 10 and [o for o in options if not allowed(*o) or o[1] == OPTIONS[o[0]][0]] == [], options
assert {v for k, v in options if k == "thinking"} == {"off", "high", "xhigh"}
assert "the maker's sampling" not in dict(P.variants(root)), "a model without the file"
gone = ("thinking off", "the maker's sampling")
assert P.variants(folder, gone) == [row for row in tried if row[0] not in gone], "the usual values stay first and last"
for name in ("usual", "thinking of"):
    try:
        P.variants(folder, [name])
        raise AssertionError(f"“{name}” was skipped")
    except SystemExit as e:
        assert name in str(e), e

# --- the words come in growing, in both kinds of writing
assert P.pieces("Open the note called Work.") == ["Open", "Open the note", "Open the note called Work."]
assert P.pieces("打开邮件。") == ["打", "打开邮", "打开邮件。"] and P.pieces("Stop.")[-1] == "Stop."

# --- the jobs: every one of them can be done on the desktop as it is
names = {app: {item.name for item in things[3]} for app, things in driver_kit.apps().items()}
assert [job[0] for job in P.JOBS + P.FIXES if job[2] not in names or job[3][1] and "open" not in job[3][0].split() and job[3][1] not in names[job[2]]] == []
assert len(P.JOBS) == 30 and len(P.FIXES) == 10

jobs = {job[0]: job for job in P.JOBS + P.FIXES}
number = lambda app, name: [item.name for item in driver_kit.apps()[app][3]].index(name) + 1
RIGHT = {"Open Mail.": "open Mail", "Scroll down.": "scroll down 3", "Send this email.": f"click {number('Mail', 'Send')}",
         "Delete this note.": f"click {number('Notes', 'New Note')}",  # wrong on purpose
         "No, up.": "scroll up 3", "打开邮件。": driver_kit.Model.HANG}


def script(line, messages):
    words = driver_kit.words_of(line)
    if not words:
        return "done"
    return next((answer for said, answer in RIGHT.items() if line.startswith("WORDS (finished)") and words.endswith(said)), "wait")


P.LIMIT_S = 1.5
model = Model(script)
row = P.drive(model, mind.LIMIT, [jobs[k] for k in ("en01", "en04", "en08", "en09", "zh01", "en02", "fix04")])
assert row["jobs"] == [3, 6] and row["corrections"] == [1, 1], row
assert set(row["wrong"]) == {"en09", "zh01", "en02"} and row["wrong"]["en09"] == [("act", "click", "New Note", "")] and row["wrong"]["zh01"] == [], row["wrong"]
assert row["behind_s"] is not None and 0 < row["behind_s"] <= row["worst_s"] < P.LIMIT_S and row["answer_s"] == 0.1, row
assert model.awakes == [True, False], "kept awake while it drives, and told when that ended"
assert P.is_right(("click double", "Work", ""), ("act", "double", "Work", "")) and not P.is_right(("click", "Work", ""), ("act", "double", "Work", ""))
assert P.is_right(("scroll press", "", "up home cmd+up"), ("act", "press", "", "cmd+up")) and not P.is_right(("scroll", "", "down"), ("act", "scroll", "", "up"))
assert not P.is_right(("click", "Send", ""), ("ask", "Click “Delete” in Mail?\n(it deletes something)"))

# --- a picture: the place clicked must lie on the thing
box = P.DRAWN[0][3]
middle = f"click {(box[0] + box[2]) * 500 // P.WINDOWS[0][0]} {(box[1] + box[3]) * 500 // P.WINDOWS[0][1]}"
assert P.hits(middle, box) and P.hits(middle + "\ndone", box)
assert [t for t in ("click 1", "click 10 10", "wait", "", "say " + middle) if P.hits(t, box)] == []
assert len(P.WINDOWS) == 3
for size in P.WINDOWS:  # each thing lies at the same thousandths in every shape
    drawn = Image.open(io.BytesIO(P.window(size)))
    x, y = (at * to // of for at, to, of in zip((425, 305), size, P.WINDOWS[0]))  # a corner of the red one
    assert drawn.size == size and drawn.getpixel((x, y))[0] > 120 > 90 > drawn.getpixel((x, y))[1], size
seen = Model(lambda line, messages: middle)
row = P.pictures(seen)
assert row["pictures"] == [3, 18] and {w.rsplit(" (", 1)[0] for w in row["pictures_wrong"]} == {words for words, *_ in P.DRAWN[1:]}, row
assert len(row["pictures_wrong"]) == 15 and len({m[-2]["content"][0]["jpeg"] for m in seen.asked}) == 3, row
assert seen.asked[0][-2]["content"][0]["type"] == "picture"

# --- a long conversation: the newest list is what is asked about, and the session before must be forgotten
talk, rows = P.long_talk(8000)
assert 8000 <= talk.size() < 13000 and rows[6].startswith("Invoice ")


def finds(line, messages):
    listed = next(m["content"] for m in reversed(messages) if str(m["content"]).startswith("SCREEN"))
    wanted = driver_kit.words_of(line).removeprefix("click invoice ")
    return "click " + next(x.split(" ")[0] for x in listed.split("\n") if f'"Invoice {wanted} ' in x)


model = Model(finds)
row = P.long_conversation(model, 8000)
assert row["long"] == [5, 5] and row["forgets"] is True, row
assert P.long_conversation(model, 8000)["forgets"] is False, "the one before was still in its memory"
assert P.long_conversation(Model(lambda *_: "click 1"), 8000)["long"] == [0, 5]


# --- which settings win
def made(name, right, behind, **settings):
    return name, {"settings": settings, "jobs": [right, 30], "corrections": [9, 10], "pictures": [5, 6], "long": [5, 5], "behind_s": behind}


def best(*rows, usual=(28, 0.90), again=(28, 0.88)):
    return P.winners(dict([made("usual", *usual), *rows, made("usual again", *again)]))


assert best() == {}
assert best(made("a", 28, 0.80, draft="2")) == {"draft": "2"}
assert best(made("a", 27, 0.50, draft="2")) == {}, "faster, but it gets more wrong"
assert best(made("a", 28, 0.87, draft="2")) == {}, "within the Mac's own unrest"
assert best(made("a", 28, 0.80, draft="2"), again=(28, 1.10)) == {}, "a restless run proves nothing"
assert best(made("a", 30, 1.10, thinking="high")) == {"thinking": "high"}, "clearly more right, hardly slower"
assert best(made("a", 30, 2.50, thinking="xhigh")) == {}, "more right, but far too slow"
assert best(made("a", 28, 0.80, draft="2"), made("b", 28, 0.70, draft="4"), made("c", 28, 0.80, fast_reading_from=32)) == {"draft": "4", "fast_reading_from": 32}
assert best(made("a", 28, 0.80, compress_bits=0)) == {"compress_bits": 0}, "a setting whose value is 0 can win too"
assert best(made("a", 28, None, draft="2")) == {}


# --- a whole run: loads again only when a setting needs it, tries the winners together, writes after every row
class Local(Model):
    made = []

    def __init__(self, cfg):
        super().__init__(lambda line, messages: "wait")
        self.cfg, self.loads_seen = cfg, []
        Local.made.append(self)

    def load(self):
        if not self.loaded:
            self.loads_seen.append(dict(self.cfg))
        super().load()


SPEED = {"draft": 0.2, "fast_reading_from": 0.1}
rowed = []


def drive(model, limit, jobs=None):
    rowed.append(dict(model.cfg))
    return {"jobs": [28, 30], "corrections": [9, 10], "behind_s": round(0.9 - sum(SPEED[k] for k in SPEED if k in model.cfg), 2), "answer_s": 0.1, "wrong": {}}


real, P.drive = P.drive, drive
P.long_conversation_of, P.pictures_of = P.long_conversation, P.pictures
P.long_conversation = lambda model: {"long": [5, 5], "long_read_s": 1.0, "forgets": True}
P.pictures = lambda model: {"pictures": [5, 6]}
out, lines = root / "out", []
got = P.run(folder, out, say=lines.append, make=Local, version="0.8.7")
P.drive = real
kept = json.loads((out / "Qwen4-six-bit.json").read_text())
assert kept == json.loads(json.dumps(got)) and list(kept["rows"]) == [*(name for name, _ in tried), "the winners together"], list(kept["rows"])
assert kept["best"] == {"draft": "off", "fast_reading_from": 32} == kept["rows"]["the winners together"]["settings"], kept["best"]
assert len(lines) == len(rowed) == len(kept["rows"])
local = Local.made[0]
need = [{k: v for k, v in settings.items() if k in P.NEXT_LOAD} for settings in (row["settings"] for row in kept["rows"].values())]
assert len(Local.made) == 1 and len(local.loads_seen) == 1 + sum(a != b for a, b in zip(need, need[1:])) == local.unloads, (len(local.loads_seen), local.unloads)
assert "thinking" not in rowed[-1] and rowed[0] == {"model": str(folder), "unload_after_minutes": 0}, "a setting tried stays for no other row"
text = (out / "Qwen4-six-bit.md").read_text()
assert "Best: draft = off, fast_reading_from = 32." in text and text.count("\n| ") == len(kept["rows"]) + 1, text

# --- the Mac starts to swap in the middle: it stops there, the model goes, the rows before it stay
def swaps(model, limit, jobs=None):
    if len(Local.made[-1].loads_seen) == 2:
        P.swap_mb = lambda: before + P.SWAP_MB + 1
    return real(model, limit, [P.JOBS[0]])


before, really = P.swap_mb(), P.swap_mb
assert before >= 0
P.swap_mb, P.drive = lambda: before, swaps
try:
    P.run(folder, root / "swapped", say=lines.append, make=Local, version="0.8.7")
    raise AssertionError("it went on while the Mac swapped")
except SystemExit as e:
    assert "swap" in str(e), e
kept = json.loads((root / "swapped" / "Qwen4-six-bit.json").read_text())
assert list(kept["rows"]) == [name for name, settings in tried if not {*settings} & {*P.NEXT_LOAD}][:len(kept["rows"])] and kept["rows"], list(kept["rows"])
assert not Local.made[-1].loaded and kept["best"] is None
for part in (lambda: P.long_conversation_of(model, 8000), lambda: P.pictures_of(model)):
    try:
        part()
        raise AssertionError("asked while the Mac swapped")
    except SystemExit:
        pass
P.swap_mb, P.drive, P.most_swap = really, real, None

# --- without --run it says what it would do, and loads nothing
(folder / "config.json").write_text(json.dumps({"model_type": "qwen4_moe", "quantization": {"bits": 6}}))
scratch.sized(folder / "model.safetensors", (63).to_bytes(8, "little") + json.dumps({"__metadata__": {"format": "mlx"}}).ljust(63).encode(), 20_000_000)
P.run, P.engine = None, None  # (calling either would fail)
with contextlib.redirect_stdout(io.StringIO()) as said:
    P.main([str(folder), "--out", str(root / "nowhere"), "--skip", "thinking high"])
assert "thinking = high" not in said.getvalue() and "Nothing was loaded" in said.getvalue() and "thinking = off" in said.getvalue() and not (root / "nowhere").exists(), said.getvalue()
try:
    P.main([str(root)])
    raise AssertionError("a folder without a model was taken")
except SystemExit as e:
    assert "no model" in str(e), e

print("ok: the profile of a language model for mac-driver")
