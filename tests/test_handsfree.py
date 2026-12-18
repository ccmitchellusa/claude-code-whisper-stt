"""Hands-free listening without a microphone: segmentation, the wake-word gate,
barge-in signalling, the half-duplex fallback, pausing and the AEC fallback path.

Audio is synthesized PCM (a tone for speech, faint noise for silence) fed through
a fake capture; transcription is a stub; the TTS side is a lock directory and a
stand-in stop script. Nothing is recorded or played.
"""
import array
import math
import os
import random
import subprocess
import threading
from pathlib import Path

import pytest

import handsfree
import ll_stt
from ll_stt import FRAME_SAMPLES, RATE

FRAME = FRAME_SAMPLES / RATE


def pcm(seconds, amp):
    n = int(seconds * RATE)
    rnd = random.Random(seconds * 1000 + amp)
    if amp > 1000:
        a = array.array("h", (int(amp * math.sin(2 * math.pi * 220 * i / RATE)) for i in range(n)))
    else:
        a = array.array("h", (rnd.randint(-amp, amp) for _ in range(n)))
    return a.tobytes()


def frames(*parts):
    data = b"".join(pcm(sec, amp) for sec, amp in parts)
    step = FRAME_SAMPLES * 2
    return [data[i:i + step] for i in range(0, len(data) - step + 1, step)]


SIL, SPEECH = 30, 8000  # sample amplitudes: about -60 dBFS noise, about -15 dBFS tone


# ------------------------------------------------------------- segmenter --

def run_segmenter(seg, fr):
    events = []
    for f in fr:
        events += [(k, len(p) if p else 0) for k, p in seg.feed(f)]
    return events


def test_segmenter_splits_two_utterances():
    seg = handsfree.Segmenter(end_silence=0.6)
    ev = run_segmenter(seg, frames((0.6, SIL), (1.0, SPEECH), (1.0, SIL), (0.8, SPEECH), (1.0, SIL)))
    assert [k for k, _ in ev] == ["start", "end", "start", "end"]
    # Each utterance carries its speech, a little preroll and at most ~0.3 s of trailing quiet.
    first = ev[1][1] / 2 / RATE
    assert 1.0 <= first <= 1.0 + 0.3 + 0.3 + 0.3 + 2 * FRAME


def test_segmenter_ignores_clicks_shorter_than_min_speech():
    seg = handsfree.Segmenter(min_speech=0.25)
    ev = run_segmenter(seg, frames((0.6, SIL), (0.09, SPEECH), (1.0, SIL), (0.12, SPEECH), (1.0, SIL)))
    assert ev == []


def test_segmenter_cuts_at_max_utterance():
    seg = handsfree.Segmenter(max_utterance=2.0)
    ev = run_segmenter(seg, frames((0.6, SIL), (5.0, SPEECH)))
    ends = [n for k, n in ev if k == "end"]
    assert len(ends) >= 2 and all(n / 2 / RATE <= 2.0 + FRAME for n in ends)


def test_segmenter_tracks_a_louder_room():
    seg = handsfree.Segmenter(speech_db=-60, margin_db=10)
    # Steady room noise around -35 dBFS is learned as the floor, not taken for speech.
    ev = run_segmenter(seg, frames((3.0, 600)))
    assert ev == []


# ------------------------------------------------------------- wake word --

W = ["claude", "claud"]


@pytest.mark.parametrize("text,expected", [
    ("Claude, open the build log.", (True, "Open the build log.")),
    ("claude open the build log", (True, "Open the build log")),
    ("Hey Claude: run the tests", (True, "Run the tests")),
    ("OK, Claud. Summarize that.", (True, "Summarize that.")),
    ("  ...Claude!  ", (True, "")),
    ("Open the build log.", (False, "")),
    ("I told Claude yesterday", (False, "")),
    ("Claudette is here", (False, "")),
    ("", (False, "")),
])
def test_wake_gate(text, expected):
    assert handsfree.wake_gate(text, W, "wake") == expected


def test_wake_gate_always_and_custom_words():
    assert handsfree.wake_gate("open the log", W, "always") == (True, "open the log")
    assert handsfree.wake_gate("Computer, open the log", ["computer"], "wake") == (True, "Open the log")
    assert handsfree.wake_gate("", W, "always") == (False, "")


def test_wer_and_leak():
    assert handsfree.wer("open the build log", "open the build log") == 0
    assert handsfree.wer("open the build log", "open a build") == 0.5
    assert handsfree.leaked("sunny with a breeze", "it is sunny") == 0.25


# ------------------------------------------------------ the session loop --

