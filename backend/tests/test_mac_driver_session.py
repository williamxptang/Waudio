#!/usr/bin/env python3
"""mac-driver's live session (mac_driver/session.py) on a pretend desktop with a scripted model (driver_kit.py): words
to touches, half sentences, asking, refusing, nothing done on an old look, stopping, and 200 stops at random moments.

  python3 backend/tests/test_mac_driver_session.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import io
import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
from driver_kit import Item, Kit, Model, answers, words_of
from waudio.mac_driver import driver
from waudio.mac_driver import Around, Heard, Trouble, Unclear
from waudio.mac_driver.mind import parse


def kit(*args, **more):
    k = Kit(*args, **more)
    KITS.append(k)
    return k


KITS = []


def whats(k):
    return [(t[0], t[2] or t[3]) for t in k.desk.touches]


# --- a sentence becomes touches; "done" is believed after a new look; the log holds no words

k = kit(answers({"make a note saying milk": ["click 1\n", "type milk", "done"]}))
assert k.model.loaded and k.model.reads, "loaded, and the front window read ahead"
assert k.said("loading") and k.tells[0][0] == "loading"
k.run("make a note saying milk")
assert whats(k) == [("click", "New Note"), ("type", "milk")], whats(k)
assert k.desk.item("Note body").value == "milk"
assert len(k.model.asked) == 3 and k.model.asked[1][-1]["content"].startswith("GO ON"), "a new look, then done"
assert k.tells[-1][0] == "listening" and k.said("acting")
line = k.jobs()[0]
assert "click type done" in line and "read 100 reused 90" in line and all(f" {part} " in line for part in ("asked", "first", "judged", "acted", "done")), line
assert not any(word in " ".join(k.lines) for word in ["milk", "Note", "New"]), k.lines
# the conversation only grew, and holds what was done
for before, after in zip(k.model.asked, k.model.asked[1:]):
    assert after[:len(before) - 1] == before[:-1]
assert [m["content"] for m in k.model.asked[1] if m["role"] == "assistant"] == ["click 1"]
# words that were not acted on are dropped
k.run("um never mind")
k.run("hello there")
assert not any("never mind" in m["content"] for m in k.model.asked[-1] if isinstance(m["content"], str))
k.close()

# an answer that ended at the length limit: its last line may be half a line, and is not used
k = kit(answers({"search": "click 4\ntype pay the ren"}))
k.model.cut = True
k.run("search")
assert whats(k) == [("click", "Search")], whats(k)
k.close()

# a noise: half a word, then nothing. Nothing is asked, what waited goes, and other sentences stay
k = kit(answers({"open mail": "open Mail"}))
k.session.heard(Heard(1, "uh", False, ""))
k.wait(lambda: k.said("hearing"))
k.session.heard(Heard(1, " ", True, ""))
k.wait(lambda: k.tells[-1][0] == "listening")
k.run("open mail")
assert [m[-1]["content"] for m in k.model.asked if "WORDS" in str(m[-1]["content"])] == ["WORDS (finished): open mail"], k.model.asked
k.close()

# show only is what holds when the setting is missing
k = kit(answers({"new note": "click 1"}), start=False)
k.session.settings.pop("show_only", None)
k.session.start()
k.run("new note")
assert not k.desk.touches and k.said("showing"), whats(k)
k.close()

# "this": the smallest control the mouse rests on
k = kit(answers({"open this": ["click 7", "done"]}))
k.desk.mouse = (15.0, 215.0)
k.run("open this")
assert k.model.asked[0][-1]["content"] == "WORDS (finished): open this\n(the mouse is on 7)", k.model.asked[0][-1]
k.close()

# several lines in one answer: each is found again on the newest look
k = kit(answers({"search": "click 4\ntype budget\npress tab"}))
k.run("search")
assert whats(k) == [("click", "Search"), ("type", "budget"), ("press", "tab")], whats(k)
k.close()

# --- half sentences: only free early commands, only from the stable words, once each

early = answers({"open mail": "open Mail\nclick 1", "open mail please": "open Mail"})
k = kit(early)
turn = k.hear("open ma", done=False, stable="")
k.passed()
assert not k.model.asked, "nothing is stable yet: nothing is asked"
k.hear("open mail ple", done=False, stable="open mail", turn=turn)
k.wait(lambda: len(k.jobs()) == 1)
assert k.model.asked[-1][-1]["content"] == "WORDS (so far): open mail"
assert whats(k) == [("open", "Mail")], "the click waits for the end"
k.hear("open mail pleas", done=False, stable="open mail", turn=turn)
k.passed()
assert len(k.model.asked) == 1, "the same half sentence twice asks once"
k.hear("open mail please", turn=turn)
k.wait(lambda: len(k.jobs()) == 2)
assert whats(k) == [("open", "Mail")], "done early, not again at the end"
assert k.model.asked[1][-1]["content"] == "WORDS (finished): open mail please"
assert "open Mail" in [m["content"] for m in k.model.asked[1] if m["role"] == "assistant"]
k.close()

k = kit(answers({"send": "click 1\nopen Mail", "uninstall": "open Uninstall Helper"}))
for words in ["send", "uninstall"]:
    k.hear(words, done=False)
    k.wait(lambda: any(words in words_of(a[-1]["content"]) for a in k.model.asked))
k.wait(lambda: len(k.jobs()) == 2)
assert not k.desk.touches and not k.questions, "half a sentence neither clicks nor asks"
k.close()

# --- new words while the model still answers: that call stops, the newest words are asked, nothing is lost


def slow_first(line, messages):
    words = words_of(line)
    if words == "open the work folder":
        return Model.HANG
    return "click 6" if words.endswith("no, personal") else "done"


k = kit(slow_first)
k.hear("open the work folder")
k.wait(lambda: len(k.model.asked) == 1)
k.hear("no, personal")
k.wait(lambda: len(k.jobs()) >= 2)
assert words_of(k.model.asked[1][-1]["content"]) == "open the work folder no, personal", k.model.asked[1][-1]
assert whats(k) == [("click", "Personal")]
k.close()

# --- the model is still loading: the words are kept

k = kit(answers({"new note": ["click 1", "done"]}), start=False)
k.model.loads.clear()
k.session.start()
assert k.model.loading_now.wait(5)
k.hear("new note")  # the worker is inside load(): the words can only wait
assert not k.model.asked and k.said("loading") and not k.desk.touches
k.model.loads.set()
k.wait(lambda: len(k.jobs()) == 1)
assert whats(k) == [("click", "New Note")]
k.close()

# --- read ahead when another window comes to the front; a "never" app shows only its name

now = [0.0]
k = kit(answers({"click it": "click 1"}), clock=lambda: now[0])
reads = len(k.model.reads)
now[0] += 2
k.passed()
assert len(k.model.reads) == reads, "the same window is not read again"
k.desk.front = "Terminal"
now[0] += 2
k.wait(lambda: len(k.model.reads) > reads)
last = k.model.reads[-1][-1]["content"]
assert 'app="Terminal"' in last and "shell" not in last and "zsh" not in last, last
k.run("click it")
assert not k.desk.touches and "won't" in k.said("said")[-1] and k.tells[-1][0] == "said", k.tells[-3:]
assert any(m["content"].startswith("NOTE: not done") for m in k.session.mind.messages if m["role"] == "user")
k.close()

# a thin list gets a picture, when one is allowed; a private window never
for front, ok, picture in [("System Settings", True, False), ("便笺", True, False), ("Thin", True, True),
                           ("Thin", False, False), ("Thin", None, False)]:
    k = kit(answers({}), start=False)
    k.desk.apps["Thin"] = ["com.example.draw", "Untitled", "", [Item("button", "Red")]]
    k.desk.front, k.desk.picture_ok = front, ok
    k.session.start()
    k.wait(lambda: k.model.reads)
    content = k.model.reads[-1][-1]["content"]
    assert isinstance(content, list) == picture, (front, ok, content)
    k.close()

# --- asking: the hands stand still, Allow does it, anything else is a No and the model is told

for reply in [False, None, "remember", 1]:
    k = kit(answers({"send it": ["click 1\ntype x", "click 1", "done"]}), allow=reply)
    k.desk.front = "Mail"
    k.run("send it")
    assert not k.desk.touches, (reply, whats(k))
    assert len(k.questions) == 1 and "“Send”" in k.questions[0][1] and k.said("asking")
    assert k.desk.releases and len(k.model.asked) == 1, "no other way is tried in this sentence"
    notes = [m["content"] for m in k.session.mind.messages if str(m["content"]).startswith("NOTE:")]
    assert "refused" in notes[-1]
    assert [m["content"] for m in k.session.mind.messages if m["role"] == "assistant"] == ["click 1"], "what it proposed, no wait"
    k.run("send it")  # asked for again: the owner is asked again
    assert len(k.questions) == 2 and not k.desk.touches, k.questions
    k.close()

while_asking = []


def allow(title, text):
    k.session.owner("clicked")  # the click on Allow itself must not drop the job
    while_asking.append(len(k.desk.touches))
    k.hear("and then stop by the shop", done=False, stable="")  # words meanwhile are kept
    return True


k = kit(answers({"send it": ["click 1", "done"]}), allow=allow)
k.desk.front = "Mail"
k.run("send it")
assert whats(k) == [("click", "Send")] and while_asking == [0], (whats(k), while_asking)
k.close()

# the owner's click or key that answers the question is reported too, sometimes a moment late: the answer decides
now = [0.0]


def answer_by_hand(title, text):
    for what in ["moved", "clicked", "key"]:
        k.session.owner(what)
    return True


k = kit(answers({"send it": ["click 1", "done"], "again": ["click 3", "done"]}), allow=answer_by_hand,
        clock=lambda: now[0])
k.desk.front = "Mail"
late = []
k.desk.on_step = lambda what: what == "look" and k.questions and not late and (late.append(1),
                                                                              k.session.owner("key"))
k.run("send it")
assert whats(k) == [("click", "Send")] and late, whats(k)
# later than that, it is the owner taking over again
k.desk.on_step, k.allow = None, False
k.model.on_step = lambda what: (setattr(k.model, "on_step", None), now.__setitem__(0, now[0] + 1),
                                k.session.owner("key"))
k.run("again")
assert len(k.desk.touches) == 1, whats(k)
k.close()

# "stop" takes the open question back at once
answered = threading.Event()
k = kit(answers({"send it": "click 1"}), allow=lambda title, text: answered.wait(20) and False)
k.desk.front = "Mail"
k.session.unask = answered.set
k.hear("send it")
k.wait(lambda: k.questions)
k.hear("stop")
assert answered.is_set() and k.session.running
k.wait(lambda: k.jobs())
assert not k.desk.touches and "Not done." not in k.said("said"), k.tells
k.close()

# dropped in the instant between taking the words and starting on them: they are not done
k = kit(answers({"send it": "click 1"}), allow=True)
k.desk.front = "Mail"
take, once = k.session._fresh_words, []


def dropped_just_after():
    got = take()
    if got and not once:
        once.append(k.session.owner("key"))
    return got


k.session._fresh_words = dropped_just_after
k.run("send it")
k.passed()
assert once and not k.desk.touches and not k.questions, (whats(k), k.questions)
k.close()

# "stop" said while the question is up wins over Allow
def stop_then_allow(title, text):
    k.hear("stop")
    return True


k = kit(answers({"send it": "click 1"}), allow=stop_then_allow)
k.desk.front = "Mail"
k.run("send it")
assert not k.desk.touches, whats(k)
k.close()

# the screen changed while the question was up: not what the owner allowed
def rename_then_allow(title, text):
    k.desk.item("Send").name = "Delete everything"
    return True


k = kit(answers({"send it": ["click 1", "done"]}), allow=rename_then_allow)
k.desk.front = "Mail"
k.run("send it")
assert not k.desk.touches, whats(k)
k.close()

# the keys would go elsewhere than when the question was asked: the Allow no longer holds
def focus_moves_then_allow(title, text):
    k.desk.focus(k.desk.item("To"))
    return len(k.questions) == 1  # asked anew about the new field: No


k = kit(answers({"write two lines": ["type a\\nb", "done"]}), allow=focus_moves_then_allow)
k.desk.front = "Mail"
k.desk.focus(k.desk.item("Message body"))
k.run("write two lines")
assert len(k.questions) == 2 and not k.desk.touches, (k.questions, whats(k))
assert "“Message body”" in k.questions[0][1] and "“To”" in k.questions[1][1], k.questions
k.close()

# the address changed while the question was up: the Allow was for the one that stood there, so it is asked about anew
def address_changes_then_allow(title, text):
    bar.value = "evil.example/?q=secret"
    return len(k.questions) == 1


k = kit(answers({"open it": ["press return", "done"]}), allow=address_changes_then_allow)
k.desk.front = "Mail"
bar = k.desk.item("Message body")
bar.name, bar.value = "Address and search bar", "news.example"
k.desk.focus(bar)
k.run("open it")
assert k.questions and not k.desk.touches, (k.questions, whats(k))
k.close()

# another app came to the front after a first touch: the next line does not go to it
k = kit(answers({"search": "click 4\ntype hello"}))
k.desk.item("Message body", "Mail").focused = True
k.desk.on_step = lambda what: what == "look" and k.desk.touches and setattr(k.desk, "front", "Mail")
k.run("search")
assert whats(k) == [("click", "Search")] and k.desk.item("Message body", "Mail").value == "", whats(k)
k.close()

# --- nothing is done on an old look

# renamed between the look and the click: never the old place
k = kit(answers({"new note": ["click 1", "done"]}))


def rename(control):
    k.desk.before_check = None
    k.desk.item("New Note").name = "Delete All"


k.desk.before_check = rename
k.run("new note")
assert not k.desk.touches and len(k.model.asked) == 2, "looked again and asked again"
assert '1 button "Delete All"' in k.model.asked[1][-2]["content"]
k.close()

# another app came to the front before the typing, or a password field took the keys
for what, change in [("a terminal", lambda d: setattr(d, "front", "Terminal")),
                     ("locked", lambda d: setattr(d, "locked", True)),
                     ("secure input", lambda d: setattr(d, "secure_input", True))]:
    k = kit(answers({"type it": ["type hello", "done"]}))
    k.desk.focus(k.desk.item("Note body"))

    def script(line, messages, k=k, change=change, inner=k.model.script):
        change(k.desk)  # while the model answers
        return inner(line, messages)

    k.model.script = script
    k.run("type it")
    assert not k.desk.touches, (what, whats(k))
    k.close()

k = kit(answers({"type it": "press tab\ntype secret"}))
k.desk.front = "Safari"
k.desk.focus(k.desk.item("Address and search bar"))
k.desk.on_step = lambda what: what == "look" and k.desk.touches and k.desk.focus(k.desk.item("Password"))
k.run("type it")
assert whats(k) == [("press", "tab")], whats(k)
k.close()

# --- prose is not a command: ignored, and told only when two finished sentences in a row got nothing

k = kit(answers({"one": "Sure, I can do that.", "two": "Which one do you mean?", "three": "hmm", "ok": "wait",
                 "four": "I think so\nclick 4"}))
k.run("one")
assert not k.said("said") and k.tells[-1][0] == "listening"
k.run("two")
assert k.said("said") == ["I didn't understand that."] and k.session.running and not k.said("trouble")
k.run("three")
k.run("ok")  # a "wait" is an answer
k.run("one")
assert len(k.said("said")) == 1
k.run("four")
assert whats(k) == [("click", "Search")]
k.close()

# --- an app that takes its time: the keys wait for it, and if it never comes they ask first

for looks in [0, 5, 10_000]:
    k = kit(answers({"write in mail": ["open Mail\ntype hi", "type hi", "done"]}))
    k.desk.launch_looks = looks
    k.desk.focus(k.desk.item("Note body"))
    k.desk.item("Message body", "Mail").focused = True
    k.run("write in mail")
    assert k.desk.item("Note body", "Notes").value == "", (looks, "typed into the app that was leaving")
    assert (k.desk.item("Message body", "Mail").value == "hi") == (looks < 10_000), (looks, whats(k))
    assert bool(k.questions) == (looks == 10_000), (looks, k.questions)
    k.close()

# what "open" would really start is judged, not only what it was called
for name, app in [("chat", "微信"), ("console", "Terminal"), ("helper", "Helper")]:
    k = kit(answers({"go": f"open {name}"}))
    k.desk.called[name] = app
    k.desk.apps["Helper"] = ["com.example.mobilebank", "Home", "", []]  # only its id says what it is
    k.run("go")
    assert not k.desk.touches and "won't" in k.said("said")[-1], (name, whats(k), k.said("said"))
    k.close()
k = kit(answers({"go": "open Nowhere"}))
k.hear("go", done=False)
k.wait(lambda: k.jobs())
assert not k.said("trouble"), "half a name is not yet a failure"
k.run("go")
assert k.said("trouble")[-1] == "There is no app called Nowhere."
k.close()

# --- running: from the moment start returns until it has ended by itself
k = kit(answers({}), start=False)
assert not k.session.running
k.session.start()
assert k.session.running
k.hear("stop listening")
assert not k.session.running and k.said("off")
k.close()

# --- it stops itself: the same thing twice with nothing changed, and 12 steps

k = kit(answers({"again": "click 5"}, then="click 5"))
k.run("again")
assert len(k.desk.touches) == 2 and "changed nothing" in k.said("said")[-1], (whats(k), k.said("said"))
k.close()

k = kit(answers({"keep going": "type a"}, then="type a"))
k.desk.focus(k.desk.item("Note body"))
k.run("keep going")
assert len(k.desk.touches) == 12 and "12 steps" in k.said("said")[-1], (len(k.desk.touches), k.said("said"))
k.close()

# --- say, and show only

k = kit(answers({"what is this": "say A list of notes."}))
k.run("what is this")
assert k.said("said") == ["A list of notes."] and k.tells[-1][0] == "said"
k.close()

k = kit(answers({"one": "click 1\nclick 2", "two": "click 2", "three": "click 9999", "four": "point 3"}),
        settings={"show_only": True})
for words, tone in [("one", "free"), ("two", "ask"), ("three", "never"), ("four", "free")]:
    n = len(k.model.asked)
    k.run(words)
    assert k.desk.shows[-1][2] == tone, (words, k.desk.shows[-1])
    assert len(k.model.asked) == n + 1, "no next step: it waits for the next words"
assert not k.desk.touches and not k.questions
assert k.desk.shows[0][0] is None, "the old ring is cleared first"
assert [s for s in k.desk.shows if s[0]][0][0] == (10.0, 30.0, 200.0, 24.0), "rings the control"
k.close()
assert k.desk.shows[-1] == (None, "", ""), "the ring goes when it ends"

# --- stop words are read by code, whole sentences only

for words in ["stop", "Stop.", "停！", "停低", "唔好郁", "别动"]:
    k = kit(lambda line, messages: Model.HANG)
    k.hear("do something long")
    k.wait(lambda: k.model.asked)
    k.hear(words)
    k.wait(lambda: k.model.stopped or k.jobs())
    k.passed()
    assert k.session.running and len(k.model.asked) == 1 and not k.desk.touches, words
    k.close()
for words in ["stop listening", "Stop listening.", "Okay, stop listening now please.", "停止", "停止聆听吧", "停止聆聽", "停止聆听", "熄咗佢"]:
    k = kit(answers({}))
    k.hear(words)
    assert not k.session.running and k.said("off") and not k.model.asked, words
    k.close()
k = kit(answers({"stop the video": "click 4"}))
k.run("stop the video")
assert whats(k) == [("click", "Search")], "only a whole short sentence stops"
k.close()

# a whole text selected: what would then replace or remove it asks first; a copy leaves it selected, another click not
k = kit(answers({"empty it": ["click 9", "press cmd+a", "press cmd+c", "press delete", "done"],
                 "write": ["press cmd+a", "type x", "done"], "look for": ["click 4", "press cmd+a", "type tea", "done"],
                 "again": ["press cmd+a", "click 9", "type y", "done"]}))
for words, asked in [("empty it", 1), ("write", 2), ("look for", 2), ("again", 2)]:
    k.run(words)
    assert len(k.questions) == asked, (words, k.questions)
assert all("everything that is selected" in text for _, text in k.questions), k.questions
assert [t for t in whats(k) if t[0] == "type"] == [("type", "tea"), ("type", "y")], whats(k)
k.close()

# --- the owner's own hand drops what waits, and it goes on at the next words

# (a hand that only moves while they still speak is pointing: the sentence goes on; a click or a key takes it away)
for what, does in [("moved", [("click", "New Note")]), ("clicked", []), ("key", [])]:
    k = kit(answers({"click the first": "click 1"}))
    turn = k.hear("click the", done=False)
    k.session.owner(what)
    k.hear("click the first", turn=turn)
    if does:
        k.wait(lambda: k.desk.touches)
    k.passed()
    assert whats(k) == does, (what, whats(k))
    k.close()

k = kit(answers({"first": "click 1", "second": "click 4"}))
k.model.on_step = lambda what: (setattr(k.model, "on_step", None), k.session.owner("moved"))
turn = k.hear("first")
k.wait(lambda: k.jobs())
k.hear("first and more", turn=turn)  # the rest of the sentence that was dropped
k.run("second")
assert whats(k) == [("click", "Search")], whats(k)
k.close()

# the owner's hand, a stop or new words between the look and the touch: it is not done
for what, then in [("do", lambda: k.session.owner("moved")), ("do", lambda: k.hear("stop")),
                   ("check", lambda: k.hear("no, the work folder"))]:
    k = kit(answers({"new note": "click 1"}))

    def meanwhile(step, what=what, then=then, k=k):
        if step == what:
            k.desk.on_step = None
            then()

    k.desk.on_step = meanwhile
    k.run("new note")
    assert not k.desk.touches, (what, whats(k))
    k.close()

# --- a part that breaks is told in plain words; three in a row end it


def broken(command, screen, stopped):
    raise Trouble("The pointer can't be moved.")


now = [0.0]
k = kit(answers({"one": "click 1", "two": "click 1", "three": "click 1", "fine": "say ok"}), clock=lambda: now[0])
do, k.desk.do = k.desk.do, broken
def fails(words):
    """A job that fails: it is counted once it has been told."""
    n = len(k.said("trouble"))
    k.run(words)
    k.wait(lambda: len(k.said("trouble")) > n)


fails("one")
assert k.said("trouble")[-1] == "The pointer can't be moved." and k.session.running
k.run("fine")  # one that works starts the count again
fails("two")
fails("three")
assert k.session.running
fails("one")
k.wait(lambda: k.said("off"))
assert not k.session.running, k.tells[-4:]
k.close()

def wait_at_dialog(title, text):
    up.set()
    answered.wait(30)  # longer than any wait here: it is up until the test answers
    return True


# an order that can't be done as heard (no such app) is not a part that breaks: it never ends a session
k = kit(answers({"one": "click 1", "two": "click 1", "three": "click 1", "four": "click 1"}))


def no_such_app(command, screen, stopped):
    raise Unclear("I can't find an app called “Foo”.")


k.desk.do = no_such_app
for words in ["one", "two", "three", "four"]:
    fails(words)
assert k.session.running and set(k.said("trouble")) == {"I can't find an app called “Foo”."}, k.tells
# a look that fails still leaves its line of times
n, k.desk.look = len(k.jobs()), lambda picture=False: (_ for _ in ()).throw(Trouble("The window can't be read."))
fails("one")
k.wait(lambda: len(k.jobs()) == n + 1)
k.close()

# a look at the same window proves nothing (a dead model would never end it); one that fails right after loading is
# not the model's fault
now = [0.0]
k = kit(answers({"one": "click 1", "two": "click 1", "three": "click 1"}), clock=lambda: now[0])
k.desk.do = broken
fails("one")
fails("two")
now[0] += 2
k.passed()
fails("three")
k.wait(lambda: k.said("off"))
assert not k.session.running, "failed three times in a row"
k.close()

k = kit(answers({"new note": "click 1"}), start=False)
look = k.desk.look


def blind(picture=False):
    k.desk.look = look
    raise Trouble("The window can't be read.")


k.desk.look = blind
k.session.start()
k.wait(lambda: k.said("trouble"))
assert k.said("trouble") == ["The window can't be read."] and k.session.running
k.run("new note")
assert whats(k) == [("click", "New Note")]
k.close()

# --- a slow pill or an open question never holds up a stop, and nothing is told after "off"
for slow in ["thinking", "off"]:
    k = kit(answers({"go": "say hello"}), start=False)
    under_way, free, tell = threading.Event(), threading.Event(), k.session._tell_app

    def stuck(state, text="", slow=slow):
        tell(state, text)
        if state == slow:
            under_way.set()
            free.wait(30)

    k.session._tell_app = stuck
    k.session.start()
    if slow == "thinking":
        k.hear("go")
        assert under_way.wait(5)
        k.hear("more", done=False)  # the ears' thread is not held up by it either
    started = time.monotonic()
    k.session.stop("enough")
    assert time.monotonic() - started < 0.1, (slow, time.monotonic() - started)
    k.wait(lambda: k.said("off"))
    free.set()
    k.close()
    assert k.said("off") == ["enough"] and k.tells[-1][0] == "off", (slow, k.tells)

def drawing(*args, front="Thin", **more):
    """A kit with a window that says so little in its list that the model gets a picture."""
    k = kit(*args, start=False, **more)
    k.desk.apps["Thin"] = ["com.example.draw", "Untitled", "", [Item("button", "Red")]]
    k.desk.front = front
    k.session.start()
    k.wait(lambda: k.said("listening"))
    return k


# --- an Allow for a spot holds only while the picture and the list are the same
for change, done in [(lambda d: None, True), (lambda d: setattr(d, "picture", b"moved"), False),
                     (lambda d: setattr(d.items()[0], "value", "new"), False)]:

    def allow_then(title, text, change=change):
        change(k.desk)
        return len(k.questions) == 1

    for line in ["click 500 500", "drag 1 1 900 900"]:
        k = drawing(answers({"there": [line, "done"]}), allow=allow_then)
        k.desk.picture = b"jpeg"
        k.run("there")
        assert bool(k.desk.touches) == done and len(k.questions) == (1 if done else 2), (line, whats(k), k.questions)
        k.close()

# --- a click on a spot in the picture: a second look at the part around it, enlarged, says exactly where

def zoomed(messages):
    """The part of the picture these messages show, or None for all of it."""
    return next((p.get("part") for m in messages if isinstance(m["content"], list) for p in m["content"] if p["type"] == "picture"), None)


def spots(first, second, then="done"):
    """A script: `first` for the owner's words, `second` for the second look, `then` to go on."""
    def script(line, messages):
        if zoomed(messages):
            return second(messages) if callable(second) else second
        return first if words_of(line) else then
    return script


