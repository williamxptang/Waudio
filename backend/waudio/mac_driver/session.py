"""The live session: what is heard and what is on the screen go to the model, its command lines are judged and done,
and anything can be stopped. One worker thread; heard(), owner() and stop() only leave a note and wake it, so they
return at once. A Session runs once: start it, stop it, make a new one.

Nothing is touched on an old look: right before a command the window is looked at again and the control checked."""
import logging
import re
import threading
import time
from dataclasses import replace

from . import TOUCHES, Trouble, Unclear, Verdict, aim, mind, rules

log = logging.getLogger("waudio")

STEPS = 12            # looks in one job before it is given up
GLANCE_S = 1.0        # how often the front window is looked at while nobody speaks
SETTLE_S = 0.4        # how long a changed screen may take to stand still
SETTLE_GAP_S = 0.05
OPEN_S = 3.0          # how long an app that was asked for may take to come to the front
UNSURE_S = 10.0       # if it didn't: keys ask first for this long, as they would go to the app still there
RING_S = 35           # the ring round a spot outlasts the question about it (driver.py's ASK_S)
AFTER_ASK_S = 0.3     # the owner's click on Allow may be reported a moment late
OFF_WAIT_S = 0.03     # how long "off" waits for a message to the pill that is under way
STOP_S = 0.06         # how long stop() waits for "off" to be told
THIN = 8              # a list shorter than this gets a picture too
FAILURES = 3          # in a row: the session ends
CHANGING = ("click", "double", "right", "drag", "scroll", "type", "press", "open")

# A whole sentence that is one of these stops, without the model.
STOP = {"stop", "stop it", "stop that", "stop now", "please stop", "stop please", "停", "停低", "停下", "停手",
        "停一下", "停啊", "停啦", "停喇", "唔好郁", "咪郁", "咪住", "别动", "別動", "不要动", "不要動"}
STOP_LISTENING = {"stop listening", "please stop listening", "停止", "停止聆听", "停止聆聽", "停止监听", "停止監聽", "停止收听",
                  "停止收聽", "别听了", "別聽了", "不要听了", "不要聽了", "唔好听", "唔好聽", "唔使听", "唔使聽", "熄咗佢", "熄左佢",
                  "熄咗佢啦", "熄佢", "关掉它", "關掉它"}


AROUND = re.compile(r"^((ok|okay|hey|please|now) )+|( (please|now|thanks|thank you))+$")  # said around a stop


def said_whole(text):
    """A sentence as the stop lists write it: no punctuation, no space between Chinese characters."""
    words = rules.plain(text)[0]
    return words if words.isascii() else words.replace(" ", "")


def says(text, orders):
    """The whole sentence is one of these orders, politely or not."""
    words = said_whole(text)
    return words in orders or (AROUND.sub("", words) if words.isascii() else words.rstrip("吧啦喇呀啊了")) in orders


def same(a, b):
    """The same control seen in two looks."""
    return ((a.role, a.name, a.also, a.secure) == (b.role, b.name, b.also, b.secure) and (a.role in ("field", "text") or a.value == b.value)
            and all(abs(x - y) <= 2 for x, y in zip(a.frame, b.frame)))


def picture_of(screen):
    """What can be seen to have changed."""
    return (screen.bundle, screen.window, screen.site,
            tuple((c.role, c.name, c.value, c.enabled, c.focused, c.frame) for c in screen.controls))


class _Job:
    """One sentence being worked on, over as many steps as it takes."""

    def __init__(self, words, done, turns, cut, heard_at):
        self.words, self.done, self.turns, self.cut, self.heard_at = words, done, turns, cut, heard_at
        self.screen = self.latest = None  # what the model was shown; the newest look
        self.acted = False                # something was touched at all
        self.stale_picture = False        # something was touched since the model saw the picture
        self.unseen = False               # it named a spot though no picture was shown
        self.last = None                  # (command, the screen before it)
        self.times, self.names, self.tokens = {}, [], (0, 0)
        self.understood = False           # an answer held a command


class _Step:
    """One answer of the model."""

    def __init__(self):
        self.lines, self.note = [], ""
        self.over = self.stale = self.acted = self.end = False
        self.error = None