class FakeCapture:
    def __init__(self, fr, clock, aec, kind, on_empty, locked=False):
        self.frames = list(fr)
        self.clock = clock
        self.aec = aec
        self.kind = kind
        self.screen_locked = locked
        self.ready = threading.Event()
        self.ready.set()
        self.error = ""
        self.on_empty = on_empty
        self.stopped = False

    def read(self):
        if not self.frames:
            self.on_empty()
            return b""
        self.clock.t += FRAME
        return self.frames.pop(0)

    def stop(self):
        self.stopped = True


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def settings(env, monkeypatch, tmp_path):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LLSTT_CAPTURE_HELPER", str(tmp_path / "no-helper"))
    return ll_stt.Settings()


def session(settings, fr, texts, aec=True, kind="helper", locked=False):
    clock = Clock()
    events = []
    said = list(texts)
    made = []

    def factory(use_helper, want_aec):
        cap = FakeCapture(fr if not made else [], clock, aec and use_helper or (aec and kind == "helper"),
                          "helper" if use_helper or kind == "helper" else "ffmpeg", lambda: hf.stop_event.set(), locked)
        made.append((use_helper, want_aec))
        return cap

    hf = handsfree.HandsFree(settings, emit=events.append, capture_factory=factory,
                             transcribe=lambda p: {"text": said.pop(0) if said else ""}, clock=clock)
    return hf, events, made


def kinds(events):
    return [e["event"] for e in events if e["event"] not in ("state",)]


def test_wake_word_gates_what_reaches_the_inbox(settings, monkeypatch):
    delivered = []
    fr = frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL), (0.8, SPEECH), (1.0, SIL))
    hf, events, _ = session(settings, fr, ["What a day.", "Claude, run the tests."])
    monkeypatch.setattr(hf, "deliver", lambda text, ms: delivered.append(text))
    hf.run()
    assert delivered == ["Run the tests."]
    ignored = [e for e in events if e["event"] == "ignored"]
    assert ignored == [{"event": "ignored", "reason": "no_wake_word", "latency_ms": ignored[0]["latency_ms"]}]
    assert "text" not in ignored[0]  # rejected words are never passed on


def test_wake_word_alone_opens_a_follow_up_window(settings, monkeypatch):
    delivered = []
    fr = frames((0.6, SIL), (0.6, SPEECH), (1.0, SIL), (0.8, SPEECH), (1.0, SIL))
    hf, events, _ = session(settings, fr, ["Claude.", "open the build log"])
    monkeypatch.setattr(hf, "deliver", lambda text, ms: delivered.append(text))
    hf.run()
    assert "wake" in kinds(events)
    assert delivered == ["open the build log"]


def test_accepted_utterance_lands_in_the_inbox_and_ack_removes_it(settings):
    hf, events, _ = session(settings, [], [])
    hf.deliver("run the tests", 120)
    (item,) = list(hf.inbox.glob("*.json"))
    assert oct(item.stat().st_mode & 0o777) == "0o600"
    (hf.inbox / (item.stem + ".ack")).write_text("")
    hf.sweep_inbox()
    assert list(hf.inbox.iterdir()) == []


def hold_tts(settings):
    speaker = subprocess.Popen(["sleep", "30"])
    lock = settings.tts_lock
    lock.mkdir()
    (lock / "pid").write_text(f"{speaker.pid}\n")
    (lock / "host").write_text("claude\n")
    return speaker


def fake_piper(tmp_path, settings):
    root = tmp_path / "piper"
    (root / "bin").mkdir(parents=True)
    marker = tmp_path / "stopped"
    (root / "bin" / "ll-tts-voice.sh").write_text(f"#!/bin/bash\n[ \"$1\" = stop ] && touch '{marker}' && rm -rf '{settings.tts_lock}'\n")
    settings.piper_dir = str(root)
    return marker


def test_barge_in_stops_piper_and_holds_its_lock(settings, tmp_path):
    marker = fake_piper(tmp_path, settings)
    speaker = hold_tts(settings)
    hosts = []
    try:
        fr = frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL))
        hf, events, _ = session(settings, fr, ["Claude, stop."])
        orig = hf.on_speech_start

        def spy(aec):
            orig(aec)
            hosts.append((settings.tts_lock / "host").read_text().strip())

        hf.on_speech_start = spy
        hf.run()
    finally:
        speaker.kill()
    assert marker.exists(), "Piper's stop command was not run"
    assert {"event": "barge_in", "how": "piper-stop"} in events
    assert hosts == ["stt"], "the TTS lock was not held for the person while they spoke"
    assert not settings.tts_lock.exists(), "the lock was not released after the utterance"