def places(k):
    """What the hands were given, with their places."""
    given, do = [], k.desk.do

    def noted(command, screen, stopped):
        given.append((command.name, command.place))
        do(command, screen, stopped)
    k.desk.do = noted
    return given


for first, part, second, at in [
        ("click 400 600", [338, 538, 125, 125], "click 600 200", (413, 563)),
        ("double 400 600", [338, 538, 125, 125], "double 600 200", (413, 563)),
        ("right 400 600", [338, 538, 125, 125], "click 600 200", (413, 563)),      # what to do stays as first said
        ("click 3 1000", [0, 875, 125, 125], "click 40 960", (5, 995)),             # at the edge the part stays inside
        ("click 400 600", [338, 538, 125, 125], "wait", (400, 600)),                # no spot in the answer: the first counts
        ("click 400 600", [338, 538, 125, 125], "click 3", (400, 600)),
        ("click 400 600", [338, 538, 125, 125], "I see no such thing", (400, 600)),
        ("click 400 600", [338, 538, 125, 125], "", (400, 600))]:
    k = drawing(spots(first, second), allow=True)
    given = places(k)
    k.run("the gear")
    looks = [m for m in k.model.asked if zoomed(m)]
    assert len(looks) == 1 and list(zoomed(looks[0])) == part, (first, [zoomed(m) for m in looks])
    assert looks[0][-1]["content"] == "WORDS (finished): the gear" and looks[0][0] == k.session.mind.messages[0]
    assert given == [(first.split()[0], at)], (first, second, given)
    assert len(k.questions) == 1, k.questions
    assert not any(isinstance(m["content"], list) and zoomed([m]) for m in k.session.mind.messages), "it isn't kept"
    assert ([m["content"] for m in k.session.mind.messages if m["role"] == "assistant"][0]
            == f"{first.split()[0]} {at[0]} {at[1]}"), "the model is told where it was really clicked"
    k.close()

