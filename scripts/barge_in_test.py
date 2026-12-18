"""ll-stt aec-test --barge-in: the realistic case, through the real hands-free loop.

A hands-free session runs with echo cancellation and barge-in 'pause'. A TTS
announcement plays (afplay, registered the way Piper registers its player) and
the person interrupts it:

  1. without the wake word -> TTS should pause within a few hundred ms, then resume
  2. "Claude, <phrase>"    -> TTS should pause, then be discarded; the phrase is
                              scored against what was transcribed (WER)
  3. "Hush."               -> with Piper's own speak.sh and two queued messages:
                              the current one stops, the next one still plays
                              (needs LLSTT_PIPER_DIR)

With --no-person nobody speaks: TTS must play through with no barge-in (a false
trigger check). Nothing is kept after the run.
"""
from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import aec_test
import handsfree
import ll_stt
from ll_stt import Settings

ANNOUNCEMENT = ("Here is the summary of the release. The build passed on all three platforms, the migration "
                "finished in four minutes, and two warnings were reported by the linter. The next step is to "
                "tag the release candidate and notify the reviewers, after which the staging rollout can begin.")
NOT_ADDRESSED = "That was my neighbour at the door."
PROMPT = "open the build log and show me the failing test"
PID_FILE = "/tmp/ll-tts-playing.aec-test.pid"


