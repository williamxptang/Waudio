#!/usr/bin/env python3
"""Plan 5's internet targets for speech through the model server's front door, over HTTP across a delay link
(delay_tcp.py: 80 ms round trip, ±20 ms jitter, every 100th piece held 200 ms as a resend, a new
connection's handshake), against the same calls made
straight to the door: dictation adds at most one round trip (a kept-alive connection, as the hub keeps); read-aloud's
first sound comes within its straight first-sound time + 2 round trips, and every piece arrives before the sound before
it has finished playing (no gaps; the stand-in makes sound at ~2.9× real time, as Breeze q8_0 on the model server); a caller that
hangs up ends the engine's work within one round trip + one model step, for dictation and read-aloud alike.

  python3 backend/tests/test_modelserver_speech_link.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import http.client, json, socket, statistics, time
from waits import in_time, realtime
from delay_tcp import DelayLink
from modelserver_kit import made, timed, wait_for
from speech_kit import calls, server, servers, speak, wav_clip
from waudio.modelserver import speech

PIECE_S = 0.2  # each of the stand-in's pieces of sound
STEP_S = 0.07  # the stand-in's time per piece (0.2 s of sound per 0.07 s: ~2.9x real time, as Breeze q8_0 on the model server)
SLACK_S = 0.08  # jitter (+20 ms on each of up to four one-way trips) and scheduling
SCHED_S = 0.015  # this machine's own scheduling (threads, the loaded Mac)


def dictation_adds_at_most_one_round_trip():
    d = server("language English<asr_text>" + " ".join(f"w{i}" for i in range(12)), flags=("--asr-gap", "0.01"))
    link = DelayLink(d["port"])
    body, ctype = speech.multipart({"language": "en"}, [("file", "clip.wav", wav_clip(2.0), "audio/wav")])

    def times(port, n=9):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        out = []
        for _ in range(n):
            t = time.monotonic()
            c.request("POST", "/v1/audio/transcriptions", body=body, headers={"Content-Type": ctype})
            r = c.getresponse()
            assert r.status == 200, r.read()
            r.read()
            out.append(time.monotonic() - t)
        c.close()
        return min(out[1:])  # the fastest (the first opens the connection): what the link adds, not this machine's load

    try:
        direct, far = times(d["port"]), times(link.port)
    finally:
        link.close()
    # one round trip, the link's jitter on the way there and back (its pieces wait for the latest before them), and
    # SCHED_S for this machine's scheduling
    in_time(far - direct, link.round_trip_s + 2 * link.jitter_s + SCHED_S + 1e-9, "dictation over the link adds at most a round trip")


def first_sound(port, body):
    """A read-aloud call: -> (seconds to the first piece, [arrival time of each piece's end, from the first])."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    t = time.monotonic()
    c.request("POST", "/v1/audio/speech", body=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    r = c.getresponse()
    assert r.status == 200, r.read()
    got, arrivals, first = 0, [], None
    while True:
        chunk = r.read1(65536)
        if not chunk:
            break
        now = time.monotonic()
        first = first if first is not None else now
        got += len(chunk)
        arrivals.append((now - first, got / 2 / speech.SAMPLE_RATE))  # (when, sound so far in seconds)
    c.close()
    return first - t, arrivals


def read_aloud_starts_within_two_round_trips_and_never_gaps():
    d = server(speech_flags=("--speech-chunks", "12", "--speech-gap", str(STEP_S)))
    speak(d["port"], input="Warm up.", voice="tom")  # the voice is saved: these calls go straight to reading
    link = DelayLink(d["port"], resend_every=0)  # first: how many pieces a reading is here (how a stream splits into
    body = {"input": "A longer reading for the link.", "voice": "tom"}  # reads differs between systems)
    try:
        direct = statistics.median(first_sound(d["port"], body)[0] for _ in range(3))
        t0 = time.monotonic()
        calibrated, _ = first_sound(link.port, body)
        before = sum(1 for at in link.piece_at if at <= t0 + calibrated)  # pieces up to the first sound, on this system
        link.resend_every = before + max(1, (link.pieces - before) // 2)  # a piece after the first sound is resent
        link.pieces, link.piece_at = 0, []
        t0 = time.monotonic()
        far_first, arrivals = first_sound(link.port, body)
    finally:
        link.close()
    assert abs(arrivals[-1][1] - 12 * PIECE_S) < 0.01, arrivals[-1:]  # every piece came over the link: read to its end
    if not realtime("read-aloud over the link starts within two round trips and never gaps"):
        return
    assert any(at > t0 + far_first for at in link.resent_at), "a resend fell after the first sound (the gap check means it)"
    assert far_first <= direct + 2 * link.round_trip_s + SLACK_S, (direct, far_first)
    # playing from the first piece on: sound so far must arrive before what came before it has played
    late = [(when, played) for (when, so_far), (_, played) in zip(arrivals[1:], arrivals[:-1]) if when > played]
    assert arrivals and not late, late[:3]


def a_hang_up_ends_the_engines_work_within_one_round_trip_and_a_step():
    d = server("language English<asr_text>" + " ".join(f"w{i}" for i in range(400)), flags=("--asr-gap", str(STEP_S)),
               speech_flags=("--speech-chunks", "60", "--speech-gap", str(STEP_S)))
    speak(d["port"], input="Warm up.", voice="tom")
    link = DelayLink(d["port"])
    audio_body, ctype = speech.multipart({"stream": "true"}, [("file", "clip.wav", wav_clip(30.0), "audio/wav")])
    speech_body = json.dumps({"input": "A long reading.", "voice": "tom"}).encode()
    cases = [  # (path, body, content type)
        ("/v1/audio/transcriptions", audio_body, ctype),
        ("/v1/audio/speech", speech_body, "application/json"),
    ]
    assert cases
    try:
        for path, body, ct in cases:
            before = len([c for c in calls(d) if c.get("event") == "caller gone"])
            s = socket.create_connection(("127.0.0.1", link.port))
            s.sendall(b"POST %s HTTP/1.1\r\nHost: x\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n"
                      % (path.encode(), ct.encode(), len(body)) + body)
            s.recv(1)  # the answer has started
            time.sleep(0.3)
            left = time.time()
            s.close()
            assert wait_for(lambda: len([c for c in calls(d) if c.get("event") == "caller gone"]) > before, within=3)
            gone = [c for c in calls(d) if c.get("event") == "caller gone"][-1]["at"]
            print(f"      {path}: {gone - left:.3f} s", flush=True)
            if realtime(f"a hang-up on {path} seen within a round trip and a step"):
                assert gone - left <= link.round_trip_s + STEP_S + SLACK_S, (path, gone - left)
    finally:
        link.close()


try:
    timed(dictation_adds_at_most_one_round_trip)
    timed(read_aloud_starts_within_two_round_trips_and_never_gaps)
    timed(a_hang_up_ends_the_engines_work_within_one_round_trip_and_a_step)
finally:
    for stop, t in servers:
        stop.set()
    for stop, t in servers:
        t.join(20)
    for s in made:
        s.stop_all()
print("model server speech link checks: ok")