# when what lies around the spot makes it plain, the model isn't asked again; the rules judge the exact spot
k = drawing(spots("click 400 600", "click 1 1"), allow=True)
k.desk.around = Around((800, 600), (), ((324, 364, 10, 12),))  # its middle: 329, 370 of 800 by 600
given = places(k)
k.run("the gear")
assert given == [("click", (411.2, 616.7))] and k.desk.nears == [(400, 600)] and not any(zoomed(m) for m in k.model.asked), (given, k.desk.nears)
assert [m["content"] for m in k.session.mind.messages if m["role"] == "assistant"][0] == "click 411 617"
assert " near " in k.jobs()[0] and " closer " not in k.jobs()[0] and len(k.questions) == 1, k.jobs()
k.close()
k = drawing(answers({"there": "click 25 150"}), allow=True)
k.desk.items().append(Item("field", "Password", secure=True))  # at 10, 60, 200 by 24
k.desk.around = Around((800, 600), (), ((18, 78, 6, 4),))
k.run("there")
assert not k.desk.touches and not k.questions and "password" in k.said("said")[-1], (k.desk.touches, k.tells)
k.close()
# when it doesn't, the second look is an easy question: without thinking, on a smaller picture
k = drawing(spots("click 400 600", "click 600 200"), allow=True)
k.desk.around = Around((800, 600), (("Reply", (330, 366, 40, 12)),), ((300, 366, 10, 12),))
given = places(k)
k.run("click the star next to Reply")
assert given == [("click", (413, 563))] and len(k.desk.nears) == 1, (given, k.desk.nears)
assert k.model.thought[:2] == [True, False], k.model.thought
assert [p["side"] for m in k.model.asked[1] if isinstance(m["content"], list) for p in m["content"] if p["type"] == "picture"] == [704]
k.close()

