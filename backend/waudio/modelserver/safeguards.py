"""Limits every model run gets, whatever the model: a token budget from the audio length and a
repeat-loop cut (Qwen3-ASR-0.6B looped once in 800 benchmark runs: 更更更… for 8192 tokens).
(The model server's own copy of the app's engine/safeguards.py (server split phase 3): the server runs without the app's code.)
"""


def token_budget(audio_s):
    """Fast speech is ~5 tokens/s (Chinese ~1 token per character); allow 3x that plus room."""
    return int(48 + 15 * audio_s)


def find_loop(text):
    """If text ends in a run of one repeated unit, return the length to keep (text up to and
    including the unit's first copy); else None. Thresholds leave room for real repetition
    such as 哈哈哈 or "no no no"."""
    n = len(text)
    for unit in range(1, 41):
        reps_needed = 8 if unit == 1 else 5 if unit <= 4 else 3
        if n < unit * reps_needed:
            break
        tail = text[n - unit:]
        reps, end = 1, n - unit
        while end - unit >= 0 and text[end - unit:end] == tail:
            reps, end = reps + 1, end - unit
        if reps >= reps_needed and tail.strip():
            return end + unit
    return None


def repeat_loop(so_far):
    """The model's stop check while it writes: the text so far ends in a repeat loop."""
    return find_loop(so_far) is not None


def never(so_far):
    """No stop check: the model runs to its end or its token budget (the OCR harness's listening stage)."""
    return False


# The stop checks a runner may be given, by name: a model worker far away runs the check beside the model
# (worker/remote.py sends the name, worker/__main__.py looks it up), so stopping costs no round trips.
STOP_RULES = {"repeat_loop": repeat_loop, "never": never}
