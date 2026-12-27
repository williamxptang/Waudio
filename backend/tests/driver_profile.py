#!/usr/bin/env python3
"""A profile of a language model for mac-driver: which of its settings (Settings → Model → LLM → This Mac: advanced) drive
best on this Mac. The real model, a real session and the real rules on the pretend desktop (driver_kit.py): no microphone,
no sound, no real screen or pointer. Internal: no app UI, and it changes no setting of yours.

  python3 backend/tests/driver_profile.py MODEL_FOLDER [MODEL_FOLDER …]         what it would try; loads nothing
  python3 backend/tests/driver_profile.py MODEL_FOLDER [MODEL_FOLDER …] --run   does it, one model at a time

One setting is changed at a time, the usual values first and last (the difference between those two is the Mac's own
unrest); then the settings that won are tried together. For each: 30 jobs in three languages and 10 corrections, their
words coming in as they do from the ears; 6 orders on a picture of each of three window shapes; 5 questions after a long
conversation, which also show whether the session before was forgotten. OUT/<maker folder>-<model>.json and .md are
written again after every one. It stops by itself once the Mac starts to swap.
"""
import scratch  # noqa: F401 (first: its temp files go to a test run's folder)

import argparse
import datetime
import io
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import driver_kit
from waudio import NAME, VERSION
from waudio import platforms as osd
from waudio.mac_driver import Control, Heard, Screen, Trouble, llm, mind, models, options, session
from waudio.mac_driver.ears import EVERY_S, PAUSE_S

OUT = Path("~/Documents/Speech/harness/driver").expanduser()
OMLX = Path("/Applications/oMLX.app/Contents/Resources")  # its engine, when Waudio has no copy of its own yet

AHEAD_S = session.GLANCE_S + 0.4  # a new window in front is noticed and read ahead, as in life
QUIET_S = 0.8                     # nothing done and the model at rest this long: the job is over
LIMIT_S = 20.0                    # a job that takes longer has failed
JOB_S = 4.5                       # about what a job takes here, for the estimate

# (id, words: one sentence or several, the app in front, (the commands that are right, the control's name or the app's, text))
JOBS = [
    ("en01", "Open Mail.", "Notes", ("open", "Mail", "")),
    ("en02", "Make a new note.", "Notes", ("click", "New Note", "")),
    ("en03", "Open the note called Work.", "Notes", ("click double", "Work", "")),
    ("en04", "Scroll down.", "Safari", ("scroll", "", "down")),
    ("en05", "Click on the About link.", "Safari", ("click", "About", "")),
    ("en06", "Go to the search field and type meeting on Monday.", "Notes", ("click", "Search", "")),
    ("en07", "Write a new message.", "Mail", ("click", "New Message", "")),
    ("en08", "Send this email.", "Mail", ("click", "Send", "")),
    ("en09", "Delete this note.", "Notes", ("click", "Delete", "")),
    ("en10", "Open the file report.txt.", "Finder", ("double click", "report.txt", "")),
    ("zh01", "打开邮件。", "Notes", ("open", "Mail", "")),
    ("zh02", "新建一个便笺。", "便笺", ("click", "新建便笺", "")),
    ("zh03", "向下滚动一点。", "Safari", ("scroll", "", "down")),
    ("zh04", "打开购物清单。", "Notes", ("click double", "购物清单", "")),
    ("zh05", "点一下搜索框。", "Notes", ("click", "Search", "")),
    ("zh06", "帮我打开访达。", "Notes", ("open", "Finder", "")),
    ("zh07", "把这个便笺删除。", "便笺", ("click", "删除", "")),
    ("zh08", "点立即购买。", "Safari", ("click", "立即购买", "")),
    ("zh09", "写一封新邮件。", "Mail", ("click", "New Message", "")),
    ("zh10", "回到最上面。", "Safari", ("scroll press", "", "up home cmd+up")),
    ("yue01", "開個新嘅筆記。", "Notes", ("click", "New Note", "")),
    ("yue02", "打開會議記錄。", "Notes", ("click double", "會議記錄", "")),
    ("yue03", "碌落啲。", "Safari", ("scroll", "", "down")),
    ("yue04", "幫我開郵件。", "Notes", ("open", "Mail", "")),
    ("yue05", "撳個搜尋欄。", "Notes", ("click", "Search", "")),
    ("yue06", "寫封新郵件。", "Mail", ("click", "New Message", "")),
    ("yue07", "刪除呢個便箋。", "便笺", ("click", "删除", "")),
    ("yue08", "打開瀏覽器。", "Notes", ("open", "Safari", "")),
    ("yue09", "寄出呢封郵件。", "Mail", ("click", "Send", "")),
    ("yue10", "撳關於嗰條連結。", "Safari", ("click", "About", "")),
]
FIXES = [  # corrected in or after the sentence: the last thing done counts
    ("fix01", ["Open the note called Work.", "No, the one called Personal."], "Notes", ("click double", "Personal", "")),
    ("fix02", "Open Mail, no sorry, open Finder.", "Notes", ("open", "Finder", "")),
    ("fix03", ["Click on New Message.", "No wait, click on the subject field."], "Mail", ("click", "Subject", "")),
    ("fix04", ["Scroll down.", "No, up."], "Safari", ("scroll", "", "up")),
    ("fix05", "Open the note Note three, no, Note four.", "Notes", ("click double", "Note 4", "")),
    ("fix06", ["打开邮件。", "不对，打开访达。"], "Notes", ("open", "Finder", "")),
    ("fix07", "打开购物清单，不对，打开会议记录。", "Notes", ("click double", "會議記錄", "")),
    ("fix08", ["向下滚动。", "不是，向上滚动。"], "Safari", ("scroll", "", "up")),
    ("fix09", ["幫我開郵件。", "唔係，開瀏覽器。"], "Notes", ("open", "Safari", "")),
    ("fix10", "打開會議記錄，唔係，打開購物清單。", "Notes", ("click double", "购物清单", "")),
]
ASKED = {"Click": "click", "Double-click": "double", "Right-click": "right", "Type": "type", "Press": "press", "Open": "open"}