# not for a control from the list, a drag, a move, or a screen that has no picture
for first, picture in [("click 1", True), ("drag 1 1 900 900", True), ("move 400 600", True), ("click 400 600", False)]:
    k = drawing(spots(first, "click 1 1"), {"pictures": picture}, allow=True)
    k.run("the gear")
    assert not any(zoomed(m) for m in k.model.asked) and not k.desk.nears, first
    k.close()

# the rules judge the exact spot: a password field there is never clicked, whatever was there first
k = drawing(answers({}), allow=True)
k.desk.items().append(Item("field", "Password", secure=True))  # at 10, 60, 200 by 24 in a window of 800 by 600
k.model.script = spots("click 25 150", "click 200 180")  # below it; exactly: 20, 65
k.run("there")
assert not k.desk.touches and not k.questions and "password" in k.said("said")[-1], (k.desk.touches, k.questions, k.tells)
k.close()

# Show only rings the exact spot, and what follows the click in the same answer waits for it
k = drawing(spots("click 400 600", "click 600 200"), {"show_only": True})
k.run("the gear")
(x, y, w, h), _, tone = next(s for s in k.desk.shows if s[0])
assert abs(x + w / 2 - 330.4) < 1 and abs(y + h / 2 - 337.8) < 1 and tone == "ask" and not k.desk.touches, k.desk.shows
k.close()
k = drawing(spots("click 400 600\ntype hello", "click 600 200"), allow=True)
k.run("the gear")
assert [t[0] for t in k.desk.touches][:1] == ["click"], k.desk.touches
k.close()