class Session:
    unask = staticmethod(lambda: None)  # takes the open question back

    def __init__(self, llm, eyes, hands, ask, tell, settings, clock=time.monotonic, limit=mind.LIMIT):
        self.llm, self.eyes, self.hands, self.settings, self.clock = llm, eyes, hands, settings, clock
        self._ask_owner, self._tell_app = ask, tell
        self.mind = mind.Mind(limit)
        self._lock, self._saying = threading.Lock(), threading.RLock()
        self._off, self._wake = threading.Event(), threading.Event()
        self._thread = None
        self._pending = {}        # turn -> (Heard, when it came): words not yet answered
        self._last_turn = self._ignored = -1
        self._cut = 0             # counts up when everything waiting is dropped
        self._asking, self._deaf_until = False, 0.0
        self._asked = None        # the words asked last
        self._selected = False   # the last thing done selected a whole text
        self._early = set()       # (turn, command) done before its sentence ended
        self._front, self._glanced = None, 0.0
        self._failures = 0
        self._unclear = 0         # finished sentences in a row that got no command back
        self._unsure = None       # (the app still in front, the one asked for, until when)
        self._ringed = False      # "point" left a ring

    # --- what others call; each returns at once

    @property
    def running(self):
        return self._thread is not None and not self._off.is_set()

    def start(self):
        if self._thread is None and not self._off.is_set():
            self._thread = threading.Thread(target=self._run, name="mac-driver", daemon=True)
            self._thread.start()

    def heard(self, heard):
        if self._off.is_set():
            return
        if heard.done and not heard.text.strip():  # a noise after all: its half words go, and nothing is asked
            with self._lock:
                self._pending.pop(heard.turn, None)
                quiet = not self._pending
            if quiet and not self._asking:
                self._tell("listening")
        elif heard.done and says(heard.text, STOP_LISTENING):
            self.stop("you said to stop listening")
        elif says(heard.text, STOP):
            self._drop(heard.turn if heard.done else self._ignored)
            self._tell("listening", "Stopped.", wait=STOP_S)
        else:
            with self._lock:
                if heard.turn > self._ignored:
                    self._pending[heard.turn] = (heard, self.clock())
                    self._last_turn = max(self._last_turn, heard.turn)
            if not heard.done and not self._asking:
                self._tell("hearing", heard.text, wait=0)
            self._wake.set()

    def owner(self, what):
        """The owner's own key or mouse: what waits is dropped, and it goes on at the next words."""
        if self._off.is_set() or self._asking or self.clock() < self._deaf_until:
            return  # while the question is up, the hands are still and the owner's click is the answer
        with self._lock:
            newest = self._pending.get(self._last_turn)
            # a hand that only moves while they speak ("click … this"): the sentence goes on, unless some of it was done
            speaking = (what == "moved" and newest and not newest[0].done
                        and all(turn != self._last_turn for turn, _ in list(self._early)))
        self._drop(self._last_turn - 1 if speaking else self._last_turn)
        self._tell("listening", "", wait=0)

    def stop(self, why=""):
        with self._lock:
            if self._off.is_set():
                return
            self._off.set()
            self._pending.clear()
        self._wake.set()
        self._release()
        # On their own threads: a slow pill must not hold up a stop, and the worker may be waiting at a question.
        threading.Thread(target=self._unring, daemon=True).start()
        last = threading.Thread(target=self._say_off, args=(why,), daemon=True)
        last.start()
        last.join(STOP_S)

    # --- inside

    def _say_off(self, why):
        """The last message. Every other one is checked against _off while _saying is held, so none starts after it."""
        held = self._saying.acquire(timeout=OFF_WAIT_S)
        try:
            self._tell_app("off", why)
        finally:
            if held:
                self._saying.release()

    def _unring(self):
        try:
            self.eyes.show(None, "", "")
        except Exception as e:
            log.warning(f"mac-driver: show failed ({type(e).__name__})")


    def _drop(self, ignore):
        with self._lock:
            self._cut += 1
            self._pending.clear()
            self._ignored = max(self._ignored, ignore)
        if self._asking:
            self.unask()  # nobody waits for that answer any more
        self._release()
        self._wake.set()

    def _release(self):
        try:
            self.hands.release()
        except Exception as e:
            log.warning(f"mac-driver: release failed ({type(e).__name__})")

    def _tell(self, state, text="", wait=-1):
        """wait: how long to wait for a message under way (the callers that must return at once drop theirs)."""
        if self._saying.acquire(timeout=wait):
            try:
                if not self._off.is_set():
                    self._tell_app(state, text)
            finally:
                self._saying.release()

    def _words(self):
        """What to ask next: (words, done, the turns in it, heard at), or None."""
        with self._lock:
            waiting = [self._pending[t] for t in sorted(self._pending)]
        if not waiting:
            return None
        ended = [h for h, _ in waiting if h.done]
        newest = waiting[-1][0]
        if not newest.done and newest.stable.strip():  # half a sentence: only what two passes agree on
            turns = [h.turn for h in ended] + [newest.turn]
            return " ".join([h.text for h in ended] + [newest.stable.strip()]), False, turns, waiting[-1][1]
        if not ended:
            return None
        at = next(a for h, a in reversed(waiting) if h.done)
        return " ".join(h.text for h in ended), True, [h.turn for h in ended], at

    def _fresh_words(self):
        """The words, when they haven't been asked yet."""
        got = self._words()
        return got if got and got[:2] + (got[2][-1],) != self._asked else None

    def _newer(self, job):
        """True when this job's answer is out of date."""
        if self._off.is_set() or self._cut != job.cut:
            return True
        now = self._words()
        if now is None or now[:2] == (job.words, job.done):
            return False
        # half a sentence that only grew: let the answer finish, then ask with the rest
        return job.done or now[1] or not now[0].startswith(job.words)

    def _forget(self, turns):
        with self._lock:
            for turn in turns:
                if turn in self._pending and self._pending[turn][0].done:
                    del self._pending[turn]

    def _run(self):
        try:
            self._tell("loading")
            self.llm.load()
            if self._off.is_set():
                return
            try:
                self._glance()
                self._tell("listening")
            except Exception as e:  # not the model: the session goes on
                self._failed(e)
            while not self._off.is_set():
                self._wake.wait(SETTLE_GAP_S)
                self._wake.clear()
                if self._off.is_set():
                    break
                try:
                    cut = self._cut  # before the words: what is dropped from here on is out of date
                    got = self._fresh_words()
                    if got:
                        self._asked = got[:2] + (got[2][-1],)
                        job = _Job(got[0], got[1], got[2], cut, got[3])
                        with self._lock:
                            newest = self._pending.get(got[2][-1])
                        if newest and newest[0].said_at:
                            job.times["spoken"] = newest[0].said_at  # (before it was heard: the ears' part)
                        self._job(job)
                    elif self.clock() - self._glanced >= GLANCE_S:
                        self._glance()
                except Exception as e:
                    self._failed(e)
        except Exception as e:  # loading: without the model there is no session
            why = str(e) if isinstance(e, Trouble) else "The language model could not start."
            log.warning(f"mac-driver: start failed ({type(e).__name__})")
            self._tell("trouble", why)
            self.stop(why)
        finally:
            self._unring()  # one that was drawn while stopping

    def _failed(self, error):
        """A part broke: say so, and end after several in a row. The words that led there are dropped."""
        log.warning(f"mac-driver: {type(error).__name__}")
        with self._lock:
            self._pending.clear()
        self._release()
        self._failures += not isinstance(error, Unclear)
        why = str(error) if isinstance(error, Trouble) else "Something went wrong."
        self._tell("trouble", why)
        if self._failures >= FAILURES:
            self.stop(why)

    # --- looking

    def _see(self):
        """A look for the model: added to the conversation, with a picture when the list says little."""
        screen = self.eyes.look()
        hidden = rules.private(screen, self.settings)
        if (not hidden and not screen.trouble and len(screen.controls) < THIN and self.settings.get("pictures", True)
                and self.eyes.picture_allowed() is True):
            screen = self.eyes.look(picture=True)
            hidden = rules.private(screen, self.settings)
        if hidden:
            screen = replace(screen, picture=None)
        self.mind.look(screen, hidden)
        self._front = (screen.bundle, screen.window, screen.site)
        return screen

    def _glance(self):
        """While it is quiet: when another window came to the front, read it ahead."""
        self._glanced = self.clock()
        screen = self.eyes.look()
        if screen.trouble:
            return
        if (screen.bundle, screen.window, screen.site) == self._front:
            return
        self._see()
        cut = self._cut
        self.llm.read(self.mind.messages,
                      stop=lambda: self._off.is_set() or self._cut != cut or self._fresh_words() is not None)
        self._failures = 0

    def _settle(self):
        """Waits for the screen to stand still."""
        before, deadline = self.eyes.look(), self.clock() + SETTLE_S
        for _ in range(int(SETTLE_S / SETTLE_GAP_S)):
            if self.clock() >= deadline or self._off.wait(SETTLE_GAP_S):
                break
            now = self.eyes.look()
            still, before = picture_of(now) == picture_of(before), now
            if still:
                break
        return before

    def _target(self, name):
        """(name, bundle id) of the app that "open" would start, when the hands can tell; else (name, "")."""
        app = getattr(self.hands, "app", None)
        return app(name) if app else (name, "")

    def _arrive(self, screen, name, bundle, cut):
        """Waits for an app that was asked for: a key sent before it is in front would go to the one before."""
        self._unsure = None
        there = screen.bundle == bundle if bundle else rules.compact(name) == rules.compact(screen.app)
        deadline = self.clock() + OPEN_S
        for _ in range(int(OPEN_S / SETTLE_GAP_S)):
            if there:
                break
            front = self.eyes.look().bundle
            there = front == bundle if bundle else front != screen.bundle
            if not there and (self.clock() >= deadline or self._off.wait(SETTLE_GAP_S) or self._cut != cut):
                break
        if not there:
            self._unsure = (screen.bundle, mind.clean(name), self.clock() + UNSURE_S)
        return self._settle()

    def _judge(self, command, screen, done):
        """The rules, and what only the session knows: which app "open" means, and one that hasn't arrived."""
        verdict = rules.judge(command, screen, done, self.settings)
        if command.name == "open" and verdict.kind != "never":
            try:
                name, bundle = self._target(command.text)
            except Trouble:
                if not done:  # half a name may fit nothing yet
                    return Verdict("later")
                raise
            why = bundle and rules.never_app(bundle, name, self.settings)
            if why:
                return Verdict("never", why)
            other = rules.judge(replace(command, text=name), screen, done, self.settings)
            if other.kind != "free":
                return other
        if verdict.kind == "free" and command.name in ("type", "press") and self._unsure:
            bundle, name, until = self._unsure
            if screen.bundle == bundle and self.clock() < until:
                return Verdict("ask" if done else "later", f"{name} may not be in front yet")
        if verdict.kind == "free" and self._selected and rules.replaces_all(command, screen):
            return Verdict("ask" if done else "later", "it replaces everything that is selected")
        return verdict

    # --- one sentence

    def _job(self, job):
        if job.done:
            self._tell("thinking", job.words)
        quiet = True  # nothing was said that the pill should keep showing
        try:
            if self.settings.get("show_only", True) or self._ringed:
                self._ringed = False
                self.eyes.show(None, "", "")
            job.screen = job.latest = self._see()
            if job.screen.trouble:
                raise Trouble(job.screen.trouble)
            messages = self._question(job)
            for turn in range(STEPS):
                step = self._answer(job, messages)
                if step.lines or step.note:
                    self.mind.keep(step.lines, step.note)
                quiet = quiet and not step.end
                if job.done and (step.acted or step.note or (step.lines and not self._newer(job))):
                    self._forget(job.turns)  # it is part of the conversation now
                if step.error:
                    raise step.error
                if not job.done or self._off.is_set() or self._cut != job.cut:
                    break
                if step.end or not (step.acted or step.stale) or self._newer_words(job):
                    break
                if turn == STEPS - 1:
                    self._tell("said", f"I stopped after {STEPS} steps.")
                    quiet = False
                    break
                if step.acted:
                    self._settle()
                job.screen = job.latest = self._see()
                job.stale_picture = False
                messages = self.mind.ask() if job.acted else self._question(job)
            self._failures = 0
            if job.done and not self._newer_words(job):
                self._forget(job.turns)  # answered, whatever came of it
                if self._cut == job.cut and not self._off.is_set():
                    self._unclear = 0 if job.understood else self._unclear + 1
                    if self._unclear >= 2:
                        self._tell("said", "I didn't understand that.")
                        self._unclear, quiet = 0, False
        finally:
            self._log(job)
        if quiet and job.done and not self.settings.get("show_only", True):
            self._tell("listening")

    def _question(self, job):
        on = job.screen.under_mouse()
        return self.mind.ask(job.words, job.done, on and on.n)

    def _newer_words(self, job):
        now = self._words()
        return now is not None and now[:2] != (job.words, job.done)

    def _log(self, job):
        """Times, counts and command names; never words or anything from the screen."""
        since = lambda at: f"{(at - job.heard_at) * 1000:.0f}"
        times = " ".join(f"{k} {since(v)}" for k, v in job.times.items())
        log.info(f"mac-driver turn {job.turns[-1]} ({'whole' if job.done else 'half'}), ms after heard: {times} "
                 f"done {since(self.clock())}; read {job.tokens[0]} reused {job.tokens[1]}; {' '.join(job.names)}")

    def _answer(self, job, messages):
        """One call: its lines are used as soon as each is complete."""
        step, text, held = _Step(), [""], []
        job.times.setdefault("asked", self.clock())  # (the look was done)

        def use(line, exact=False):
            """exact: no answer is running any more, so a spot in the picture can get its second look."""
            if not exact and (held or self._inexact(job, mind.parse(line))):
                held.append(line)  # and what comes after it, in order
                return
            try:
                self._line(job, step, line)
            except Exception as e:  # kept: the model's part may swallow it
                step.error, step.over = e, True

        def on_text(new):
            text[0] += new
            while "\n" in text[0] and not step.over:
                line, text[0] = text[0].split("\n", 1)
                use(line)

        answer = self.llm.stream(messages, on_text=on_text, stop=lambda: step.over or self._newer(job))
        job.tokens = (answer.prompt_tokens, answer.reused_tokens)
        if not (step.over or answer.stopped or answer.cut):  # (cut: half a line is never used)
            use(text[0])  # the last line ends without a line break
        for line in held:
            if step.over:
                break
            use(line, exact=True)
        return step

    def _inexact(self, job, command):
        """A click on a spot in the picture, still as the first look gave it."""
        return bool(command and job.done and command.name in mind.CLOSER and command.place is not None
                    and job.screen.picture and not job.stale_picture)

    def _exact(self, job, command):
        """The same click exactly on its target: where what lies around the spot makes that plain, else where a second,
        enlarged look finds it; as it was when that gives no spot."""
        place = aim.sure(job.words, command.place, self.eyes.near(job.screen, command.place))
        job.times.setdefault("near", self.clock())
        if place:
            return replace(command, place=place)
        messages, part = mind.closer(job.screen, command.place, job.words)
        answer = self.llm.stream(messages, stop=lambda: self._newer(job), think=False)
        job.times.setdefault("closer", self.clock())
        place = None if answer.stopped or answer.cut else mind.closer_place(answer.text, part)
        return replace(command, place=place) if place else command

    def _line(self, job, step, line):
        command = mind.parse(line)
        if command is None:
            return
        if self._newer(job):
            step.over = True
            return
        job.times.setdefault("first", self.clock())
        if self._ringed and command.name not in ("wait", "done"):  # those two only end the answer
            self._ringed = False
            self.eyes.show(None, "", "")
        if command.name in ("wait", "done"):
            job.understood = True
            step.over = True
            job.names.append(command.name)
            return
        job.understood = True
        line = line.strip().removeprefix("- ").strip("`")
        verdict = self._judge(command, job.screen, job.done)
        if (command.place is not None or command.to_place is not None) and verdict.kind != "never":
            if not job.screen.picture:  # a spot on an older picture, or on none
                step.over = True
                if job.done:
                    self._unseen(job, step, line)
                return
            if self._inexact(job, command):
                exact = self._exact(job, command)
                if self._newer(job):  # stopped, or other words came meanwhile
                    step.over = True
                    return
                if exact != command:  # the conversation holds the spot that is really used
                    command, line = exact, f"{exact.name} {exact.place[0]:.0f} {exact.place[1]:.0f}"
                    verdict = self._judge(command, job.screen, job.done)
        job.times.setdefault("judged", self.clock())
        if verdict.kind == "later":
            step.over = True
            return
        if command.name == "say":
            self._tell("said", command.text)
            job.names.append(command.name)
            step.lines.append(line)
            step.end = True
            return
        key = (job.turns[-1], command)
        if key in self._early:  # done while the sentence was still going: once is enough
            if job.done:
                self._early.discard(key)
                step.lines.append(line)
                job.acted = job.stale_picture = step.acted = True  # look again: the sentence may ask for more than that
            return
        job.names.append(command.name)
        if self.settings.get("show_only", True):
            self._show(command, job.screen, verdict.kind)
            step.lines.append(line)
            step.note = "show only is on: it was ringed, not done"
            step.over = True
        elif verdict.kind == "never":
            self._refuse(step, line, verdict.why)
        elif command.name == "point":
            self._show(command, job.screen, "free")
            self._ringed = True
            step.lines.append(line)
        elif command.name in TOUCHES:
            self._act(job, step, command, line)

    def _unseen(self, job, step, line):
        """A spot when no picture is shown: the model is told, once, and may answer again."""
        step.lines.append(line)
        step.note = f"not done, no picture is shown now, so only a control's number will do: {line}"
        step.stale, step.end = True, job.unseen
        if job.unseen:
            self._tell("said", "I can't see where that is.")
        job.unseen = True

    def _refuse(self, step, line, why):
        self._tell("said", f"I won't do that: {why}.")
        step.lines.append(line)  # the model sees what it asked for, not a "wait" it never said
        step.note = f"not done, the rules never allow it ({why}): {line}"
        step.over = step.end = True

    def _show(self, command, screen, tone):
        label = self._ring(command, screen, tone)
        self._tell("showing", label)

    def _ring(self, command, screen, tone, **how):
        def frame_of(n, place):
            if place is not None:
                x, y, w, h = screen.frame
                return x + w * place[0] / 1000 - 12, y + h * place[1] / 1000 - 12, 24, 24
            control = screen.control(n) if n is not None else None
            return control.frame if control else None

        frame, end = frame_of(command.target, command.place), frame_of(command.to, command.to_place)
        if frame and end and (command.place or command.to_place):  # a drag with a spot: from where to where
            x, y = min(frame[0], end[0]), min(frame[1], end[1])
            frame = (x, y, max(frame[0] + frame[2], end[0] + end[2]) - x, max(frame[1] + frame[3], end[1] + end[3]) - y)
        label = self._sentence(command, screen)
        self.eyes.show(frame, label, tone, **how)
        return label

    def _sentence(self, command, screen):
        """A command in plain words, for the owner."""
        def name(n, place):
            if place is not None:
                return "a spot in the picture"
            control = screen.control(n)
            label = mind.clean(control.name).replace("“", "'").replace("”", "'") if control else ""
            return f"“{label}”" if label else "a control without a name"

        app = mind.clean(screen.app) or "the front app"
        verbs = {"click": "Click", "double": "Double-click", "right": "Right-click", "move": "Point at",
                 "point": "Point at"}
        if command.name in verbs:
            return f"{verbs[command.name]} {name(command.target, command.place)} in {app}"
        if command.name == "drag":
            return f"Drag {name(command.target, command.place)} onto {name(command.to, command.to_place)} in {app}"
        if command.name == "type":
            if any(c.focused and rules.secret(c) for c in screen.controls):
                return f"Type into a password field in {app}"
            text = mind.clean(command.text.replace("\n", " ⏎ "), 100_000)
            more = f" … and {len(text) - 200} more characters" if len(text) > 200 else ""
            focus = next((mind.clean(c.name) for c in screen.controls if c.focused and c.name), "")
            field = f"“{focus}” in " if focus else ""
            return f"Type “{text[:200]}”{more} into {field}{app}"
        if command.name == "press":
            return f"Press {'+'.join(command.keys)} in {app}"
        if command.name == "open":
            return f"Open “{mind.clean(command.text)}”"
        return f"Scroll {command.text} in {app}"

    def _ready(self, job, command):
        """Looks again right before a touch. -> (the screen now, the command in its numbers), or None when what the
        model saw is no longer there."""
        front = self.eyes.look()
        before, job.latest = job.latest, front
        if command.name == "open":
            return front, command
        if front.trouble or front.bundle != job.screen.bundle:
            return None
        if not job.acted and (front.window, front.site, front.frame) != (job.screen.window, job.screen.site,
                                                                         job.screen.frame):
            return None
        if command.place is not None or command.to_place is not None:
            # a place is only good for the picture seen
            if job.stale_picture or front.frame != job.screen.frame or picture_of(front) != picture_of(before):
                return None
        found, checked = {}, {}
        for field in ("target", "to"):
            n = getattr(command, field)
            if n is None:
                continue
            seen = job.screen.control(n)
            here = next((c for c in front.controls if seen and same(c, seen)), None)
            now = here and self.eyes.check(front, here)
            if now is None or not same(replace(now, frame=seen.frame), seen):
                return None
            found[field], checked[here.n] = here.n, replace(now, n=here.n, focused=here.focused)
        controls = tuple(checked.get(c.n, c) for c in front.controls)
        return replace(front, controls=controls), replace(command, **found)

    def _act(self, job, step, command, line):
        allowed = None
        while True:
            ready = self._ready(job, command)
            if self._off.is_set() or self._cut != job.cut:
                step.over = True
                return
            if ready is None:
                step.stale = step.over = True
                return
            screen, now = ready
            verdict = self._judge(now, screen, job.done)
            if verdict.kind == "never":
                self._refuse(step, line, verdict.why)
                return
            if verdict.kind == "later":
                step.over = True
                return
            focus = next(((c.role, c.name) for c in screen.controls if c.focused), None)
            state = (screen.bundle, screen.window, screen.site, focus, rules.address_typed(screen), self._spot(now))
            if allowed is not None:
                if state != allowed:  # not what the owner was asked about
                    step.stale = step.over = True
                    return
                break
            if verdict.kind == "free":
                break
            if state[-1] and not self._as_seen(job, now, state[-1][1]):  # other than what the model chose from
                step.stale = step.over = True
                return
            if not self._ask(now, screen, verdict.why):
                if not (self._off.is_set() or self._cut != job.cut):
                    self._tell("said", "Not done.")
                    step.lines.append(line)
                    step.note = f"the owner refused {line} this time. Asked for again: answer it again, they decide."
                    step.end = True
                step.over = True
                return
            allowed = state
            self._settle()  # the question is gone, the app is in front again
            job.latest = self.eyes.look()
        before = (command, picture_of(screen))
        if job.last == before:
            self._tell("said", "That changed nothing, so I stopped.")
            step.lines.append(line)
            step.note = f"it changed nothing, so it was not done again: {line}"
            step.over = step.end = True
            return
        job.last = before
        if self._off.is_set() or self._cut != job.cut or (allowed is None and self._newer(job)):
            step.over = True
            return
        self._tell("acting", self._sentence(now, screen))
        try:
            bundle = self._target(now.text)[1] if now.name == "open" else ""
            whole = self.hands.do(now, screen, lambda: self._off.is_set() or self._cut != job.cut)
        except Exception as e:
            step.note = f"it failed: {line}"
            step.lines.append(line)
            step.error, step.over = e, True
            return
        job.times.setdefault("acted", self.clock())
        self._selected = rules.selects_all(now) or (self._selected and now.name == "press" and now.keys == ("cmd", "c"))
        step.lines.append(line)
        if whole is False:  # the conversation must not hold it as done
            step.note = f"stopped by the owner, perhaps with part of it done, so look before going on with it: {line}"
            step.over = True
            return
        job.acted = job.stale_picture = True
        step.acted = step.acted or command.name in CHANGING
        if not job.done:
            self._early.add((job.turns[-1], command))
        if command.name == "open":
            job.latest = self._arrive(screen, command.text, bundle, job.cut)
        elif command.name in CHANGING:
            job.latest = self._settle()
        # another app may be coming to the front: the next line is for the model to decide on a new look
        step.over = step.over or (command.name in ("open", "double") or command.keys == ("cmd", "tab")
                                  or screen.bundle.casefold().startswith(rules.LAUNCHERS))

    def _spot(self, command):
        """For a click or drag by place: the picture and the list, which an Allow holds for only while they last."""
        if command.place is None and command.to_place is None:
            return None
        shot = self.eyes.look(picture=bool(self.settings.get("pictures", True)) and self.eyes.picture_allowed() is True)
        return picture_of(shot), shot.picture

    def _as_seen(self, job, command, picture):
        """Where this click or drag goes, the picture still shows what the model saw."""
        return all(aim.unchanged(job.screen.picture, picture, place) for place in (command.place, command.to_place) if place is not None)

    def _ask(self, command, screen, why):
        """The owner's Allow. The hands stand still while the question is up; anything but True is a No."""
        question = f"{self._sentence(command, screen)}?\n({why})"
        self._release()
        spot = command.place is not None or command.to_place is not None  # it has no name to ask by: a ring shows which one
        try:
            if spot:
                self._ring(command, screen, "ask", seconds=RING_S)
            self._tell("asking", question)
            self._asking = True
            yes = self._ask_owner("mac-driver asks", question) is True
        finally:
            self._deaf_until = self.clock() + AFTER_ASK_S
            self._asking = False
            if spot:
                self._unring()
        return yes and not self._off.is_set()