def run(s: Settings, args, models: list[str]) -> int:
    if handsfree.running_pid(s):
        raise ll_stt.SttError("busy", "hands-free is on; turn it off for the test ('ll-stt handsfree off')")
    hs = copy.copy(s)
    hs.wake_mode, hs.barge_in, hs.aec, hs.model = "wake", "pause", "on", models[0]
    events: list[dict] = []
    lock = threading.Lock()

    def emit(ev: dict) -> None:
        with lock:
            events.append({**ev, "t": time.monotonic()})

    hf = handsfree.HandsFree(hs, emit=emit)
    hf.deliver = lambda text, ms: None  # nothing reaches a prompt from a test
    thread = threading.Thread(target=hf.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while time.time() < deadline and not any(e.get("state") == "listening" for e in events):
        time.sleep(0.1)
    listening = [e for e in events if e.get("state") == "listening"]
    if not listening or not listening[0].get("aec"):
        hf.stop_event.set()
        thread.join(10)
        print("Echo cancellation did not start; barge-in needs it." if not args.json else json.dumps({"error": "no_aec"}))
        return 1
    time.sleep(1.5)  # let the noise floor settle

    rounds = []
    with tempfile.TemporaryDirectory(prefix="ll-stt-barge-") as tmp:
        wav = Path(tmp) / "announcement.wav"
        aec_test.synthesize(ANNOUNCEMENT, wav)
        plan = [("not_addressed", NOT_ADDRESSED, "resumed"), ("prompt", f"Claude, {PROMPT}", "discarded")]
        speak = Path(s.piper_dir).expanduser() / "scripts" / "speak.sh" if s.piper_dir else None
        if speak and speak.is_file():
            plan.append(("hush", "Hush.", "dropped_current"))
        elif not args.json:
            print("(Skipping the 'hush' round: set LLSTT_PIPER_DIR to the claude-code-piper-tts checkout.)")
        if args.no_person:
            plan = [("nobody", "", "none")]
        for name, say, expect in plan:
            if not args.json:
                print(f"\nRound '{name}': " + (f"when the voice starts, interrupt it by saying:\n    {say}" if say
                                                 else "stay quiet; the announcement should play through"))
                time.sleep(1.5)
            mark = len(events)
            second = None
            if name == "hush":
                # Piper's own queue: two messages, serial mode, the second waits for the first.
                env = {**__import__("os").environ, "LLTTS_HOST": "aec-test-1", "LLTTS_MULTIPLEX": "serial"}
                player = subprocess.Popen(["bash", str(speak)], stdin=subprocess.PIPE, env=env)
                player.stdin.write(ANNOUNCEMENT.encode())
                player.stdin.close()
                # Queue the second only once the first is playing, or the shorter one,
                # synthesized sooner, would take the speakers first.
                first_pid = Path("/tmp/ll-tts-playing.aec-test-1.pid")
                for _ in range(200):
                    if ll_stt.pid_alive(ll_stt.read_pid(first_pid)):
                        break
                    time.sleep(0.05)
                second = subprocess.Popen(["bash", str(speak)], stdin=subprocess.PIPE,
                                          env={**env, "LLTTS_HOST": "aec-test-2"})
                second.stdin.write(b"This is the next message, and it should still play.")
                second.stdin.close()
            else:
                player = subprocess.Popen(["afplay", str(wav)])
                Path(PID_FILE).write_text(f"{player.pid}\n")
            started = time.monotonic()
            result = {"round": name, "expected": expect}
            try:
                end = None
                while time.monotonic() - started < 40:
                    with lock:
                        new = events[mark:]
                    end = next((e for e in new if e["event"] == "barge_in_end"), None)
                    if end or player.poll() is not None and not any(e["event"] == "barge_in" for e in new):
                        break
                    time.sleep(0.05)
                time.sleep(1.0)
                with lock:
                    new = events[mark:]
                speech = next((e for e in new if e["event"] == "speech_start"), None)
                barge = next((e for e in new if e["event"] == "barge_in"), None)
                utter = next((e for e in new if e["event"] == "utterance"), None)
                result["barge_in"] = bool(barge)
                if speech and barge:
                    # The VAD declares speech min_speech after its onset; the pause follows that.
                    detect = (barge["t"] - speech["t"]) * 1000
                    result["pause_after_detection_ms"] = round(detect)
                    result["pause_after_onset_ms"] = round(detect + hs.hf_min_speech * 1000)
                if end:
                    result["action"] = end["action"]
                    result["held_ms"] = end["held_ms"]
                if utter:
                    result["wer"] = round(handsfree.wer(PROMPT, utter["text"]), 3)
                    result["text"] = utter["text"]
                if expect == "dropped_current":
                    result["control"] = next((e["action"] for e in new if e["event"] == "control"), None)
                    try:
                        player.wait(10)
                        result["tts_stopped"] = True
                    except subprocess.TimeoutExpired:
                        result["tts_stopped"] = False
                    t_next = time.monotonic()
                    # The next message plays in full: speak.sh takes a few seconds and exits 0.
                    result["next_played"] = second.wait(60) == 0 and time.monotonic() - t_next > 1.5
                    result["ok"] = (result.get("action") == expect and result["control"] == "hush" and result["next_played"])
                elif expect == "resumed":
                    result["resumed_and_finished"] = player.wait(60) == 0
                elif expect == "discarded":
                    time.sleep(0.5)
                    result["tts_stopped"] = player.poll() is not None
                else:
                    result["played_through"] = player.wait(60) == 0 and not barge
                if "ok" not in result:
                    result["ok"] = (result.get("action") == expect) if expect != "none" else result["played_through"]
            finally:
                for proc in (player, second):
                    if proc is not None and proc.poll() is None:
                        subprocess.run(["kill", "-CONT", str(proc.pid)])
                        proc.terminate()
                Path(PID_FILE).unlink(missing_ok=True)
            rounds.append(result)
            if not args.json:
                bits = [f"barge-in {'yes' if result['barge_in'] else 'no'}"]
                if "pause_after_onset_ms" in result:
                    bits.append(f"paused ~{result['pause_after_onset_ms']} ms after you started "
                                f"({result['pause_after_detection_ms']} ms after detection)")
                if "action" in result:
                    bits.append(f"{result['action']} after {result['held_ms']} ms")
                if "next_played" in result:
                    bits.append(f"control {result.get('control')}, next message {'played' if result['next_played'] else 'did NOT play'}")
                if "wer" in result:
                    bits.append(f"WER {result['wer']:.0%} ('{result['text']}')")
                print(f"  {'OK ' if result['ok'] else 'BAD'} " + ", ".join(bits))
    hf.stop_event.set()
    if hf.capture:
        hf.capture.stop()
    thread.join(15)
    if args.json:
        print(json.dumps({"model": models[0], "rounds": rounds}))
    return 0 if all(r["ok"] for r in rounds) else 1