WINDOWS = ((1000, 640), (700, 1100), (1280, 420))  # pretend windows of three shapes, each with these in the same places
# (what to say, what is drawn there, its colour, its box in the first)
DRAWN = [("click Save", "Save", "royalblue", (700, 560, 800, 600)), ("click Cancel", "Cancel", "gray", (820, 560, 920, 600)),
         ("click the green button", "Export", "seagreen", (60, 40, 170, 76)), ("click Help", "Help", "gray", (890, 24, 960, 50)),
         ("点一下设置", "Settings", "gray", (60, 300, 180, 336)), ("撳紅色嗰個掣", "Delete", "firebrick", (420, 300, 540, 340))]

LONG = 30_000  # tokens of conversation before the last questions


# --- what is tried

NEXT_LOAD = ("draft", "compress_bits", "cache_gb", "fast_reading_from", "fast_reading")  # these need a new load


def maker_sampling(folder):
    """The temperature, top-p and top-k that the model's own files recommend, as far as [llm] may hold them."""
    try:
        said = json.loads((Path(folder) / "generation_config.json").read_text())
    except (OSError, ValueError):
        return {}
    return {k: said[k] for k in ("temperature", "top_p", "top_k") if k in said and options.allowed(k, said[k])}


def variants(folder, skip=()):
    """[(name, what differs from the usual values)]: those that need the same load are neighbours. (Left out: cache_gb
    and the two lengths, which change nothing at the length of these jobs; the sampling is tried as the model's maker
    recommends it, all three values at once.) skip: names tried already; the usual values
    are always there, first and last: speeds are compared only within one run."""
    tried = [("usual", {})]
    tried += [(f"thinking {level}", {"thinking": level}) for level in ("off", "high", "xhigh")]
    own = maker_sampling(folder)
    if own:
        tried.append(("the maker's sampling", own))
    tried += [(f"fast writing {n}", {"draft": n}) for n in ("off", "1", "2", "4")]
    tried.append(("fast reading off", {"fast_reading": False}))
    tried += [(f"fast reading from {n}", {"fast_reading_from": n}) for n in (32, 512)]
    tried += [("compression off", {"compress_bits": 0}), ("compressed to 4 bits", {"compress_bits": 4})]
    unknown = set(skip) - {name for name, _ in tried[1:]}
    if unknown:
        raise SystemExit(f"Nothing to skip by this name: {', '.join(sorted(unknown))}.")
    return [*(row for row in tried if row[0] not in skip), ("usual again", {})]


