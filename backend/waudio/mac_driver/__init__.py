"""mac-driver: talk, and a language model on this Mac drives the pointer and the keyboard. Switched on once, the
microphone stays open; what the owner says steers the front app until it is switched off. (No hyphen in a folder name.)

    ears.py    microphone -> the words so far, about every 0.25 s            Heard
    eyes.py    the front window -> its controls, numbered, and a picture     Screen, Control   (the host's MacDriver.swift)
    aim.py     a rough spot in the picture -> the exact one, when it is plain
    mind.py    the running conversation, the instructions, command lines     Command
    llm.py     the local language model as the app sees it (Settings -> Model -> LLM -> This Mac)   Answer
    qwen4.py   its worker process: oMLX's engine, on oMLX's own Python, no network, nothing on disk
    rules.py   what may run: free, ask, never (code, never the prompt)       Verdict
    words.py   what risky buttons say in fourteen more languages
    hands.py   the pointer and the keyboard
    session.py ears + eyes + mind + rules + hands, and stopping
    driver.py  the app's side: switch, shortcut, pill, other sounds, settings

What is below is all these parts share. Each part takes the others as arguments, so every one runs in a test against
stand-ins, without the microphone, the screen, a model or a permission.

Rules for all parts: words, screen text and pictures are never logged and never written to disk; log times, counts and
command names only. Nothing asks macOS for a permission except the owner's click in Settings. A stop never waits for the
model: stopped() is looked at before every event the hands send (typing: every 20 characters).
"""
from dataclasses import dataclass, field

COMMANDS = ("click", "double", "right", "move", "point", "drag", "scroll", "type", "press", "open", "say", "wait", "done")
EARLY = ("open", "scroll", "move", "point")  # may run before the sentence has ended; the others wait for its end
TOUCHES = ("click", "double", "right", "move", "drag", "scroll", "type", "press", "open")  # does something on the Mac


@dataclass(frozen=True)
class Heard:
    """What the ears heard: the words of one sentence so far. A sentence's `turn` stays the same until done."""
    turn: int            # the sentence, counting up
    text: str            # its words so far (all of them, each time)
    done: bool           # the sentence has ended (a pause, or the owner stopped talking)
    stable: str = ""     # the start of text that two passes in a row agree on
    said_at: float = 0.0  # time.monotonic() at which its newest word had been spoken


@dataclass(frozen=True)
class Control:
    """One thing on the screen that can be used."""
    n: int               # its number in this look, from 1
    role: str            # a plain word: button, field, text, link, row, checkbox, radio, tab, menu, menu item, slider, image, other
    name: str            # its label, one line, at most 400 characters ("" = it has none)
    value: str = ""      # a field's text (at most 400 characters), "on" / "off"; always "" for a password field
    frame: tuple = (0.0, 0.0, 0.0, 0.0)  # x, y, width, height: points on the screen, from its top left
    enabled: bool = True
    secure: bool = False  # a password field
    also: str = ""       # what it says of itself besides its name (the rules read it; the model doesn't)
    focused: bool = False
    key: str = ""        # the eyes' own handle for check(): nobody else reads it


@dataclass(frozen=True)
class Screen:
    """One look at the front window."""
    id: int              # counting up
    app: str = ""        # the app's name
    bundle: str = ""     # its bundle id ("com.apple.Notes")
    window: str = ""     # the window's title
    site: str = ""       # in a browser: the page's host name ("" = none, or it can't be told)
    frame: tuple = (0.0, 0.0, 0.0, 0.0)  # the window, in screen points
    controls: tuple = ()
    more: bool = False   # there are more controls than the list holds
    picture: bytes | None = field(default=None, repr=False)  # the window as JPEG, only when asked for
    locked: bool = False       # the screen is locked
    secure_input: bool = False  # an app holds the keyboard for a password
    trouble: str = ""    # why nothing could be read, in words for the owner ("" = fine)
    mouse: tuple | None = None  # where the pointer rests: x, y on the screen

    def control(self, n):
        return next((c for c in self.controls if c.n == n), None)

    def under_mouse(self):
        """The control the pointer rests on (of several, the smallest), or None."""
        if self.mouse is None:
            return None
        mx, my = self.mouse
        on = [c for c in self.controls if c.frame[0] <= mx < c.frame[0] + c.frame[2] and c.frame[1] <= my < c.frame[1] + c.frame[3]]
        return min(on, key=lambda c: c.frame[2] * c.frame[3], default=None)


@dataclass(frozen=True)
class Around:
    """What lies around a spot in a picture. Boxes: left, top, width, height in the picture's own pixels."""
    size: tuple          # the whole picture's width and height
    text: tuple = ()     # (what is written there or what the control there is called, its box)
    shapes: tuple = ()   # outlines without a name