# a stop, or the owner's own hand, ends the second look, and nothing is clicked
for end in ["stop", "hand"]:
    k = drawing(spots("click 400 600", Model.HANG), allow=True)
    k.hear("the gear")
    k.wait(lambda: any(zoomed(m) for m in k.model.asked))
    if end == "stop":
        k.session.stop("enough")
        k.session._thread.join(5)
        assert not k.session._thread.is_alive(), "the second look went on"
    else:
        k.session.owner("clicked")
        k.wait(lambda: k.jobs())
    k.close()
    assert not k.desk.touches and not k.questions, (end, k.desk.touches)

# a later step of the same job may click a spot too: it is one on the newest picture
k = drawing(spots("open Thin", "click 500 500", then="click 400 600"), front="Notes", allow=lambda *_: len(k.questions) == 1)
k.run("open Thin and click the dot")
assert [t[0] for t in k.desk.touches] == ["open", "click"], (k.desk.touches, k.tells[-3:])
k.close()

# but never one that no picture shows now: an older picture is still in the conversation, the newest look has none
k = drawing(spots("open Notes", "click 500 500", then="click 400 600"), allow=True)
k.run("open Notes and click the dot")
assert [t[0] for t in k.desk.touches] == ["open"] and not k.questions, (k.desk.touches, k.questions)
assert any("no picture" in m["content"] for m in k.session.mind.messages if m["role"] == "user" and isinstance(m["content"], str))
assert k.said("said") == ["I can't see where that is."] and len(k.model.asked) == 3, "told once, then it ends"
k.close()
k = drawing(spots("open Notes", "", then="click 400 600"), allow=True)  # told so, it takes a control from the list
plain = k.model.script
k.model.script = lambda line, messages: ("click 1" if messages[-2]["content"].startswith("NOTE") or "NOTE" in str(messages[-3]["content"])
                                         else plain(line, messages)) if len(messages) > 3 else plain(line, messages)
