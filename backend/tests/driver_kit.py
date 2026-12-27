"""A pretend desktop and a scripted model for mac-driver's checks. The Desk is both Eyes and Hands: a few apps with
windows, lists, fields, a Send and a Delete button; open, clicks and typing change it, every touch is recorded, and it
can lock, rename a control between look and click, or be slow. The Model answers by what it is given, piece by piece,
can be stopped and can hang. Kit puts them round a real Session and waits on events, never on the clock."""
import itertools
import logging
import threading
import time

from waudio.mac_driver import Answer, Control, Heard, Screen, Trouble, session

DEADLINE_S = 5.0


class Item:
    _ids = itertools.count(1)

    def __init__(self, role, name, value="", **flags):
        self.uid, self.role, self.name, self.value = next(Item._ids), role, name, value
        self.secure = flags.get("secure", False)
        self.focused = flags.get("focused", False)


def rows(*names):
    return [Item("row", n) for n in names]


def apps():
    """name -> [bundle id, window title, site, items]: 30 to 120 controls each, English and Chinese."""
    filler = lambda what, n: rows(*[f"{what} {i}" for i in range(1, n + 1)])
    return {
        "Notes": ["com.apple.Notes", "All Notes", "", [
            Item("button", "New Note"), Item("button", "Delete"), Item("button", "Share"), Item("field", "Search"),
            *rows("Work", "Personal", "购物清单", "會議記錄"), Item("text", "Note body"), *filler("Note", 40)]],
        "Mail": ["com.apple.mail", "Inbox", "", [
            Item("button", "Send"), Item("button", "Delete"), Item("button", "New Message"), Item("field", "To"),
            Item("field", "Subject"), Item("text", "Message body"), Item("button", ""), *filler("Message from", 60)]],
        "便笺": ["com.apple.Stickies", "便笺", "", [
            Item("button", "新建便笺"), Item("button", "删除"), Item("text", "内容"), *filler("便笺", 35)]],
        "Safari": ["com.apple.Safari", "Example", "example.org", [
            Item("field", "Address and search bar"), Item("link", "About"), Item("button", "立即购买"),
            Item("field", "Password", secure=True), Item("button", "Sender list"), *filler("Story", 80)]],
        "Finder": ["com.apple.finder", "Documents", "", [
            *rows("Terminal", "report.txt", "cleanup.command", "Trash"), *filler("File", 30)]],
        "Terminal": ["com.apple.Terminal", "zsh", "", [Item("text", "shell", focused=True)]],
        "System Settings": ["com.apple.systempreferences", "Privacy", "", [Item("checkbox", "Allow", "off")]],
        "微信": ["com.tencent.xinWeChat", "微信", "", [Item("button", "发送"), Item("field", "消息")]],
    }