@dataclass(frozen=True)
class Command:
    """One line from the model. A target is a control's number, or a place in the picture (0-1000 across and down; after a
    second look it needn't be whole)."""
    name: str                   # one of COMMANDS
    target: int | None = None   # click 14
    place: tuple | None = None  # click 512 300
    to: int | None = None       # drag 3 9
    to_place: tuple | None = None
    text: str = ""              # type / say: the text; open: the app's name; scroll: up, down, left or right
    keys: tuple = ()            # press cmd+shift+n -> ("cmd", "shift", "n")
    amount: int = 1             # scroll: how many steps of three lines


@dataclass(frozen=True)
class Verdict:
    kind: str       # "free" (do it), "ask" (the owner's Allow first), "never", "later" (only once the sentence has ended)
    why: str = ""   # for the owner, in plain words ("it sends a message")


@dataclass(frozen=True)
class Answer:
    text: str
    stopped: bool = False      # cut short by stop()
    first_s: float | None = None  # time to its first word
    total_s: float = 0.0
    prompt_tokens: int = 0
    reused_tokens: int = 0     # of them, already read before
    cut: bool = False          # ended at max_tokens: its last line may be half a line


class Trouble(RuntimeError):
    """Something the owner should be told, in words for them."""


class Unclear(Trouble):
    """An order that can't be done as it was said or heard (no such app, two that match). Nothing is broken."""


# What each part offers. (Plain classes: a stand-in only has to have the same methods.)

class Ears:
    """ears.py. transcribe: Engine.transcribe. on_heard(Heard) is called from the ears' own thread, never two at once."""
    def start(self): ...
    def stop(self): ...            # at once; nothing is heard after it returns
    device = ""                    # the microphone's name
    def level(self): ...           # 0..1, for the pill's bars


class Eyes:
    """eyes.py."""
    def look(self, picture=False): ...      # -> Screen, within 0.5 s (more=True when it ran out of time)
    def check(self, screen, control): ...   # -> the control as it is now, or None if it is gone, moved or renamed
    def near(self, screen, place): ...      # -> Around, what lies around a spot in this look's picture, or None
    def show(self, frame, label, tone, seconds=6): ...  # ring what would be used ("free", "ask" or "never" sets the colour); None clears it
    leave = ()                              # parts of bundle ids: apps a look changes nothing in
    def watch(self, on_owner): ...          # on_owner("moved" | "clicked" | "scrolled") when the owner's own hand does it; None ends
    def picture_allowed(self): ...          # True, False, or None when it isn't known; never prompts


class Hands:
    """hands.py. Every event carries platforms/macos.py's OWN_EVENT. Raises Trouble when it can't."""
    def do(self, command, screen, stopped): ...  # one command; stopped() -> True ends it, with nothing left held down: -> False
    def release(self): ...                       # let go of any button and key now


class Llm:
    """llm.py (made in one place, app.py: another machine's way to run the model goes there, with these methods).
    messages: [{"role": "system" | "user" | "assistant", "content": text, or a list of
    {"type": "text", "text": …} and {"type": "picture", "jpeg": bytes}}]. A picture may have a "part" (left, top, width,
    height in thousandths): then only that is shown, enlarged, "side" pixels across. One call at a time; a second one waits."""
    loaded = loading = False
    def load(self): ...                      # and warm up; Trouble when it can't (no engine, no model, too little memory)
    def unload(self): ...
    def read(self, messages, stop=None): ...  # reads them ahead, so that the next stream() that starts the same is fast
    def stream(self, messages, on_text=None, stop=None, max_tokens=None, think=True): ...  # -> Answer; on_text(new text); stop() -> True ends it; think=False: whatever the setting
    def awake(self, on): ...                 # a session begins, or ended: then all it was given is forgotten. Returns at once, a thread
    def idle(self): ...                      # about once a minute: unloads a model left unused
    def snapshot(self): ...                  # for the settings page: loaded, loading, problem, engine, model, memory_gb, cannot_compress


class Session:
    """session.py: Session(llm, eyes, hands, ask, tell, settings, limit=the conversation's most tokens). ask(title, text) -> True only on the owner's Allow.
    tell(state, text) for the pill, state one of STATES. settings: the [mac_driver] table, read live."""
    def start(self): ...
    def heard(self, heard): ...       # from the ears: returns at once
    def owner(self, what): ...        # the owner's own hand ("key", "moved", "clicked", "scrolled"): drops what waits
    def stop(self, why=""): ...       # returns within 0.1 s with nothing held down and nothing left to run
    running = False


STATES = ("loading", "listening", "hearing", "thinking", "acting", "showing", "asking", "said", "trouble", "off")