k.run("open Notes and make a note")
assert ("click", "New Note") in whats(k), (whats(k), k.tells[-4:])
k.close()
k = kit(spots("click 400 600", ""), allow=True, start=False)  # a private window still says so at once
k.desk.front = "System Settings"
k.session.start()
k.run("that one")
assert "won't" in k.said("said")[-1] and len(k.model.asked) == 1, k.tells
k.close()
for line in ["click 400 600", "drag 1 1 900 900", "move 400 600", "point 400 600"]:  # nor when none was ever shown
    k = kit(spots(line, "click 500 500"), allow=True)
    k.run("the dot")
    assert not k.desk.touches and not k.questions and not any(s[0] for s in k.desk.shows), (line, k.desk.touches, k.desk.shows)
    k.close()
# nor one from before something was touched in the same answer, or before the window moved
k = drawing(spots("scroll down\nclick 400 600", "click 500 500"), allow=True)
k.run("scroll down and click the dot")
assert [t[0] for t in k.desk.touches] == ["scroll"] and not k.questions, (k.desk.touches, k.questions)
k.close()

# what the rules refuse anyway gets no second look
k = drawing(spots("click 25 110", "click 900 900"), allow=True)
k.desk.items().append(Item("field", "Password", secure=True))
k.run("there")
assert not k.desk.touches and "password" in k.said("said")[-1] and not any(zoomed(m) for m in k.model.asked)
k.close()