class Desk:
    def __init__(self, changed):
        self.changed = changed  # a Condition: notified on every touch
        self.apps, self.front = apps(), "Notes"
        self.locked = self.secure_input = False
        self.picture_ok, self.picture = True, b"jpeg"
        self.mouse = None  # where the pointer rests
        self.looks = 0
        self.around, self.nears = None, []  # what lies around a spot (Around); the spots asked about
        self.touches, self.shows, self.releases = [], [], 0
        self.slow_s = 0.0
        self.launch_looks, self._coming = 0, None  # looks an opened app takes to come to the front
        self.called = {}  # other names an app answers to: said name -> app
        self.before_check = self.on_step = None  # hooks: on_step(what) at every operation
        self._lock = threading.RLock()

    def step(self, what):
        if self.on_step:
            self.on_step(what)
        if self.slow_s:
            time.sleep(self.slow_s)

    def items(self, app=None):
        return self.apps[app or self.front][3]

    def item(self, name, app=None):
        return next(i for i in self.items(app) if i.name == name)

    def number(self, name, app=None):
        return self.items(app).index(self.item(name, app)) + 1

    def focus(self, item):
        for other in self.items():
            other.focused = other is item

    def _control(self, look, n, item):
        return Control(n, item.role, item.name, "" if item.secure else item.value, (10.0, 30.0 * n, 200.0, 24.0),
                       secure=item.secure, focused=item.focused, key=f"{look}:{item.uid}")

    # --- eyes

    def look(self, picture=False):
        self.step("look")
        with self._lock:
            self.looks += 1
            if self._coming:
                app, left = self._coming
                self._coming = (app, left - 1)
                if left <= 0:
                    self.front, self._coming = app, None
            bundle, window, site, items = self.apps[self.front]
            return Screen(self.looks, self.front, bundle, window, site, (0.0, 0.0, 800.0, 600.0),
                          tuple(self._control(self.looks, n, i) for n, i in enumerate(items, 1)),
                          picture=self.picture if picture else None, locked=self.locked,
                          secure_input=self.secure_input, mouse=self.mouse)

    def check(self, screen, control):
        self.step("check")
        if self.before_check:
            self.before_check(control)
        with self._lock:
            if screen.id < self.looks - 1:  # as the real eyes: handles are kept for the newest two looks only
                return None
            uid = int(control.key.split(":")[1])
            for n, item in enumerate(self.items(), 1):
                if item.uid == uid and item.name == control.name:
                    return self._control(screen.id, control.n, item)
            return None

    def near(self, screen, place):
        self.step("near")
        assert screen.picture, "asked about a look without a picture"
        self.nears.append(place)
        return self.around

    def show(self, frame, label, tone, seconds=6):
        self.shows.append((frame, label, tone))
        self.ring_s = seconds

    def picture_allowed(self):
        return self.picture_ok

    # --- hands

    def app(self, name):
        said = self.called.get(name, name).casefold()
        found = next((a for a in self.apps if a.casefold() == said), None)
        if not found:
            raise Trouble(f"There is no app called {name}.")
        return found, self.apps[found][0]

    def release(self):
        with self._lock:  # waits for an event in flight, as letting go after it would
            self.releases += 1

    def do(self, command, screen, stopped):
        self.step("do")
        with self._lock:
            if stopped():
                return False
            control = screen.control(command.target) if command.target is not None else None
            app = self.front
            touch = (command.name, app, control.name if control else "", command.text or "+".join(command.keys))
            self.touches.append(touch)
            self._effect(command, control)
        with self.changed:
            self.changed.notify_all()
        return True

    def _effect(self, command, control):
        item = next((i for i in self.items() if control and i.uid == int(control.key.split(":")[1])), None)
        focused = next((i for i in self.items() if i.focused), None)
        if command.name == "open":
            self._coming = (self.app(command.text)[0], self.launch_looks)
            if not self.launch_looks:
                self.front, self._coming = self._coming[0], None
        elif command.name == "click" and item:
            if item.role in ("field", "text"):
                self.focus(item)
            elif item.name == "New Note":
                body = self.item("Note body")
                body.value = ""
                self.focus(body)
                self.items().append(Item("row", "New note"))
            elif item.name in ("Delete", "删除"):
                self.items().pop()
            else:
                item.value = "selected"
        elif command.name == "type" and focused:
            focused.value += command.text
        elif command.name == "press" and focused and command.keys == ("return",):
            focused.value += "\n"


class Model:
    """script(words line, messages) -> the answer's text, or HANG."""

    HANG = object()

    def __init__(self, script, changed):
        self.script, self.changed = script, changed
        self.loaded = self.loading = False
        self.cut = False  # its answers end at the length limit
        self.loads = threading.Event()  # cleared: load() waits for it
        self.loads.set()
        self.loading_now = threading.Event()
        self.asked, self.reads, self.stopped, self.thought = [], [], 0, []
        self.released = threading.Event()  # lets a HANG go on
        self.on_step = None

    def load(self):
        self.loading_now.set()
        assert self.loads.wait(DEADLINE_S), "the test never let the model load"
        self.loaded = True

    def unload(self):
        self.loaded = False

    def read(self, messages, stop=None):
        self.reads.append(list(messages))
        with self.changed:
            self.changed.notify_all()

    def stream(self, messages, on_text=None, stop=None, max_tokens=80, think=True):
        words = messages[-1]["content"]
        self.asked.append(list(messages))
        self.thought.append(think)
        with self.changed:
            self.changed.notify_all()
        answer = self.script(words, messages)
        if answer is self.HANG:
            deadline = time.monotonic() + DEADLINE_S
            while not (stop and stop()) and not self.released.is_set():
                assert time.monotonic() < deadline, "a hanging answer was never stopped"
                self.released.wait(0.002)
            answer = ""
        sent = ""
        for i in range(0, len(answer), 4):
            if self.on_step:
                self.on_step("piece")
            if stop and stop():
                self.stopped += 1
                return Answer(sent, stopped=True)
            sent += answer[i:i + 4]
            if on_text:
                on_text(answer[i:i + 4])
        return Answer(sent, prompt_tokens=100, reused_tokens=90, cut=self.cut)


