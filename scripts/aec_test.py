"""ll-stt aec-test: measure echo cancellation on this machine.

For each of AEC on and AEC off it plays a TTS sentence through the speakers (as
Piper would, with afplay), records the microphone through the capture helper
while it plays, and transcribes the whole recording. With a person reading the
shown phrase during playback (double talk) it reports:

  echo leak   share of the TTS sentence's words that reached the transcript
              (0% is perfect cancellation)
  person WER  word error rate of the phrase the person read (0% is perfect)

--no-person measures the echo leak alone. Everything runs locally; nothing is
kept after the run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import handsfree
import ll_stt
from ll_stt import Settings, SttError

ECHO = ("The weather today is sunny with a light breeze from the west, and the temperature "
        "will reach twenty degrees by the middle of the afternoon.")
PHRASES = ["Please open the build log and show me the failing test.",
           "Rename the config loader and update every caller.",
           "Summarize the last three commits in one paragraph."]


def synthesize(text: str, out: Path) -> str:
    """Piper's local daemon when it is up, else macOS say."""
    body = json.dumps({"text": text, "voice": "en_US-ljspeech-high", "speaker_id": 0, "length_scale": 1.0}).encode()
    try:
        req = urllib.request.Request("http://127.0.0.1:5111/synthesize", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            out.write_bytes(resp.read())
        if ll_stt.wav_info(out):
            return "piper"
    except OSError:
        pass
    if shutil.which("say"):
        aiff = out.with_suffix(".aiff")
        subprocess.run(["say", "-o", str(aiff), text], check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@22050", str(aiff), str(out)], check=True)
        return "say"
    raise SttError("no_tts", "neither the Piper daemon nor macOS say is available to produce the echo")


def capture_while_playing(s: Settings, aec: bool, wav: Path, seconds: float, out: Path) -> tuple[bool, float]:
    proc = subprocess.Popen([s.capture_helper, "--aec", "on" if aec else "off"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ready = threading.Event()
    state = {"aec": False}

    def events():
        for raw in proc.stderr:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("event") == "ready":
                state["aec"] = bool(ev.get("aec"))
                ready.set()

    threading.Thread(target=events, daemon=True).start()
    chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: chunks.extend(iter(lambda: proc.stdout.read(3200), b"")), daemon=True)
    reader.start()
    ready.wait(10)
    time.sleep(1.5)  # let the helper settle (it may restart once while voice processing configures)
    start_bytes = sum(map(len, chunks))
    player = subprocess.Popen(["afplay", str(wav)])
    time.sleep(seconds + 1.0)
    player.wait()
    proc.stdin.close()
    proc.terminate()
    proc.wait(5)
    reader.join(2)
    pcm = b"".join(chunks)[start_bytes:]
    ll_stt.write_wav(out, pcm)
    db = -120.0
    if pcm:
        db, _ = ll_stt.frame_db(pcm[: len(pcm) // 2 * 2])
    return state["aec"], db


def _without(text: str, echo: str) -> str:
    """The transcript minus words that only the echo sentence contains, so person WER
    counts the person's phrase alone (echo leakage is reported separately)."""
    echo_only = set(handsfree.words_of(echo))
    return " ".join(w for w in handsfree.words_of(text) if w not in echo_only)


def run(s: Settings, args) -> int:
    if not Path(s.capture_helper).is_file():
        raise SttError("helper_missing", "build the capture helper first: ll-stt build-helper")
    results = []
    with tempfile.TemporaryDirectory(prefix="ll-stt-aec-") as tmp:
        echo = Path(tmp) / "echo.wav"
        source = synthesize(ECHO, echo)
        seconds = ll_stt.wav_info(echo)[3]
        for rnd in range(args.rounds):
            phrase = PHRASES[rnd % len(PHRASES)]
            for aec in (True, False):
                if not args.no_person and not args.json:
                    print(f"\nRound {rnd + 1}, AEC {'on' if aec else 'off'}: when the voice starts, read aloud:\n    {phrase}")
                    time.sleep(1.0)
                rec = Path(tmp) / f"rec-{rnd}-{aec}.wav"
                active, level = capture_while_playing(s, aec, echo, seconds, rec)
                text = ll_stt.transcribe_file(s, rec)["text"] if ll_stt.wav_info(rec) else ""
                row = {"round": rnd + 1, "aec_requested": aec, "aec_active": active, "level_db": round(level, 1),
                       "echo_leak": round(handsfree.leaked(ECHO, text), 3)}
                if not args.no_person:
                    row["person_wer"] = round(handsfree.wer(phrase, _without(text, ECHO)), 3)
                results.append(row)
                if not args.json:
                    extra = f", person WER {row['person_wer']:.0%}" if "person_wer" in row else ""
                    print(f"  AEC {'on ' if aec else 'off'} (active={active}): echo leak {row['echo_leak']:.0%}{extra}, "
                          f"level {row['level_db']} dBFS")
    summary = {"tts": source, "echo_seconds": round(seconds, 2), "results": results}
    if args.json:
        print(json.dumps(summary))
    return 0
