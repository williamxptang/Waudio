#!/usr/bin/env python3
"""Dictation drafts (prompt lookup): a pass over audio that earlier passes already heard
is given their answer as a draft, and the model checks it many tokens at a time.

  python3 backend/tests/test_asr_draft.py [--real]

Without a model: the draft lookup (what the draft says comes next), and a live session handing each
sentence pass its live pass's answer, and the final pass none (it must give the whole-recording pass's text:
two sentences close before it, and the whole recording is then one plain pass). With --real (the slow
set): on the ASR bench clips, a drafted pass gives the plain pass's answer — or differs first where plain
decoding itself was a coin flip (its top two picks within TIE: checking many tokens in one pass uses other
kernels, which can tip such a tie) — with a right, half-wrong, empty or wrong draft. The work and time
checks: a sentence pass drafted from its live pass (the path the product runs: live.py) takes under
SENTENCE_WORK_CEILING of the plain pass's decoder passes and TIME_CEILING of its time; a full pass drafted
from its sentence passes (a capability check: the product no longer drafts the final pass) the same, at
WORK_CEILING and TIME_CEILING.
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import argparse, os, sys, time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.engine.models.mlx_audio import draft_ahead
from waudio.live import LiveSession

import waits

SR = 16000
# Measured 2026-12-20 on mlx 0.32.4 / mlx-audio 0.6.7, the 1.7B int8 ASR model (speed.ASR_MODEL), the 2-minute clip long-en-120:
WORK_CEILING = 0.31  # measured 0.209 (72 of 345 decoder passes) + 0.1: the margin covers a changed draft run length, nowhere near plain (1.0)
SENTENCE_WORK_CEILING = 0.4  # sentence passes (10 s, drafted from their 9 s live passes): measured 0.300 (33 of 110 decoder passes) + 0.1
TIME_TARGET, TIME_CEILING, SPREAD_MAX = 0.6, 0.75, 0.25
SENTENCE_TIME_CEILING = 0.9  # sentence passes are short (prefill and the audio encoder are most of their time): measured 0.64-0.76, a draft that
                             # helps nothing gives 1.0 or more
STRICT = bool(os.environ.get("WAUDIO_STRICT"))  # the runner's strict mode (run.py --strict, or CI): inconclusive timing then fails
CHECKS = []


def check(f):
    CHECKS.append(f)
    return f


@check
def the_draft_says_what_follows_the_longest_recent_run_or_goes_on_past_a_replaced_word():
    draft = [1, 2, 3, 4, 5, 6, 7, 2, 3, 9]
    rows = [  # written, k, near -> (guess, where it ended)
        ([1, 2, 3], 3, 0, ([4, 5, 6], 3)),          # the run 1 2 3 is found: what follows it
        ([8, 2, 3], 2, 0, ([4, 5], 3)),             # only 2 3 matches: its first place
        ([8, 2, 3], 2, 8, ([9], 9)),                # … but from near, the later 2 3
        ([5, 6, 7], 10, 0, ([2, 3, 9], 7)),         # no more than the draft has
        ([42], 3, 0, ([1, 2, 3], 0)),               # nothing matches: 42 replaced a draft token, go on from near
        ([42], 3, 5, ([6, 7, 2], 5)),
        ([42], 3, 10, ([], 10)),                    # … but not past the draft's end
        ([1, 2], 0, 0, ([], 0)),                    # k 0: no guess
        ([], 3, 0, ([], 0)),                        # nothing written yet
    ]
    assert rows
    for written, k, near, want in rows:
        assert draft_ahead(written, draft, k, near) == want, (written, k, near, draft_ahead(written, draft, k, near))
    assert draft_ahead([1, 2], [], 3) == ([], 0)


@check
def a_draft_of_several_passes_reads_as_one_answer():
    from waudio.engine.models.mlx_audio import joined_draft
    rows = [
        ("language English<asr_text>One.language English<asr_text>Two.", "language English<asr_text>One. Two."),
        ("language Chinese<asr_text>你好。language Chinese<asr_text>再见。", "language Chinese<asr_text>你好。再见。"),
        ("language English<asr_text>Hello 你好。language Chinese<asr_text>Bye.", "language English<asr_text>Hello 你好。Bye."),
        ("One.language English<asr_text>Two.", "One. Two."),           # a piece with no tag of its own
        ("language Russian<asr_text>Привет.language Russian<asr_text>Мир.", "language Russian<asr_text>Привет. Мир."),
        ("", ""),
    ]
    assert rows
    for given, want in rows:
        assert joined_draft(given) == want, (given, joined_draft(given))


class Box:
    """A text field with the cursor at the end (as test_live's TextBox)."""
    def __init__(self): self.text = ""
    def type_text(self, t): self.text += t
    def delete_back(self, n): self.text = self.text[:-n] if n else self.text
    def focused_app(self): return 1
    def text_before_cursor(self): return self.text


@check
def a_sentence_pass_gets_its_live_pass_and_the_final_check_none():
    t = lambda s: np.arange(int(s * SR)) / SR
    talk = lambda s: (0.1 * np.sin(2 * np.pi * 220 * t(s)) * np.abs(np.sin(2 * np.pi * 3 * t(s))) ** 3).astype(np.float32)
    gap = lambda s: np.zeros(int(s * SR), np.float32)
    one, two = talk(2.0), talk(2.5)
    audio = np.concatenate([one, gap(1.0), two, gap(1.0)])
    calls = []

    def tx(a, language=None, prefix="", draft=""):
        n = len(calls)
        calls.append((len(a), draft))
        return f"Words {n}.", "English", f"language English<asr_text>Words {n}."
    box = Box()
    s = LiveSession(tx, box, lambda: audio, SR, 0.8, mode="instant", trim_pauses=False)
    s.tick(one)                       # a live pass over the open sentence
    live_raw = s.raw_prev
    assert live_raw and calls[-1][1] == "", calls  # a live pass has no draft
    s.tick(np.concatenate([one, gap(1.0)]))        # the pause closes it: its sentence pass
    assert calls[-1][1] == live_raw, calls         # … drafted from the live pass
    s.tick(np.concatenate([one, gap(1.0), two]))
    s.finish(audio)
    closed = [c for c in calls if c[0] != len(audio) and c[1] != ""]
    assert len(closed) >= 2, calls                 # two sentences closed (each drafted from its live pass) before the final pass
    whole = [d for n, d in calls if n == len(audio)]
    assert whole, calls                            # the final check heard the whole recording
    assert all(d == "" for d in whole), calls      # … plain: its text must be the whole-recording pass's, to the character


def real():
    if not (Path(__file__).resolve().parent / "speed").is_dir():  # the public copy: its clips are the owner's recordings
        print("SKIPPED: this copy has no speed bench (tests/speed), whose clips this check reads")
        return
    import soundfile as sf
    sys.path.insert(0, str(Path(__file__).resolve().parent / "speed"))
    import speed
    from waudio.engine.models.mlx_audio import Runner
    from waudio.engine.safeguards import token_budget
    r = Runner(str(speed.ASR_MODEL))
    clips = speed.clips()
    assert clips
    never = lambda so_far: False

    def tx(a, draft=""):
        t0 = time.perf_counter()
        out = r.transcribe(a, None, token_budget(len(a) / SR), "", never, draft=draft)
        return out, time.perf_counter() - t0

    import mlx.core as mx
    from waudio.engine.models.mlx_audio import TIE
    m = r.model._model

    def plain_gap(a, written):
        """Plain decoding's gap between its top two picks after `written` (one token at a time)."""
        feats, fmask, n = m._preprocess_audio(a)
        emb = m._build_inputs_embeds(r._prompt_builder("")(n, None, None), m.get_audio_features(feats, fmask))
        cache = m.make_cache()
        m._forward_with_embeds(emb[:, :-1], cache)
        logits = m._forward_with_embeds(emb[:, -1:], cache)[0]
        for t in written:
            logits = m(mx.array([[t]]), cache=cache)[0]
        lp = mx.sort((logits - mx.logsumexp(logits, axis=-1, keepdims=True)).astype(mx.float32)[0])
        return float(lp[-1] - lp[-2])

    same = ties = 0
    for name, path in clips:
        a = sf.read(path, dtype="float32")[0]
        plain, _ = tx(a)
        want = r.tokenizer.encode(plain[2])
        for draft in (plain[2], plain[2][: len(plain[2]) // 2] + " made up words here", "", "完全不同的文字"):
            got, _ = tx(a, draft)
            if got == plain:
                same += 1
                continue
            have = r.tokenizer.encode(got[2])
            at = next((i for i, (x, y) in enumerate(zip(have + [-1], want + [-2])) if x != y), None)
            assert at is not None, (name, "same tokens, different answer", got, plain)
            gap = plain_gap(a, want[:at])
            assert gap <= TIE, (name, draft[:40], at, gap, got[1][:80], plain[1][:80])
            ties += 1
    print(f"drafted = plain on {same}/{4 * len(clips)} passes; {ties} differ only at a coin flip of plain decoding")
    assert same >= 3 * len(clips), "drafted passes differ too often"
    a = sf.read(dict(clips)["long-en-120"], dtype="float32")[0]
    decoder = type(m.model)
    counted, calls = decoder.__call__, [0]

    def counting(self, *args, **kw):
        calls[0] += 1
        return counted(self, *args, **kw)

    def passes(audio, draft):
        """(answer, decoder forward passes): each call of the text decoder, counted here, not in the product."""
        calls[0] = 0
        decoder.__call__ = counting
        try:
            out, _ = tx(audio, draft)
        finally:
            decoder.__call__ = counted
        return out, calls[0]

    def timed(plain_audio, drafted_audio_draft, rounds=6):
        """Interleaved pairs (plain first, drafted first, ...) of (audio, draft) jobs: each pair's drafted/plain time
        ratio, so a busy moment hits both of a pair. Returns (median of the middle two, the pairs)."""
        pairs = []
        for i in range(rounds):
            first = (i % 2 == 0)
            x, s_x = tx(*(plain_audio if first else drafted_audio_draft))
            y, s_y = tx(*(drafted_audio_draft if first else plain_audio))
            pairs.append((s_y / s_x) if first else (s_x / s_y))
        mid = sorted(pairs)[len(pairs) // 2 - 1:len(pairs) // 2 + 1]
        return sum(mid) / 2, pairs

    def judge(what, ratio, pairs, ceiling=TIME_CEILING):
        spread = max(pairs) - min(pairs)
        load, cores = os.getloadavg()[0], os.cpu_count() or 1
        print(f"{what}, time drafted / plain: median {ratio:.2f}x of {len(pairs)} pairs "
              f"({', '.join(f'{r:.2f}' for r in pairs)}; spread {spread:.2f}); target {TIME_TARGET}x, fails above {ceiling}x")
        if not waits.realtime(f"the {what} time against the plain one's"):  # a machine that skips real-time checks: said once, no failure
            return
        if load > cores or spread > SPREAD_MAX:
            say = f"timing inconclusive: load {load:.1f} on {cores} cores, pair spread {spread:.2f} (over {SPREAD_MAX}): the time check was not judged"
            print("!" * 12, say.upper(), "!" * 12, flush=True)
            print(waits.SKIPPED_REALTIME + say, flush=True)
            assert not STRICT, say  # as a skipped tool: it fails where skips fail (the runner's strict mode), is said loudly elsewhere
        else:
            assert ratio <= ceiling, f"{what} took {ratio:.2f}x the plain one's time (target {TIME_TARGET}x, ceiling {ceiling}x)"
            if ratio > TIME_TARGET:
                print(f"note: {ratio:.2f}x is above the {TIME_TARGET}x target, under the {ceiling}x ceiling")

    # A. the path the product runs: a sentence pass (10 s) drafted from its live pass (the same audio's first 9 s, as at the
    # pause that closes the sentence). Work: decoder passes over four such sentences; time: interleaved pairs on the first.
    sentences = [(a[i * SR:(i + 10) * SR], tx(a[i * SR:(i + 9) * SR])[0][2]) for i in (4, 34, 64, 94)]
    plain_n = drafted_n = 0
    for piece, live in sentences:
        plain_out, n = passes(piece, "")
        drafted_out, d = passes(piece, live)
        plain_n, drafted_n = plain_n + n, drafted_n + d
    sentence_work = drafted_n / plain_n
    print(f"sentence passes (4 x 10 s, drafted from their 9 s live passes), decoder passes: {plain_n} plain, {drafted_n} drafted ({sentence_work:.3f}x)")
    assert plain_n > 100, plain_n
    assert sentence_work <= SENTENCE_WORK_CEILING, f"drafted sentence passes took {sentence_work:.3f}x the plain ones' decoder passes (ceiling {SENTENCE_WORK_CEILING})"
    ratio, pairs = timed((sentences[0][0], ""), sentences[0])
    judge("sentence pass", ratio, pairs, SENTENCE_TIME_CEILING)

    # B. capability: a full pass (2 minutes) drafted from its sentence passes (10 s pieces). The product no longer drafts its
    # final pass (its text must be the whole-recording pass's), so this guards the draft machinery, not a caller.
    pieces = [tx(a[i:i + 10 * SR])[0][2] for i in range(0, len(a), 10 * SR)]
    full = "".join(pieces)
    tx(a); tx(a, full)  # warm-up
    plain_out, plain_n = passes(a, "")
    drafted_out, drafted_n = passes(a, full)
    _, wrong_n = passes(a, "完全不同的文字")  # a draft that matches nothing: no gain
    assert drafted_out == plain_out
    work = drafted_n / plain_n
    print(f"2-minute final pass (capability), decoder passes: {plain_n} plain, {drafted_n} drafted ({work:.3f}x), {wrong_n} with a wrong draft ({wrong_n / plain_n:.3f}x)")
    assert plain_n > 100, plain_n  # it counted the decoding
    assert work <= WORK_CEILING, f"a drafted full pass took {work:.3f}x the plain one's decoder passes (ceiling {WORK_CEILING})"
    assert 0.9 <= wrong_n / plain_n <= 1.15, (plain_n, wrong_n)  # control: without a draft's help, about one
    ratio, pairs = timed((a, ""), (a, full))
    judge("2-minute final pass (capability)", ratio, pairs)


def main():
    p = argparse.ArgumentParser(); p.add_argument("--real", action="store_true")
    a = p.parse_args()
    assert CHECKS
    for c in CHECKS:
        c()
    print(f"asr draft checks: ok ({len(CHECKS)})")
    if a.real:
        real()
        print("asr draft real checks: ok")


if __name__ == "__main__":
    main()