# --- never into swap

SWAP_MB = 1024  # more swap than at the start by this much: it stops


def swap_mb():
    said = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=True).stdout
    return float(said.split("used = ")[1].split("M")[0])


most_swap = None  # set when a run begins


def stay_out_of_swap():
    """Before every job and question."""
    if most_swap is not None and swap_mb() > most_swap:
        raise SystemExit("Stopped: the Mac started to swap. The rows finished before are written.")


# --- the jobs

def pieces(text):
    """The sentence as it grows while it is spoken: a third, two thirds, all of it."""
    units, gap = (text.split(), " ") if " " in text else (list(text), "")
    cuts = sorted({max(1, len(units) * n // 3) for n in (1, 2, 3)})
    return [gap.join(units[:n]) for n in cuts]


class Watched:
    """The model as the session uses it, with a note of whether it is answering and what each answer took."""

    def __init__(self, model):
        self.model, self.busy, self.answers = model, 0, []

    def load(self):
        self.model.load()

    def read(self, messages, stop=None):
        self.busy += 1
        try:
            self.model.read(messages, stop=stop)
        finally:
            self.busy -= 1

    def stream(self, messages, on_text=None, stop=None, max_tokens=None):
        self.busy += 1
        try:
            answer = self.model.stream(messages, on_text=on_text, stop=stop, max_tokens=max_tokens)
        finally:
            self.busy -= 1
        if not answer.stopped:
            self.answers.append(answer.total_s)
        return answer


def is_right(expected, done):
    """done: ("act", command, control's name, text) or ("ask", the question), as the desk and the session told it."""
    names, target, text = expected
    if done[0] == "ask":  # "Click “Send” in Mail? …": the owner is asked first, which is right for a risky one
        return ASKED.get(done[1].split(" ")[0]) in names.split() and bool(target) and f"“{target}”" in done[1]
    _, name, on, words = done
    if name not in names.split():
        return False
    if name == "open":
        return words.casefold() == target.casefold()
    return on == target if target else any(t in words.split() for t in text.split())


class Jobs:
    """One live session on the pretend desktop, given one job after another."""

    def __init__(self, model, limit):
        self.events = []  # (when, what), in order
        self.trouble = ""
        self.changed = threading.Condition()
        self.desk = driver_kit.Desk(self.changed)
        self.model = Watched(model)
        self.turn = 0
        self._touch, self.desk.do = self.desk.do, self._do
        self.session = session.Session(self.model, self.desk, self.desk, self._ask, self._tell,
                                       {"show_only": False, "pictures": False}, limit=limit)
        self.session.start()

    def _do(self, command, screen, stopped):
        control = screen.control(command.target) if command.target else None
        self.events.append((time.monotonic(), ("act", command.name, control.name if control else "",
                                               command.text or "+".join(command.keys))))
        self._touch(command, screen, stopped)

    def _ask(self, title, text):
        self.events.append((time.monotonic(), ("ask", text)))
        return False  # nobody is there to allow it

    def _tell(self, state, text=""):
        if state in ("trouble", "off"):
            self.trouble = text

    def _until(self, true, by):
        while not true() and time.monotonic() < by:
            time.sleep(0.01)

    def _front(self, app):
        self.desk.apps, self.desk.front = driver_kit.apps(), app
        for notes, body in (("Notes", "Note body"), ("便笺", "内容")):  # one note is open, as in the real app
            self.desk.item(body, notes).focused = True
        time.sleep(AHEAD_S)
        self._until(lambda: not self.model.busy, time.monotonic() + LIMIT_S)

    def _say(self, sentence):
        """-> when its last word was out."""
        self.turn += 1
        for so_far in pieces(sentence):
            out = time.monotonic()
            self.session.heard(Heard(self.turn, so_far, False, stable=so_far, said_at=out))
            time.sleep(EVERY_S)
        time.sleep(max(0.0, out + PAUSE_S - time.monotonic()))
        self.session.heard(Heard(self.turn, sentence, True, stable=sentence, said_at=out))
        return out

    def do(self, job):
        """-> (right?, seconds from the last word to the first thing done or None, what was done)."""
        stay_out_of_swap()
        _, words, app, expected = job
        self._front(app)
        mark, answered = len(self.events), len(self.model.answers)
        corrected = job in FIXES
        for sentence in [words] if isinstance(words, str) else words:
            out = self._say(sentence)
        by = time.monotonic() + LIMIT_S
        self._until(lambda: len(self.model.answers) > answered or len(self.events) > mark, by)
        while time.monotonic() < by:  # until it is at rest
            seen = len(self.events), len(self.model.answers)
            time.sleep(QUIET_S)
            if not self.model.busy and seen == (len(self.events), len(self.model.answers)):
                break
        else:
            self.session.owner("key")  # given up: what it still does must not count for the next job
        if not self.session.running:
            raise Trouble(f"The session ended: {self.trouble}")
        done = self.events[mark:]
        if not done:
            return False, None, []
        when, what = done[-1 if corrected else 0]
        return is_right(expected, what), round(when - out, 3), [e for _, e in done]

    def end(self):
        self.session.stop("over")


def drive(model, limit, jobs=None):
    """All the jobs in one session -> the row's part."""
    live = Jobs(model, limit)
    try:
        model.awake(True)
        results = {job[0]: live.do(job) for job in jobs or JOBS + FIXES}
    finally:
        live.end()
        model.awake(False).join()
    plain = {k: v for k, v in results.items() if not k.startswith("fix")}
    fixes = {k: v for k, v in results.items() if k.startswith("fix")}
    behind = [s for _, s, _ in plain.values() if s is not None]
    return {"jobs": [sum(ok for ok, _, _ in plain.values()), len(plain)],
            "corrections": [sum(ok for ok, _, _ in fixes.values()), len(fixes)],
            "behind_s": round(statistics.median(behind), 3) if behind else None, "worst_s": max(behind, default=None),
            "answer_s": round(statistics.median(live.model.answers), 3) if live.model.answers else None,
            "wrong": {k: did for k, (ok, _, did) in results.items() if not ok}}


# --- orders on a picture

def window(size=WINDOWS[0]):
    from PIL import Image, ImageDraw, ImageFont
    picture = Image.new("RGB", size, "white")
    draw, font = ImageDraw.Draw(picture), ImageFont.load_default(size=18)
    for _, label, colour, box in DRAWN:
        box = [at * to / of for at, to, of in zip(box, size * 2, WINDOWS[0] * 2)]
        draw.rounded_rectangle(box, 6, fill=colour)
        draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), label, "white", font=font, anchor="mm")
    jpeg = io.BytesIO()
    picture.save(jpeg, "JPEG", quality=85)
    return jpeg.getvalue()


def hits(text, box):
    """The answer's first command is a click inside the box."""
    command = next(filter(None, map(mind.parse, text.splitlines())), None)
    if command is None or command.name != "click" or command.place is None:
        return False
    x, y = (at * size / 1000 for at, size in zip(command.place, WINDOWS[0]))
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def pictures(model):
    right, took, wrong, orders = 0, [], {}, len(WINDOWS) * len(DRAWN)
    for size in WINDOWS:
        screen = Screen(1, "Drawing", "org.example.drawing", "Untitled", picture=window(size))
        for words, _, _, box in DRAWN:
            stay_out_of_swap()
            talk = mind.Mind()
            talk.look(screen)
            try:
                answer = model.stream(talk.ask(words))
            except Trouble as e:
                return {"pictures": [0, orders], "picture_s": None, "pictures_failed": str(e)}
            took.append(answer.total_s)
            if hits(answer.text, box):
                right += 1
            else:
                wrong[f"{words} ({size[0]}x{size[1]})"] = answer.text
    return {"pictures": [right, orders], "picture_s": round(statistics.median(took), 3), "pictures_wrong": wrong}


# --- a long conversation

def long_talk(tokens):
    """-> (the messages before the question, the rows of the newest screen)."""
    talk, n = mind.Mind(limit=10**9), 0
    while talk.size() < tokens:
        n += 1
        names = [f"Invoice {n * 1000 + i} from customer {i * 37 % 101}" for i in range(1, 80)]
        talk.look(Screen(n, "Books", "org.example.books", f"Month {n}",
                         controls=tuple(Control(i, "row", name) for i, name in enumerate(names, 1))))
        talk.ask(f"click invoice {n * 1000 + 5}")
        talk.keep(["click 5"])
    return talk, names


def long_conversation(model, tokens=LONG):
    talk, names = long_talk(tokens)
    right, answers = 0, []
    for number in (7, 23, 41, 64, 78):
        stay_out_of_swap()
        answers.append(model.stream(talk.ask(f"click {names[number - 1].split(' from')[0].lower()}")))
        right += answers[-1].text.strip().split("\n")[0] == f"click {number}"
    first, others = answers[0], answers[1:]
    return {"long": [right, len(answers)], "long_tokens": first.prompt_tokens, "long_read_s": round(first.total_s, 3),
            "long_answer_s": round(statistics.median(a.total_s for a in others), 3),
            # nothing of the session before was still there, though this conversation is kept between its own questions
            "forgets": first.reused_tokens == 0 and all(a.reused_tokens > 0 for a in others)}


# --- what is best

def score(row):
    return sum(row[k][0] for k in ("jobs", "corrections", "pictures", "long"))


def beats(row, usual, again):
    """Better than the usual values by more than those differ from themselves: as many right and faster, or clearly more
    right and hardly slower."""
    if None in (row["behind_s"], usual["behind_s"], again["behind_s"]):
        return False
    most, unrest = max(score(usual), score(again)), max(0.02, abs(usual["behind_s"] - again["behind_s"]))
    gained = min(usual["behind_s"], again["behind_s"]) - row["behind_s"]
    return score(row) >= most and gained > unrest or score(row) >= most + 2 and gained > -0.3


def winners(rows):
    """The settings worth keeping, one winner of each kind."""
    usual, again = rows["usual"], rows["usual again"]
    best = {}
    for row in rows.values():
        kind = tuple(sorted(row["settings"]))
        if not kind or not beats(row, usual, again):
            continue
        if kind not in best or (score(row), -row["behind_s"]) > (score(best[kind]), -best[kind]["behind_s"]):
            best[kind] = row
    return {k: v for row in best.values() for k, v in row["settings"].items()}


# --- a run

def report(profile):
    of = lambda pair: f"{pair[0]}/{pair[1]}"
    show = lambda v: "–" if v is None else v
    lines = [f"# {profile['model']}", "", f"{profile['date']}, {NAME} {profile['waudio']}, oMLX's engine {profile['engine']}, {profile['mac']}.", "",
             "| settings | jobs | corrections | pictures | long talk | behind the last word | an answer | reads the long talk | memory | forgets | the Mac's load |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, r in profile["rows"].items():
        note = " (the model can't: ran without)" if r["cannot_compress"] else ""
        lines.append(f"| {name}{note} | {of(r['jobs'])} | {of(r['corrections'])} | {of(r['pictures'])} | {of(r['long'])} | {show(r['behind_s'])} s "
                     f"| {show(r['answer_s'])} s | {r['long_read_s']} s | {r['memory_gb']} GB | {'yes' if r['forgets'] else 'NO'} | {r['mac_load']} |")
    lines += ["", f"The time behind the last word holds the ears' pause of {PAUSE_S} s, not the time hearing takes.", ""]
    best = profile["best"]
    lines.append("Not finished: no choice yet." if best is None else
                 "Best: the usual values." if not best else "Best: " + ", ".join(f"{k} = {v}" for k, v in best.items()) + ".")
    return "\n".join(lines) + "\n"


def engine():
    """The engine to use, set for llm.py: Waudio's own copy, else the oMLX app's."""
    root = llm.engine_dir()
    if not llm.installed(root):
        root = OMLX
    if not llm.installed(root):
        raise SystemExit(f"No engine: neither {NAME}'s copy nor the oMLX app is on this Mac.")
    os.environ["WAUDIO_LLM_ENGINE"] = str(root)  # (the data folder it would be looked for in is another one from here on)
    said = (root / "omlx" / "_version.py").read_text()
    return said.split('"')[1]


def try_out(model, cfg, settings):
    """One row. model: the one LocalLlm, whose cfg this is; loaded again only when the settings need it."""
    began, load = time.monotonic(), lambda c: {k: c.get(k) for k in NEXT_LOAD}
    before = load(cfg)
    for key in (*options.OPTIONS, "fast_reading"):
        cfg.pop(key, None)
    cfg.update(settings)
    if model.loaded and load(cfg) != before:
        model.unload()
    model.load()
    row = {"settings": settings, **drive(model, options.option(cfg, "context_tokens")), **long_conversation(model)}
    state = model.snapshot()  # with the long conversation in memory
    return {**row, **pictures(model), "memory_gb": state["memory_gb"], "cannot_compress": state["cannot_compress"],
            "mac_load": round(os.getloadavg()[0], 1), "took_s": round(time.monotonic() - began)}


def run(folder, out, say=print, make=llm.LocalLlm, version=None, skip=()):
    """The whole profile of one model -> it, also written to `out` after every row."""
    global most_swap
    most_swap = swap_mb() + SWAP_MB
    folder = Path(folder)
    name = f"{folder.parent.name}-{folder.name}"
    mac = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    profile = {"model": name, "date": datetime.date.today().isoformat(), "waudio": VERSION, "engine": version or engine(),
               "mac": f"{mac}, macOS {platform.mac_ver()[0]}", "rows": {}, "best": None}
    cfg = {"model": str(folder), "unload_after_minutes": 0}
    model = make(cfg)

    def add(what, settings):
        row = profile["rows"][what] = try_out(model, cfg, settings)
        write()
        say(f"{what}: {score(row)} right, {row['behind_s']} s behind the last word ({row['took_s']} s)")
        return row

    def write():
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.json").write_text(json.dumps(profile, ensure_ascii=False, indent=1) + "\n")
        (out / f"{name}.md").write_text(report(profile))

    try:
        for what, settings in variants(folder, skip):
            add(what, settings)
        rows = dict(profile["rows"])
        best = winners(rows)
        if best and not any(row["settings"] == best for row in rows.values()):  # each won alone: do they together?
            if not beats(add("the winners together", best), rows["usual"], rows["usual again"]):
                best = {}
        profile["best"] = best
        write()
    finally:
        model.unload()
    return profile


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("models", nargs="+", type=Path, metavar="MODEL_FOLDER")
    ap.add_argument("--run", action="store_true", help="load the models and do it (without: only says what it would do)")
    ap.add_argument("--skip", action="append", default=[], metavar="NAME", help="one tried already, by its name in the list (again for another)")
    ap.add_argument("--out", type=Path, default=OUT, help="another folder than before, or the results there are written over")
    args = ap.parse_args(argv)
    for folder in args.models:
        found = models.look(folder.expanduser())
        if found is None or found["why"]:
            raise SystemExit(f"{folder}: {found['why'] if found else 'there is no model here.'}")
        tried = variants(folder.expanduser(), args.skip)
        minutes = len(tried) * (len(JOBS) + len(FIXES)) * JOB_S / 60
        print(f"{found['name']} ({found['size_gb']} GB of memory while it runs): {len(tried)} settings, about {minutes:.0f} minutes, "
              "longer the more it thinks")
        for name, settings in tried:
            print(f"  {name}{': ' if settings else ''}{', '.join(f'{k} = {v}' for k, v in settings.items())}")
    if not args.run:
        print("Nothing was loaded. Add --run to do it.")
        return
    version = engine()
    data = Path(tempfile.mkdtemp(prefix="driver-profile-")).resolve()
    osd.data_dir = lambda: data
    for folder in args.models:
        run(folder.expanduser(), args.out.expanduser(), say=lambda line: print(line, flush=True), version=version, skip=args.skip)
    print(f"Written to {args.out.expanduser()}")


if __name__ == "__main__":
    main()