def test_no_barge_in_when_tts_is_quiet_or_disabled(settings, tmp_path):
    marker = fake_piper(tmp_path, settings)
    fr = frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL))
    hf, events, _ = session(settings, fr, ["Claude, hello"])
    hf.run()
    assert "barge_in" not in kinds(events) and not marker.exists()

    settings.barge_in = False
    speaker = hold_tts(settings)
    try:
        hf, events, _ = session(settings, frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL)), ["Claude, hello"])
        hf.run()
    finally:
        speaker.kill()
    assert "barge_in" not in kinds(events) and not marker.exists()


def test_half_duplex_is_deaf_while_tts_speaks(settings):
    speaker = hold_tts(settings)
    released = threading.Event()
    try:
        # Without AEC: speech during TTS is discarded; after TTS ends (and the tail), it is heard.
        fr = frames((0.6, SIL), (1.0, SPEECH), (0.6, SIL))
        fr_after = frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL))
        hf, events, _ = session(settings, fr + fr_after, ["Claude, after"], aec=False, kind="ffmpeg")
        n = {"i": 0}
        orig = hf.on_frame

        def frame_hook(f):
            n["i"] += 1
            if n["i"] == len(fr) and not released.is_set():
                speaker.kill()
                speaker.wait()
                released.set()
            orig(f)

        hf.on_frame = frame_hook
        delivered = []
        hf.deliver = lambda text, ms: delivered.append(text)
        hf.run()
    finally:
        speaker.kill()
    assert delivered == ["After"]
    assert "barge_in" not in kinds(events)
    listening = [e for e in events if e.get("state") == "listening"][0]
    assert listening["duplex"] == "half"


def test_aec_fallback_when_the_helper_is_missing(settings):
    hf, events, made = session(settings, [], [], aec=False, kind="ffmpeg")
    hf.run()
    assert made[0][0] is False  # no helper: ffmpeg capture
    st = [e for e in events if e.get("state") == "listening"][0]
    assert (st["aec"], st["duplex"], st["capture"]) == (False, "half", "ffmpeg")


def test_aec_fallback_when_voice_processing_fails(settings, tmp_path):
    helper = tmp_path / "helper"
    helper.write_text("#!/bin/bash\n")
    helper.chmod(0o755)
    settings.capture_helper = str(helper)
    clock = Clock()
    events, made = [], []

    def factory(use_helper, want_aec):
        made.append(use_helper)
        cap = FakeCapture([], clock, False, "helper" if use_helper else "ffmpeg", lambda: hf.stop_event.set())
        if use_helper:
            cap.error = "voice processing unavailable"
        return cap

    hf = handsfree.HandsFree(settings, emit=events.append, capture_factory=factory, transcribe=lambda p: {"text": ""}, clock=clock)
    hf.run()
    assert made == [True, False]
    assert [e for e in events if e.get("state") == "listening"][0]["duplex"] == "half"


def test_aec_on_without_helper_is_an_error(settings):
    settings.aec = "on"
    hf, events, _ = session(settings, [], [])
    with pytest.raises(ll_stt.SttError) as err:
        hf.run()
    assert err.value.code == "aec_unavailable"
    assert handsfree.status(settings)["state"] == "off"


def test_pause_file_closes_the_microphone(settings, tmp_path):
    flag = tmp_path / "paused.json"
    flag.write_text("{}")
    settings.pause_files = [str(flag)]
    hf, events, made = session(settings, [], [])
    t = threading.Timer(0.3, hf.stop_event.set)
    t.start()
    hf.run()
    assert made == []  # never opened
    assert {"event": "state", "state": "paused", "reason": "pause_file"} in events


def test_screen_lock_from_the_helper_pauses(settings):
    fr = frames((0.6, SIL), (0.8, SPEECH), (1.0, SIL))
    hf, events, made = session(settings, fr, ["Claude, x"], locked=True)
    t = threading.Timer(0.5, hf.stop_event.set)
    t.start()
    hf.run()
    assert {"event": "state", "state": "paused", "reason": "screen_locked"} in events


def test_max_session_ends_it(settings):
    settings.hf_max_minutes = 1
    fr = frames((70.0, SIL))
    hf, events, _ = session(settings, fr, [])
    hf.run()
    assert events[-1] == {"event": "state", "state": "off", "reason": "max_session"}
    st = handsfree.status(settings)
    assert st["state"] == "off" and st["reason"] == "max_session"


def test_listen_refuses_while_handsfree_is_on(settings, env):
    from conftest import cli
    Path(env["LLSTT_DATA_DIR"], "run").mkdir(parents=True, exist_ok=True)
    Path(env["LLSTT_DATA_DIR"], "run", "handsfree.pid").write_text(f"{os.getpid()}\n")
    Path(env["LLSTT_DATA_DIR"], "run", "handsfree.json").write_text('{"on": true, "state": "listening"}')
    r = cli(env, "listen", "--json")
    assert r.returncode == 1 and "hands-free" in r.stdout