def words_of(line):
    """The owner's words in a WORDS line, "" for a go-on."""
    return line.partition(": ")[2] if line.startswith("WORDS") else ""


def answers(table, then="done"):
    """A script: the answers for these words (a list gives one per step), `then` when a job goes on."""
    state = {"queue": []}

    def script(line, messages):
        words = words_of(line)
        if words:
            answer = table.get(words, "wait")
            state["queue"] = list(answer[1:]) if isinstance(answer, list) else []
            return answer[0] if isinstance(answer, list) else answer
        return state["queue"].pop(0) if state["queue"] else then
    return script


class Kit(logging.Handler):
    """A running Session on a Desk with a scripted Model."""

    def __init__(self, script, settings=None, allow=False, start=True, clock=time.monotonic):
        super().__init__(logging.INFO)
        session.SETTLE_GAP_S = 0.002
        self.changed = threading.Condition()
        self.desk, self.model = Desk(self.changed), Model(script, self.changed)
        self.settings = {"show_only": False, "pictures": True, **(settings or {})}
        self.tells, self.questions, self.lines = [], [], []
        self.allow = allow  # True, False, or a function of (title, text)
        self.turn = 0
        self.log = logging.getLogger("waudio")
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        self.log.addHandler(self)
        self.session = session.Session(self.model, self.desk, self.desk, self.ask, self.tell, self.settings, clock)
        self._passes, look_for_words = 0, self.session._fresh_words

        def counted():  # the worker looks for words once on every pass of its loop
            with self.changed:
                self._passes += 1
                self.changed.notify_all()
            return look_for_words()

        self.session._fresh_words = counted
        if start:
            self.session.start()
            self.wait(lambda: self.said("listening"))

    def emit(self, record):
        self.lines.append(record.getMessage())
        with self.changed:
            self.changed.notify_all()

    def ask(self, title, text):
        self.questions.append((title, text))
        return self.allow(title, text) if callable(self.allow) else self.allow

    def tell(self, state, text=""):
        self.tells.append((state, text))
        with self.changed:
            self.changed.notify_all()

    def said(self, state):
        return [text for s, text in self.tells if s == state]

    def jobs(self):
        return [line for line in self.lines if line.startswith("mac-driver turn")]

    def wait(self, what):
        with self.changed:
            assert self.changed.wait_for(what, DEADLINE_S), (self.tells[-5:], self.desk.touches, self.lines[-5:])

    def hear(self, text, done=True, turn=None, stable=None):
        if turn is None:
            self.turn += 1
            turn = self.turn
        self.session.heard(Heard(turn, text, done, text if stable is None else stable))
        return turn

    def passed(self):
        """Waits until the worker has been round its loop again: what it was going to do about the last event, it did."""
        then = self._passes
        self.wait(lambda: self._passes >= then + 2)

    def run(self, text):
        """Says a whole sentence and waits for its job to end."""
        n = len(self.jobs())
        self.hear(text)
        self.wait(lambda: len(self.jobs()) > n)

    def close(self):
        self.session.stop("test over")
        self.model.released.set()
        self.model.loads.set()
        if self.session._thread:
            self.session._thread.join(DEADLINE_S)
            assert not self.session._thread.is_alive(), "the worker did not end"
        self.log.removeHandler(self)