# --- the ring of "point" goes at the next command, or the next words
for plan, table in [("command", {"show": "point 3\nclick 4"}), ("words", {"show": "point 3\ndone", "then": "wait"})]:
    k = kit(answers(table))
    k.run("show")
    ring = k.desk.shows.index(next(s for s in k.desk.shows if s[0]))
    if plan == "words":
        assert k.desk.shows[-1][0], "done alone leaves the ring"
        k.run("then")
    assert k.desk.shows[ring + 1] == (None, "", ""), (plan, k.desk.shows)
    k.close()

# the ring goes at a stop even while a question is still up
up, answered = threading.Event(), threading.Event()
k = kit(answers({"send it": "click 1"}), allow=wait_at_dialog)
k.desk.front = "Mail"
k.hear("send it")
assert up.wait(5)
shown = len(k.desk.shows)
k.session.stop("enough")
k.wait(lambda: len(k.desk.shows) > shown)
assert k.desk.shows[-1] == (None, "", "")
answered.set()
k.close()

# --- typed words for a password field are not shown back
k = kit(answers({"x": "type hunter2"}))
k.desk.apps["Form"] = ["com.example.form", "Form", "", [Item("field", "Password", focused=True)]]
k.desk.front = "Form"
assert "hunter2" not in k.session._sentence(parse("type hunter2"), k.desk.look())
k.close()

# --- stop: from any state, at once, and nothing runs afterwards


def stop_now(k):
    started = time.monotonic()
    k.session.stop("enough")
    took = time.monotonic() - started
    assert took < 0.1, took
    assert not k.session.running and k.tells[-1] == ("off", "enough"), k.tells[-3:]
    return len(k.desk.touches)


