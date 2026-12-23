#!/usr/bin/env python3
"""Pausing a reading: the speaker holds mid-sentence and goes on from the same sample (nothing played
twice, nothing skipped) and a long pause stops the speaker until resume, Stop still ends a paused reading, the reader says which part it is on, and
the read shortcut pauses and resumes while Esc stops. A fake voice model and a fake speaker that
plays SPEED times faster than real time (an output's own start-up delay keeps real time).

  python3 backend/tests/test_read_pause.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from waits import SLOW, in_time, nothing_more_for, realtime, wait_until
from waudio import audio as sound
from waudio.output import player as player_module
from waudio.output.player import Player
from waudio.reader import Reader

RATE = 16000
player_module.END_S = 0.1     # the player's own time knobs, shortened for the test: the silence after a reading's last sound,
player_module.FOLLOW_S = 0.1  # and how often a reading asks which output the system uses (the checks below go by them)
SPEED = 2  # (2, not 4: the pause windows - a quarter second heard, then a pause before a 1 s ramp ends, a stop within 0.4 s of a first sound - keep a margin)
#            the plain fake speaker takes a block in 1/SPEED of its length: the player's own timing (pause, lead-in,
#            delays, the end's silence) is real, the played sound only goes by faster; Waking's silence keeps real time (its start-up is timed in it)


class Speaker:
    """Records every sample written, SPEED times faster than real time."""
    def __init__(self, rate):
        self.out = []
    def start(self): pass
    def stop(self): pass
    def abort(self): pass
    def close(self): pass
    def write(self, block):
        self.out.append(block[:, 0].copy())
        time.sleep(len(block) / RATE / SPEED)


def ramp(n, start=0):
    return (np.arange(start, start + n, dtype=np.float32) % 1000) / 10000  # every sample different


def steady(count, gap=0.06):
    """count() the same across gap seconds: the block a speaker was writing has finished."""
    before = count(); nothing_more_for(gap); return count() == before


def the_speaker_holds_and_goes_on_from_the_same_sample():
    speakers, done = [], threading.Event()
    p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=lambda r: speakers.append(Speaker(r)) or speakers[-1])
    a = ramp(RATE)  # one second
    p.add(0, a); p.finish()
    heard = lambda: sum(len(b) for s in speakers for b in s.out)
    wait_until(lambda: heard() >= RATE // 4, what="a quarter of a second played")
    p.pause()
    assert p.paused
    wait_until(lambda: steady(heard), what="the block in flight to finish")
    held = heard()
    nothing_more_for(0.4)
    assert heard() == held, "played while paused"
    assert 0 < held < RATE
    p.resume()
    assert done.wait(5 * SLOW)
    played = np.concatenate(speakers[0].out)
    ending = int(RATE * player_module.FADE_S) + int(RATE * player_module.END_S)  # the ramp ends loud: faded, then silence
    assert len(played) == len(a) + ending, (len(played), len(a))  # nothing twice, nothing skipped
    voice = played[:len(a)]
    assert np.all(np.diff(voice[voice > 0]) != 0)


class Late(Speaker):
    """An output with its own delay (AirPlay: about 2 s; here 0.4 s), which can change (a switch to another output).
    Notes when each block went out and how long it is."""
    latency = 0.4

    def __init__(self, rate, sent):
        super().__init__(rate)
        self.sent = sent

    def write(self, block):
        self.sent.append((time.monotonic(), len(block), bool(np.any(block))))
        super().write(block)


def spoken(sent):
    """The blocks that carried sound (not a new output's lead-in silence)."""
    return [(at, size) for at, size, loud in sent if loud]


def heard_after(sent, rate=RATE):
    """When each piece's first block went out, by the samples of sound written (pieces of RATE // 4 here)."""
    firsts, n = [], 0
    for at, size in spoken(sent):
        if n % (rate // 4) == 0 and len(firsts) < 2:
            firsts.append(at)
        n += size
    return firsts


def a_piece_is_shown_when_it_is_heard_not_when_it_is_sent():
    """Each piece is announced (the pill, the text) the output's delay after its first sound went out, in order; the
    reading ends once its last sound is heard; a stop drops an announcement still waiting for its sound."""
    sent, shown, done = [], [], threading.Event()
    p = Player(RATE, 1.0, on_piece=lambda i: shown.append((i, time.monotonic())),
               on_done=lambda *a: (shown.append(("done", time.monotonic())), done.set()),
               stream_factory=lambda r: Late(r, sent))
    p.add(0, ramp(RATE // 4)); p.add(1, ramp(RATE // 4)); p.finish()  # a quarter second each
    assert done.wait(5 * SLOW)
    names = [s for s, _ in shown]
    assert names[-1] == "done" and names == [s for s in (0, 1, "done") if s in names], shown  # in order, each once
    if realtime("each piece shown, 0.4 s after its sound went out"):  # (one whose timer is later than the next's is left out)
        assert names == [0, 1, "done"], shown
        assert all(at - went < 1.5 for (_, at), went in zip(shown, heard_after(sent))), shown
    announced = shown[:-1]
    assert announced, "no piece was shown"
    for name, at in announced:
        assert at - heard_after(sent)[name] >= 0.35, (name, at, sent)  # never at once
    last_out = spoken(sent)[-1][0] + spoken(sent)[-1][1] / RATE  # (the end's silence follows it)
    assert shown[-1][1] - last_out >= 0.35, (shown[-1][1] - last_out)  # done only once the last sound is heard
    sent.clear(); shown.clear(); done = threading.Event()
    p = Player(RATE, 1.0, on_piece=lambda i: shown.append(i), on_done=lambda *a: done.set(),
               stream_factory=lambda r: Late(r, sent))
    p.add(0, ramp(RATE)); p.finish()
    wait_until(lambda: len(spoken(sent)) >= 2, what="its first sound sent")
    p.stop()  # within 0.4 s of its first sound: never heard
    assert done.wait(5 * SLOW)
    nothing_more_for(0.6)
    assert shown == [], "a piece stopped before it was heard is never shown"


def the_pieces_are_shown_in_order_when_the_output_changes():
    """Piece 0 went out on a slow output (0.4 s), piece 1 on a quick one (a switch in between): piece 0 is never shown
    after piece 1."""
    sent, shown, done, speakers = [], [], threading.Event(), []
    def speaker(rate):
        speakers.append(Late(rate, sent)); return speakers[-1]
    p = Player(RATE, 1.0, on_piece=shown.append, on_done=lambda *a: done.set(), stream_factory=speaker)
    p.add(0, ramp(RATE // 4))
    wait_until(lambda: len(spoken(sent)) >= 2, what="piece 0's sound gone out (its delay read)")
    speakers[0].latency = 0.0  # (the stream's own delay, as read for the next piece)
    p.add(1, ramp(RATE // 4)); p.finish()
    assert done.wait(5 * SLOW)
    assert shown == sorted(set(shown)) and shown[-1] == 1, shown


def a_piece_paused_before_its_first_sound_is_not_shown_until_it_plays():
    sent, shown, done, speakers = [], [], threading.Event(), []
    def speaker(r):
        speakers.append(Late(r, sent)); return speakers[-1]
    p = Player(RATE, 1.0, on_piece=shown.append, on_done=lambda *a: done.set(), stream_factory=speaker)
    p.pause()
    p.add(0, ramp(RATE // 4, start=1)); p.finish()
    nothing_more_for(0.8)  # twice the output's delay
    spoken = sum(int(np.count_nonzero(b)) for s in speakers for b in s.out)
    assert shown == [] and spoken == 0, (shown, spoken)  # (only the new output's lead-in silence went out)
    p.resume()
    assert done.wait(5 * SLOW) and shown == [0], shown


def a_late_announcement_after_the_end_does_not_show_the_pill_again():
    """A player whose announcement for a piece comes after it said it was done (the two run on different threads):
    the reading has ended, so the pill stays hidden."""
    class Racing:
        def __init__(self, rate, vol, on_piece=None, on_done=None):
            self.on_piece, self.on_done, self.paused = on_piece, on_done, False
        def add(self, i, a): pass
        def finish(self):
            threading.Thread(target=lambda: (self.on_done(False), self.on_piece(0)), daemon=True).start()
        def stop(self): pass
        def pause(self): pass
        def resume(self): pass
    states = []
    r = Reader({"model": "m", "volume": 0.5}, hud=lambda state, detail="": states.append(state), engine=Engine(),
               player_factory=Racing)
    r.read("One.")
    wait_until(lambda: not r.active, what="the reading to end")
    nothing_more_for(0.2)
    assert states[-1] == "hide" and r.part is None, (states, r.part)


class Waking(Speaker):
    """An output that starts late (AirPlay: about 2 s; here 0.2 s, its reported delay): what it gets in its first
    0.2 s after starting is lost. Notes what was heard."""
    latency = 0.2
    made = []

    def __init__(self, rate):
        super().__init__(rate)
        self.heard, self.started, self.closed = [], None, False
        Waking.made.append(self)

    def start(self):
        self.started = time.monotonic()

    def abort(self):
        self.started = None  # (start() again to play)

    def close(self):
        self.closed = True

    def write(self, block):
        awake = self.started is not None and time.monotonic() - self.started >= self.latency
        self.heard.append(block[:, 0].copy() if awake else np.zeros(len(block), np.float32))
        time.sleep(len(block) / RATE / (SPEED if np.any(block) else 1))  # the lead-in's silence is timed in real time


def play(piece, keep_s=0.0, stop_when=None):
    """One reading of piece on a Waking output, stopped once stop_when() if given; -> its player, once done."""
    done = threading.Event()
    p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=Waking)
    p.keep_s = keep_s
    p.add(0, piece); p.finish()
    if stop_when is not None:
        wait_until(stop_when, what="the reading to be heard"); p.stop()
    assert done.wait(10 * SLOW)
    return p


def heard_whole(speaker, piece, since=0):
    """Every sample of piece came out, in order, in what the speaker played from its block since on."""
    out, piece = np.concatenate(speaker.heard[since:]), player_module.loudness(piece, 1.0)  # (as the player plays it)
    k = np.flatnonzero(np.isclose(out, piece[0]))
    return any(len(out) - i >= len(piece) and np.allclose(out[i:i + len(piece)], piece) for i in k)


def heard_whole_start(speaker, piece, seconds, since=0):
    """The first seconds of piece came out, in order."""
    return heard_whole(speaker, piece[:int(RATE * seconds)], since)


def a_waking_output_loses_nothing_and_a_kept_speaker_is_handed_on_closed_or_left_alone():
    """Each row starts with nothing kept and no speaker made (a Waking output: what it gets while it starts is lost)."""
    rows = []

    def row(f):
        rows.append(f)
        return f

    @row
    def a_newly_opened_output_loses_nothing_of_the_first_words():
        piece = ramp(RATE // 2, start=1)
        play(piece)
        assert len(Waking.made) == 1 and heard_whole(Waking.made[0], piece), "the first words were lost while it started"

    @row
    def the_next_reading_uses_the_speaker_kept_on_and_starts_at_once():
        """Kept on after a reading (playing silence): the next takes it as it is, no lead-in, nothing lost; a reading
        stopped keeps it on too."""
        play(ramp(RATE // 4, start=1), keep_s=5.0)
        assert not Waking.made[0].closed, "kept on"
        second, before = ramp(RATE // 2, start=3), len(Waking.made[0].heard)
        asked, first = time.monotonic(), []

        def sounded():  # its first 0.1 s has come out (the speaker's own silence before it is not counted)
            n = sum(int(np.count_nonzero(b)) for b in Waking.made[0].heard[before:])
            if n and not first:
                first.append(time.monotonic() - asked)
            return n >= RATE * 0.12
        play(second, keep_s=5.0, stop_when=sounded)
        in_time(first[0], 0.2, "a kept speaker starts the next reading at once")
        assert len(Waking.made) == 1, "the kept speaker was used, not a new one"
        assert heard_whole_start(Waking.made[0], second, 0.1, before), "the next reading's first words came out"
        assert not Waking.made[0].closed, "stopped: still kept on"
        third, before = ramp(RATE // 4, start=7), len(Waking.made[0].heard)
        play(third)  # right after the stop: the speaker was started again, so the rest of its start-up is waited for
        assert len(Waking.made) == 1 and heard_whole(Waking.made[0], third, before), "the first words after a stop were lost"
        assert Waking.made[0].closed and sound._open == 0, "kept on 0 s: closed at its end"

    @row
    def a_kept_speaker_closes_when_its_time_is_up_or_something_else_opens():
        play(ramp(RATE // 4, start=1), keep_s=0.2)
        wait_until(lambda: Waking.made[0].closed and sound._open == 0, what="the kept speaker to close at its time")
        play(ramp(RATE // 4, start=1), keep_s=30.0)
        assert not Waking.made[1].closed and sound._open == 1
        mic = sound.open_stream(lambda: "a microphone")  # a dictation opens the microphone: the speaker goes first
        assert Waking.made[1].closed and sound._open == 1
        sound.closed()

    @row
    def a_reading_that_ends_while_another_stream_is_open_is_not_kept():
        """A new reading (or a dictation) opened its stream before this one ended: this one closes, never a second
        speaker playing silence next to it (it would also stop a reading following an output change)."""
        done = threading.Event()
        p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=Waking)
        p.keep_s = 30.0
        p.add(0, ramp(RATE // 4, start=1)); p.finish()
        wait_until(lambda: Waking.made, what="its speaker")
        other = sound.open_stream(lambda: "the next reading's speaker")
        assert done.wait(10 * SLOW)
        assert Waking.made[0].closed and sound._kept is None and sound._open == 1, (Waking.made[0].closed, sound._open)
        sound.closed()

    @row
    def a_kept_speaker_stays_with_the_output_it_plays_on():
        """The output changed mid-reading while a dictation held the microphone (so the reading stayed where it was):
        the speaker kept afterwards is the old output's, and a reading on the new output never gets it."""
        out, asked = ["speakers"], []
        done = threading.Event()
        p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=Waking,
                   output_device=lambda: (asked.append(out[0]), out[0])[1])
        p.keep_s = 30.0
        p.add(0, ramp(3 * RATE, start=1)); p.finish()
        wait_until(lambda: Waking.made, what="its speaker")
        mic = sound.open_stream(lambda: "a dictation's microphone")
        out[0] = "headphones"
        # asked twice since: the first answer has been acted on (it stays, the microphone is open) before that closes
        wait_until(lambda: asked.count("headphones") >= 2, what="the player to see the output change")
        assert len(Waking.made) == 1, "it stayed on the speakers"
        sound.closed()  # the dictation ends before the reading does
        assert done.wait(10 * SLOW)
        assert sound.take_kept(RATE, "headphones") is None, "a reading on the headphones got the speakers' stream"
        sound.release_kept()

    @row
    def unload_all_mid_reading_closes_the_speaker_and_a_stop_keeps_it():
        for keep in (False, True):
            Waking.made.clear()
            r = Reader({"model": "m", "volume": 0.5, "keep_output_s": 30}, engine=Engine(),
                       player_factory=lambda rate, vol, on_piece=None, on_done=None: Player(rate, vol, on_piece, on_done, stream_factory=Waking))
            r.read("One. Two. Three. Four.")
            wait_until(lambda: Waking.made and Waking.made[-1].heard, what="the reading to sound")
            r.stop(keep=keep)
            speaker = Waking.made[-1]
            nothing_more_for(0.5)  # (the player ends after the block in flight)
            if keep:
                assert sound._kept is not None and not speaker.closed, "a plain stop keeps the speaker on"
            else:
                assert sound._kept is None and speaker.closed and sound._open == 0, "Unload all: closed, not kept"
            r.close()
            assert sound._kept is None

    assert len(rows) == 6, "a row was left out"
    for f in rows:
        sound.release_kept(); Waking.made.clear()
        f()


def an_output_that_fails_while_starting_is_closed_and_not_counted():
    """The output goes away during its lead-in: the reading ends with the error, and the speaker is closed and no
    longer counted open (else nothing could re-read the devices and no reading would follow an output again)."""
    class GoneAtOnce(Waking):
        def write(self, block):
            raise OSError("device gone")
    sound.release_kept(); Waking.made.clear()
    errors, done = [], threading.Event()
    p = Player(RATE, 1.0, on_done=lambda stopped, error=None: (errors.append(error), done.set()), stream_factory=GoneAtOnce)
    p.add(0, ramp(RATE // 4, start=1)); p.finish()
    assert done.wait(10 * SLOW)
    assert isinstance(errors[0], OSError) and Waking.made[0].closed and sound._open == 0, (errors, sound._open)


def a_kept_speaker_whose_device_went_away_is_never_handed_on():
    """The next reading takes the kept speaker at the moment its device goes away (its silence fails): it gets
    none, and opens a new one, rather than a dead stream that fails its first words."""
    class Dead(Waking):
        def write(self, block):
            raise OSError("device gone")
    sound.release_kept(); Waking.made.clear()
    stream = sound.open_stream(lambda: Dead(RATE))  # counted open, as a reading's speaker
    k = sound._Kept(stream, RATE, None, 30.0, lambda: None)  # (taken out of _kept already: its own release finds nothing)
    k.thread.join(5)
    with sound._lock:
        sound._kept = k  # what the next reading's take_kept finds as the write fails
    assert sound.take_kept(RATE, None) is None, "a dead speaker was handed to the next reading"
    assert Waking.made[0].closed and sound._open == 0, sound._open


def a_play_with_no_one_told_of_its_end_ends_cleanly():
    """A one-off play (no on_done): its end raises nothing in its thread (it did: the default took one argument)."""
    errors, usual = [], threading.excepthook
    threading.excepthook = lambda a: errors.append(a.exc_type)
    try:
        p = Player(RATE, 1.0, stream_factory=Speaker)
        p.add(0, ramp(RATE // 10)); p.finish()
        p.thread.join(5)
    finally:
        threading.excepthook = usual
    assert not p.thread.is_alive() and errors == [], errors


def stop_ends_a_paused_reading():
    done, how = threading.Event(), {}
    speakers = []
    p = Player(RATE, 1.0, on_done=lambda stopped, error=None: (how.update(stopped=stopped), done.set()),
               stream_factory=lambda r: speakers.append(Speaker(r)) or speakers[-1])
    p.add(0, ramp(RATE)); p.finish()
    wait_until(lambda: speakers and speakers[0].out, what="the first block played"); p.pause()
    p.stop()
    assert done.wait(2 * SLOW) and how["stopped"] is True


class Engine:
    loaded, loaded_model, sample_rate = True, "m", RATE
    def voice(self, name=None): return ("v.wav", "words")
    def load(self): pass
    def speak(self, text, should_stop=lambda: False, voice=None, persona_text=None):
        return ramp(int(0.25 * RATE))


def the_reader_pauses_says_its_part_and_resumes():
    cfg = {"model": "m", "volume": 0.5}
    r = Reader(cfg, player_factory=lambda rate, vol, on_piece=None, on_done=None: Player(rate, vol, on_piece, on_done, stream_factory=Speaker),
               engine=Engine())
    assert r.part is None and not r.paused
    r.read_parts([("First part. Still the first.", None, None), ("Second part.", None, None), ("Third part.", None, None)])
    wait_until(lambda: r.part == 0, what="the first part")
    wait_until(lambda: r.part == 1, timeout=3, what="the second part")  # the third piece is the second part's
    r.pause()
    assert r.paused and r.active
    at = r.part
    nothing_more_for(0.6)
    assert r.part == at and r.paused  # held
    r.resume()
    assert not r.paused
    wait_until(lambda: not r.active, what="the reading to end")
    assert r.part is None and not r.paused and r.finished  # played to its end: no part, not paused, finished
    r.read("Again.")
    wait_until(lambda: r.active, what="the new reading")
    assert not r.finished  # a new reading isn't finished
    r.pause(); r.stop()
    assert not r.active and not r.paused and r.part is None and not r.finished  # stopped, not finished


class SlowEngine(Engine):
    def speak(self, *a, **k):
        time.sleep(0.4)  # the first sentence takes a moment: no speaker yet
        return ramp(int(0.25 * RATE))


def a_pause_before_the_first_sound_holds_it():
    """⌥R / ⏸ right after a reading starts, while the first sentence is still being made: it starts paused."""
    played = []
    def speaker(rate):
        s = Speaker(rate); played.append(s); return s
    r = Reader({"model": "m", "volume": 0.5}, engine=SlowEngine(),
               player_factory=lambda rate, vol, on_piece=None, on_done=None: Player(rate, vol, on_piece, on_done, stream_factory=speaker))
    r.read("One. Two.")
    r.pause()
    assert r.paused, "a pause before the first sound counts"
    nothing_more_for(1.0)
    assert r.active and r.paused and sum(len(b) for s in played for b in s.out) == 0, "it played while paused"
    r.resume()
    wait_until(lambda: not r.active, what="the reading to end"); assert r.finished


def readings_have_an_id():
    """Each reading has its own id, so a page can tell its reading from another one."""
    r = Reader({"model": "m", "volume": 0.5}, engine=Engine(),
               player_factory=lambda rate, vol, on_piece=None, on_done=None: Player(rate, vol, on_piece, on_done, stream_factory=Speaker))
    r.read("One."); first = r.reading_id
    r.read("Two."); assert r.reading_id != first and r.reading_id is not None
    r.stop()


def the_shortcut_pauses_and_resumes_and_esc_stops():
    """App.on_read: reading -> pause; paused -> resume. Esc stops either."""
    from waudio import app as A
    calls = []
    class FakeReader:
        active, paused = True, False
        def pause(self): calls.append("pause"); self.paused = True
        def resume(self): calls.append("resume"); self.paused = False
        def stop(self): calls.append("stop"); self.active = False
    fake = type("App", (), {})()
    fake.reader, fake.is_locked = FakeReader(), lambda: False
    A.App.on_read(fake); A.App.on_read(fake)
    assert calls == ["pause", "resume"], calls


class CountingSpeaker(Speaker):
    """Also counts stop() and start() (a stopped speaker takes no blocks: write raises)."""
    def __init__(self, rate):
        super().__init__(rate); self.calls, self.running = [], False
    def start(self): self.calls.append("start"); self.running = True
    def stop(self): self.calls.append("stop"); self.running = False
    def write(self, block):
        assert self.running, "written to a stopped speaker"
        super().write(block)


def a_long_pause_stops_the_speaker_and_resume_starts_it_again():
    """Past PAUSE_IDLE_S a paused reading stops the speaker (no CPU, the computer may sleep); resume starts the same
    one and plays on from the same sample. A short pause leaves it running."""
    speakers, done = [], threading.Event()
    idle, player_module.PAUSE_IDLE_S = player_module.PAUSE_IDLE_S, 1.0
    try:
        p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=lambda r: speakers.append(CountingSpeaker(r)) or speakers[-1])
        a = ramp(RATE)
        p.add(0, a); p.finish()
        heard = lambda: sum(len(b) for s in speakers for b in s.out)
        wait_until(lambda: heard() >= RATE // 8, what="the first blocks played")
        p.pause(); nothing_more_for(0.1); p.resume()  # short: still running
        wait_until(lambda: heard() >= RATE // 4, what="playing on after a short pause")
        assert speakers[0].calls == ["start"], speakers[0].calls
        p.pause()
        wait_until(lambda: speakers[0].calls[-1:] == ["stop"], what="the speaker stopped in a long pause")
        p.resume()
        assert done.wait(5 * SLOW)
        assert len(speakers) == 1 and speakers[0].calls[:3] == ["start", "stop", "start"], speakers[0].calls
        played = np.concatenate(speakers[0].out)
        ending = int(RATE * player_module.FADE_S) + int(RATE * player_module.END_S)
        assert len(played) == len(a) + ending, (len(played), len(a))  # nothing twice, nothing skipped
    finally:
        player_module.PAUSE_IDLE_S = idle


def a_speaker_that_wont_start_again_is_replaced_and_the_reading_goes_on():
    """After a long pause the old speaker refuses to start (its device is gone): a new one opens and plays on."""
    speakers, done = [], threading.Event()
    class Refuses(CountingSpeaker):
        def start(self):
            if self.calls:  # started once already: the device is gone now
                self.calls.append("refused"); raise OSError("device gone")
            super().start()
    idle, player_module.PAUSE_IDLE_S = player_module.PAUSE_IDLE_S, 0.3
    try:
        make = lambda r: speakers.append((Refuses if not speakers else CountingSpeaker)(r)) or speakers[-1]
        p = Player(RATE, 1.0, on_done=lambda *a: done.set(), stream_factory=make)
        a = ramp(RATE)
        p.add(0, a); p.finish()
        heard = lambda: sum(len(b) for s in speakers for b in s.out)
        wait_until(lambda: heard() >= RATE // 8, what="the first blocks played")
        p.pause()
        wait_until(lambda: speakers[0].calls[-1:] == ["stop"], what="the speaker stopped in a long pause")
        p.resume()
        assert done.wait(5 * SLOW)
        assert len(speakers) == 2 and speakers[0].calls == ["start", "stop", "refused"], [s.calls for s in speakers]
        ending = int(RATE * player_module.FADE_S) + int(RATE * player_module.END_S)
        assert heard() == len(a) + ending, (heard(), len(a))  # the new speaker went on from the same sample
    finally:
        player_module.PAUSE_IDLE_S = idle


the_speaker_holds_and_goes_on_from_the_same_sample()
a_piece_is_shown_when_it_is_heard_not_when_it_is_sent()
the_pieces_are_shown_in_order_when_the_output_changes()
a_piece_paused_before_its_first_sound_is_not_shown_until_it_plays()
a_late_announcement_after_the_end_does_not_show_the_pill_again()
a_waking_output_loses_nothing_and_a_kept_speaker_is_handed_on_closed_or_left_alone()
an_output_that_fails_while_starting_is_closed_and_not_counted()
a_kept_speaker_whose_device_went_away_is_never_handed_on()
a_play_with_no_one_told_of_its_end_ends_cleanly()
stop_ends_a_paused_reading()
the_reader_pauses_says_its_part_and_resumes()
a_pause_before_the_first_sound_holds_it()
readings_have_an_id()
the_shortcut_pauses_and_resumes_and_esc_stops()
a_long_pause_stops_the_speaker_and_resume_starts_it_again()
a_speaker_that_wont_start_again_is_replaced_and_the_reading_goes_on()
print("read pause checks: ok")