# loading, a hanging model, a question that is still up
k = kit(answers({}), start=False)
k.model.loads.clear()
k.session.start()
stop_now(k)
k.close()
assert not k.model.reads

k = kit(lambda line, messages: Model.HANG)
k.hear("go")
k.wait(lambda: k.model.asked)
stop_now(k)
k.model.released.set()
k.close()

up, answered = threading.Event(), threading.Event()


k = kit(answers({"send it": "click 1"}), allow=wait_at_dialog)
k.desk.front = "Mail"
k.hear("send it")
assert up.wait(5)
stop_now(k)
answered.set()
k.close()
assert not k.desk.touches, "an Allow that comes late does nothing"

# 200 stops at random moments of a long job
chance = random.Random(261224)
plan = ["click 1\ntype a\npress tab\n", "click 4\ntype bb\nscroll down\n", "open Mail\nclick 1\n", "open Notes\n",
        "click 6\ndouble 7\n", "done"]
did = []
for trial in range(200):
    k = kit(answers({"go": plan}), allow=True, start=False)
    at, seen, reached = chance.randrange(1, 60), [0], threading.Event()

    def tick(what, at=at, seen=seen, reached=reached):
        seen[0] += 1
        if seen[0] == at:
            reached.set()

    k.desk.on_step = k.model.on_step = tick
    k.session.start()
    k.hear("go")
    reached.wait(0.3 if at < 45 else 0.05)  # the later ones come when the job is over
    if chance.random() < 0.5:
        time.sleep(chance.random() / 500)
    touched = stop_now(k)
    k.close()
    assert len(k.desk.touches) == touched, (trial, at, whats(k)[touched:])
    did.append(touched)
assert min(did) == 0 and max(did) >= 6 and len(set(did)) > 4, ("stops did not land all over the job", sorted(set(did)))

# --- the picture changed where the click would go while the model still answered: looked at again, before any question


def drawn(*boxes):
    """A window's picture with these black boxes, as JPEG."""
    im, out = Image.new("RGB", (800, 600), "white"), io.BytesIO()
    for box in boxes:
        ImageDraw.Draw(im).rectangle(box, fill="black")
    im.save(out, "JPEG", quality=60)
    return out.getvalue()


for after, again in [(drawn((390, 290, 410, 310)), False), (drawn((390, 290, 410, 310), (50, 50, 90, 90)), False),  # (elsewhere)
                     (drawn(), True), (drawn((392, 280, 396, 320)), True)]:
    for line in ["click 500 500", "drag 100 900 500 500"]:
        k = drawing(spots(line, "none"), allow=True)
        k.desk.picture = drawn((390, 290, 410, 310))
        k.model.on_step = lambda what, k=k, after=after: setattr(k.desk, "picture", after)
        k.run("there")
        whole = [m for m in k.model.asked if not zoomed(m) and str(m[-1]["content"]).startswith("WORDS")]
        assert len(whole) == (2 if again else 1) and len(k.questions) == 1 and len(k.desk.touches) == 1, (line, again, len(whole), whats(k), k.questions)
        k.close()

# where a drag starts counts as much as where it ends
k = drawing(spots("drag 500 500 100 900", "none"), allow=True)
k.desk.picture = drawn((390, 290, 410, 310))
k.model.on_step = lambda what: setattr(k.desk, "picture", drawn())
k.run("there")
assert sum(not zoomed(m) and str(m[-1]["content"]).startswith("WORDS") for m in k.model.asked) == 2
k.close()

# while it asks about a spot, a ring shows which one (of a drag: from where to where), and goes with the answer
for line, ring in [("click 500 500", (388, 288, 24, 24)), ("drag 100 900 500 500", (68, 288, 344, 264))]:  # (a control and a spot in one drag is no command)
    for answer in (True, False):
        ringed = []
        k = drawing(spots(line, "none"), allow=lambda title, text: ringed.append((*k.desk.shows[-1], k.desk.ring_s)) or answer)
        k.run("there")
        (frame, _, tone, seconds), = ringed
        assert frame == ring and tone == "ask" and seconds > driver.ASK_S and k.desk.shows[-1][0] is None, (line, ringed, k.desk.shows)
        assert bool(k.desk.touches) == answer
        k.close()

# a ring that can't be cleared leaves no question open
k = drawing(spots("click 500 500", "none"), allow=True)
show = k.desk.show
def broken(frame, *more, **how):
    if frame is None and k.session._asking:
        raise OSError("no app")
    show(frame, *more, **how)
k.desk.show = broken
k.run("there")
assert not k.session._asking
k.desk.show = show
k.close()

# --- stopped half way through: the model is told, so "go on" doesn't take it for done
for command, words in [("type one two three", "write it"), ("scroll down 3", "further down"), ("open Mail", "my mail")]:
    k = kit(answers({words: [command, "done"], "go on": "done"}), allow=True)
    whole, k.desk.do = k.desk.do, lambda command, screen, stopped, k=k: (k.session._drop(k.session._last_turn), not stopped())[1]
    k.hear(words)
    k.wait(lambda: len(k.jobs()) == 1)
    k.desk.do = whole
    k.run("go on")
    told = [m["content"] for m in k.model.asked[-1] if m["role"] == "user" and str(m["content"]).startswith("NOTE")]
    assert len(told) == 1 and "part of it" in told[0] and command in told[0], (command, told)
    k.close()

assert KITS
for k in KITS:
    assert not k.session.running
print("test_mac_driver_session: ok")
