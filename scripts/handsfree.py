"""Hands-free (full-duplex) listening: continuous capture, utterance segmentation,
echo cancellation, barge-in over Piper TTS, and a wake-word gate.

    capture (Swift helper with macOS voice processing = AEC, or ffmpeg/sox)
        -> Segmenter (energy VAD: speech start / utterance end)
        -> barge-in: speech while TTS plays stops Piper and holds its audio lock
        -> whisper.cpp (the warm local server when it is up)
        -> wake-word gate ("Claude, ..." unless the gate is 'always')
        -> inbox/<seq>.json for the Claude Code plugin, and stdout events

Without echo cancellation it falls back to half duplex: microphone audio is
discarded while TTS is speaking (and briefly after), so Piper's speech is never
transcribed, at the cost of no barge-in.

Privacy: on only when asked; pauses (microphone closed) while the screen is
locked or a pause file exists; ends at a hard maximum session length. Nothing
leaves the machine. Transcript text is never logged; an accepted utterance is
written to a private (0700) inbox only until the plugin acknowledges it, and
utterances the gate rejects are never written anywhere.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import ll_stt
from ll_stt import FRAME_BYTES, FRAME_SAMPLES, RATE, Settings, SttError

FRAME_SECONDS = FRAME_SAMPLES / RATE


# ------------------------------------------------------------- segmentation --

class Segmenter:
    """Energy VAD over 30 ms frames.

    feed() returns a list of events: ("start", None) once speech has lasted
    min_speech seconds, and ("end", pcm) when end_silence seconds of quiet follow
    it (or ("end", pcm) early at max_utterance). pcm includes preroll seconds of
    audio before the speech and the trailing silence trimmed to 0.3 s.
    """

    def __init__(self, speech_db=-45.0, margin_db=10.0, min_speech=0.25, end_silence=0.8,
                 max_utterance=30.0, preroll=0.3):
        self.speech_db = speech_db
        self.margin_db = margin_db
        self.min_frames = max(1, round(min_speech / FRAME_SECONDS))
        self.end_frames = max(1, round(end_silence / FRAME_SECONDS))
        self.max_frames = max(self.min_frames + 1, round(max_utterance / FRAME_SECONDS))
        self.pre_frames = max(0, round(preroll / FRAME_SECONDS))
        self.reset()

    def reset(self) -> None:
        self.noise: float | None = None
        self._calib: list[float] = []
        self.history: list[bytes] = []
        self.active = False
        self.voiced_run = 0
        self.quiet_run = 0
        self.frames: list[bytes] = []

    @property
    def threshold(self) -> float:
        return max(self.speech_db, (self.noise if self.noise is not None else -120.0) + self.margin_db)

    def feed(self, frame: bytes) -> list[tuple[str, bytes | None]]:
        db, _ = ll_stt.frame_db(frame)
        if self.noise is None:
            self._calib.append(db)
            if len(self._calib) >= 10:
                self.noise = sorted(self._calib)[len(self._calib) // 2]
        # Nothing counts as speech until the room's noise floor is measured (300 ms).
        voiced = self.noise is not None and db > self.threshold
        events: list[tuple[str, bytes | None]] = []
        if not self.active:
            self.history.append(frame)
            if voiced:
                self.voiced_run += 1
            else:
                self.voiced_run = 0
                if self.noise is not None:
                    self.noise = 0.95 * self.noise + 0.05 * db
            keep = self.pre_frames + self.min_frames
            if len(self.history) > keep:
                self.history = self.history[-keep:]
            if self.voiced_run >= self.min_frames:
                self.active = True
                self.frames = list(self.history)
                self.history = []
                self.quiet_run = 0
                events.append(("start", None))
            return events
        self.frames.append(frame)
        self.quiet_run = 0 if voiced else self.quiet_run + 1
        if self.quiet_run >= self.end_frames or len(self.frames) >= self.max_frames:
            tail = max(0, self.quiet_run - round(0.3 / FRAME_SECONDS))
            pcm = b"".join(self.frames[: len(self.frames) - tail] if tail else self.frames)
            events.append(("end", pcm))
            self.active = False
            self.voiced_run = 0
            self.quiet_run = 0
            self.frames = []
        return events


# ---------------------------------------------------------------- wake word --

_FILLER = r"(?:(?:hey|hi|ok|okay|oh|so|um|uh)\W+)?"


def wake_prompt(words: list[str]) -> str:
    """The Whisper prompt that helps it hear the wake word.

    Whisper treats a prompt as text that came BEFORE the audio, so a bare "Claude," prompt made it leave the wake
    word out of the transcript ("this is a test message."), and every hands-free utterance was then ignored
    (2026-12-18). A complete sentence that names the assistant biases the spelling without being continued.
    """
    return f"The assistant's name is {words[0].strip().capitalize()}."


def wake_gate(text: str, words: list[str], mode: str = "wake") -> tuple[bool, str]:
    """Return (accepted, text to deliver).

    'always' accepts every non-empty utterance. 'wake' accepts one that starts
    with a wake word (case-insensitive, after an optional "hey"/"ok", with any
    punctuation after it) and delivers what follows. A wake word alone is
    accepted with empty text: the caller opens a follow-up window.
    """
    text = (text or "").strip()
    if not text:
        return False, ""
    if mode == "always":
        return True, text
    names = "|".join(re.escape(w.strip()) for w in words if w.strip())
    if not names:
        return True, text
    m = re.match(rf"^\W*{_FILLER}(?:{names})\b[\s,.:;!?-]*", text, re.I)
    if not m:
        return False, ""
    rest = text[m.end():].strip()
    if rest:
        rest = rest[0].upper() + rest[1:]
    return True, rest


# ------------------------------------------------------------- control words --

def _collapse(word: str) -> str:
    """Lowercase letters only, runs of a letter made one: Shhh, SSSH and S-H-H-H all become 'sh'."""
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z]", "", word.lower()))


def control_word(text: str, s: Settings) -> str:
    """'hush', 'mute', 'unmute', 'volume_down' or 'volume_up' when the WHOLE
    utterance is a control word or phrase, else ''.

    Allowed around it: a leading wake word (after an optional "hey"/"ok"), and
    "please" before or after. Anything more makes it an ordinary utterance, so
    "mute the build log warnings" stays a prompt.
    """
    toks = [w for w in re.findall(r"[a-z]+", (text or "").lower().replace("-", ""))]
    if toks and toks[0] in ("hey", "hi", "ok", "okay", "oh", "so"):
        toks = toks[1:]
    if toks and _collapse(toks[0]) in {_collapse(w) for w in s.wake_words}:
        toks = toks[1:]
    while toks and toks[0] == "please":
        toks = toks[1:]
    while toks and toks[-1] == "please":
        toks.pop()
    if not toks or len(toks) > 3:
        return ""
    for action, words in (("volume_down", s.control_volume_down), ("volume_up", s.control_volume_up),
                          ("unmute", s.control_unmute), ("mute", s.control_mute), ("hush", s.control_hush)):
        allowed = {_collapse(w) for w in words}
        if all(_collapse(tok) in allowed for tok in toks) or _collapse("".join(toks)) in allowed:
            return action
    return ""


def control_prompt(s: Settings) -> str:
    """A transcription prompt that teaches Whisper the control words' spellings."""
    words = [w.capitalize() for w in (s.control_hush[:4] + s.control_mute[:1] + s.control_unmute[:1])]
    lead = f"{s.wake_words[0].capitalize()}, " if s.wake_words else ""
    return lead + ". ".join(words) + "."


def piper_cmd(s: Settings, *args: str, wait: bool = True) -> bool:
    """Run Piper's bin/ll-tts-voice.sh; False when no Piper checkout is configured."""
    return piper_output(s, *args, wait=wait) is not None


def piper_output(s: Settings, *args: str, wait: bool = True) -> str | None:
    """Piper's bin/ll-tts-voice.sh output (stdout), or None when no Piper checkout is configured."""
    script = Path(s.piper_dir).expanduser() / "bin" / "ll-tts-voice.sh" if s.piper_dir else None
    if not script or not script.is_file():
        return None
    argv = ["bash", str(script), *args]
    if not wait:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return ""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=30).stdout
    except subprocess.TimeoutExpired:
        return ""


# ------------------------------------------------------------ pause checks --

def screen_locked_poll(helper: str) -> bool:
    if helper and os.access(helper, os.X_OK):
        try:
            out = subprocess.run([helper, "--screen-locked"], capture_output=True, text=True, timeout=3).stdout
            return out.strip() == "locked"
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        out = subprocess.run(["/usr/sbin/ioreg", "-n", "Root", "-d1"], capture_output=True, text=True, timeout=3).stdout
        return bool(re.search(r'"CGSSessionScreenIsLocked"\s*=\s*Yes', out))
    except (OSError, subprocess.TimeoutExpired):
        return False


def pause_file_present(paths: list[str]) -> str:
    for p in paths:
        if p and Path(p).expanduser().exists():
            return p
    return ""


# ------------------------------------------------------------------ capture --

class Capture:
    """A running microphone source: the Swift helper (AEC) or ffmpeg/sox (no AEC)."""

    def __init__(self, s: Settings, use_helper: bool, aec: bool):
        self.s = s
        self.kind = "helper" if use_helper else s.recorder_kind()
        self.aec = False
        self.screen_locked = False
        self.ready = threading.Event()
        self.error = ""
        if use_helper:
            argv = [s.capture_helper, "--aec", "on" if aec else "off"]
        else:
            argv = ll_stt.recorder_argv(s)
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     start_new_session=True)
        threading.Thread(target=self._events, daemon=True).start()
        if not use_helper:
            self.ready.set()

    def _events(self) -> None:
        for raw in self.proc.stderr:
            line = raw.decode(errors="replace").strip()
            if self.kind != "helper":
                if line:
                    self.error = line[-200:]
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("event")
            if kind == "ready":
                self.aec = bool(ev.get("aec"))
                self.ready.set()
            elif kind == "screen":
                self.screen_locked = bool(ev.get("locked"))
            elif kind == "error":
                self.error = str(ev.get("message", ""))[:200]
                self.ready.set()
            elif kind == "restarted":
                ll_stt.log(self.s, f"capture helper restarted: {ev.get('reason')}")

    def read(self) -> bytes:
        return self.proc.stdout.read(FRAME_BYTES) or b""

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ---------------------------------------------------------------- TTS state --

def tts_speaking(s: Settings) -> bool:
    """Is Piper speaking? Its lock held by another host, or one of its players alive."""
    owner = ll_stt.read_pid(s.tts_lock / "pid")
    if owner and owner != os.getpid() and ll_stt.pid_alive(owner):
        try:
            if (s.tts_lock / "host").read_text().strip() != "stt":
                return True
        except OSError:
            return True
    for pid_file in ll_stt.glob.glob(s.tts_pid_glob):
        if ll_stt.pid_alive(ll_stt.read_pid(Path(pid_file))):
            return True
    return False


def stop_tts(s: Settings) -> str:
    """Barge-in: Piper's own stop command when its checkout is known, else stop its players."""
    piper = Path(s.piper_dir).expanduser() / "bin" / "ll-tts-voice.sh" if s.piper_dir else None
    if piper and piper.is_file():
        subprocess.run(["bash", str(piper), "stop"], capture_output=True, timeout=10)
        return "piper-stop"
    ll_stt.TtsLock(s).stop_players()
    return "players"


def playing_players(s: Settings) -> list[int]:
    """Piper's audio players that are alive now, from its per-host pid files."""
    pids = []
    for pid_file in ll_stt.glob.glob(s.tts_pid_glob):
        pid = ll_stt.read_pid(Path(pid_file))
        if pid and ll_stt.pid_alive(pid) and _comm(pid) in ll_stt.PLAYERS:
            pids.append(pid)
    return pids


def _comm(pid: int) -> str:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return os.path.basename(out.strip())


def _signal(pid: int, sig: int) -> bool:
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def output_volume() -> int | None:
    try:
        out = subprocess.run(["osascript", "-e", "output volume of (get volume settings)"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        return int(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def set_output_volume(level: int) -> None:
    try:
        subprocess.run(["osascript", "-e", f"set volume output volume {int(level)}"], capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


class BargeIn:
    """One interruption of TTS while the person speaks.

    pause: SIGSTOP Piper's playing afplay (it goes silent within ~100 ms); when the
           utterance is decided, a prompt (it passed the wake word) discards the
           rest, anything else SIGCONTs it, so it resumes where it stopped.
    duck:  lower the output volume instead, then restore it (and discard on a prompt).
    stop:  stop TTS at once, as soon as speech starts.

    Safety: a paused player is resumed after LLSTT_BARGE_IN_TIMEOUT seconds whatever
    happens; every exit path (shutdown, pause conditions, errors) resumes; the
    paused pids are recorded so the next start resumes them if this process died.
    """

    def __init__(self, s: Settings, clock, emit, record: Path, volume_get=output_volume, volume_set=set_output_volume):
        self.s, self.clock, self.emit, self.record = s, clock, emit, record
        self.volume_get, self.volume_set = volume_get, volume_set
        self.active = False
        self.mode = ""
        self.pids: list[int] = []
        self.volume: int | None = None
        self.started = 0.0
        self.token = 0
        self._last_poll = 0.0
        # The main loop (begin, poll) and the transcription worker (settle) both act on
        # the paused players; one at a time, or a poll could re-pause what settle resumed.
        self._mutex = threading.RLock()

    def _save(self) -> None:
        if self.active:
            self.record.write_text(json.dumps({"pids": self.pids, "volume": self.volume}))
        else:
            self.record.unlink(missing_ok=True)

    def recover(self) -> None:
        """Resume what a previous, killed process left paused."""
        try:
            data = json.loads(self.record.read_text())
        except (OSError, ValueError):
            return
        for pid in data.get("pids", []):
            if ll_stt.pid_alive(pid) and _comm(pid) in ll_stt.PLAYERS:
                _signal(pid, signal.SIGCONT)
        if data.get("volume") is not None:
            self.volume_set(data["volume"])
        self.record.unlink(missing_ok=True)
        ll_stt.log(self.s, "resumed TTS left paused by an earlier session")

    def begin(self, mode: str) -> None:
        with self._mutex:
            self._begin(mode)

    def _begin(self, mode: str) -> None:
        start = time.monotonic()
        if mode == "stop":
            how = stop_tts(self.s)
            self.emit({"event": "barge_in", "how": "stop", "via": how, "pause_ms": int((time.monotonic() - start) * 1000)})
            return
        self.active, self.mode, self.started, self.pids = True, mode, self.clock(), []
        self.token += 1
        if mode == "duck":
            self.volume = self.volume_get()
            if self.volume is not None:
                self.volume_set(max(1, self.volume * self.s.duck_level // 100))
            self.pids = playing_players(self.s)
        else:
            self._pause_new()
        self._save()
        self.emit({"event": "barge_in", "how": mode, "players": len(self.pids), "pause_ms": int((time.monotonic() - start) * 1000)})
        ll_stt.log(self.s, f"barge-in: {mode} ({len(self.pids)} player(s))")

    def _pause_new(self) -> None:
        for pid in playing_players(self.s):
            if pid not in self.pids and _signal(pid, signal.SIGSTOP):
                self.pids.append(pid)

    def poll(self) -> None:
        """While the person still talks: pause a player that started meanwhile; enforce the timeout."""
        with self._mutex:
            self._poll()

    def _poll(self) -> None:
        if not self.active:
            return
        now = self.clock()
        if now - self.started >= self.s.barge_in_timeout:
            self._settle(False, "timeout")
            return
        if self.mode == "pause" and now - self._last_poll >= 0.15:
            self._last_poll = now
            before = len(self.pids)
            self._pause_new()
            if len(self.pids) != before:
                self._save()

    def settle(self, prompt: bool, why: str, current_only: bool = False) -> None:
        with self._mutex:
            self._settle(prompt, why, current_only)

    def _settle(self, prompt: bool, why: str, current_only: bool = False) -> None:
        if not self.active:
            return
        alive = [p for p in self.pids if ll_stt.pid_alive(p)]
        if prompt:
            action = "dropped_current" if current_only else "discarded"
            # A prompt ends Piper's whole reply (its stop clears the queue too); a hush
            # ends only the message playing now, and the queue carries on.
            if not current_only and self.s.piper_dir and (Path(self.s.piper_dir).expanduser() / "bin" / "ll-tts-voice.sh").is_file():
                stop_tts(self.s)
            for pid in alive:  # a stopped process acts on SIGTERM only once continued
                _signal(pid, signal.SIGTERM)
                _signal(pid, signal.SIGCONT)
        else:
            action = "resumed" if alive else "gone"
            for pid in alive:
                _signal(pid, signal.SIGCONT)
        if self.volume is not None:
            self.volume_set(self.volume)
        held_ms = int((self.clock() - self.started) * 1000)
        self.emit({"event": "barge_in_end", "action": action, "why": why, "held_ms": held_ms,
                   "players": len(self.pids), "exited": len(self.pids) - len(alive)})
        ll_stt.log(self.s, f"barge-in {action} ({why}) after {held_ms} ms")
        self.active, self.pids, self.volume, self.mode = False, [], None, ""
        self._save()


# ----------------------------------------------------------------- session --

class HandsFree:
    def __init__(self, s: Settings, emit=None, capture_factory=None, transcribe=None, clock=time.time):
        self.s = s
        self.emit_cb = emit or (lambda ev: None)
        self.capture_factory = capture_factory or (lambda use_helper, aec: Capture(s, use_helper, aec))
        self.transcribe = transcribe or self._transcribe
        self.clock = clock
        self.run_dir = ll_stt.private_dir(s.run_dir)
        self.inbox = ll_stt.private_dir(self.run_dir / "inbox")
        self.state_path = self.run_dir / "handsfree.json"
        self.seg = Segmenter(s.speech_db, s.speech_margin_db, s.hf_min_speech, s.hf_end_silence, s.max_seconds)
        self.stop_event = threading.Event()
        self.lock = ll_stt.TtsLock(s)
        self.jobs: queue.Queue = queue.Queue()
        self.seq = 0
        self.started = clock()
        self.ends_at = self.started + s.hf_max_minutes * 60
        self.followup_until = 0.0
        self.state = {}
        self.capture: Capture | None = None
        self.half_mute_until = 0.0
        self.counts = {"utterances": 0, "accepted": 0, "ignored": 0, "barge_ins": 0}
        self.barge = BargeIn(s, clock, self.emit, self.run_dir / "barge_in.json")

    # -- outputs
    def emit(self, ev: dict) -> None:
        self.emit_cb({**ev, "ts": round(time.time(), 3)} if self.s.hf_timestamps else ev)

    def write_state(self, **changes) -> None:
        self.state.update(changes)
        self.state.update({"pid": os.getpid(), "started": int(self.started), "ends_at": int(self.ends_at),
                           "wake": self.s.wake_mode, "wake_words": self.s.wake_words, **self.counts})
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state_path)

    def deliver(self, text: str, latency_ms: int) -> None:
        self.seq += 1
        path = self.inbox / f"{int(self.clock() * 1000)}-{self.seq:04d}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"text": text, "latency_ms": latency_ms, "at": int(self.clock())}, fh)

    def sweep_inbox(self, max_age: float = 120.0) -> None:
        """Delete acknowledged utterances, and any the plugin never collected within max_age."""
        now = time.time()
        for f in list(self.inbox.iterdir()):
            if f.suffix == ".ack":
                (self.inbox / (f.stem + ".json")).unlink(missing_ok=True)
                f.unlink(missing_ok=True)
            elif f.suffix == ".json":
                try:
                    if now - f.stat().st_mtime > max_age:
                        f.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass  # its ack, earlier in this listing, already removed it

    # -- transcription worker
    def _transcribe(self, pcm: bytes) -> dict:
        with tempfile.TemporaryDirectory(prefix="ll-stt-hf-", dir=self.run_dir) as tmp:
            wav = Path(tmp) / "utterance.wav"
            ll_stt.write_wav(wav, pcm)
            if self.s.controls and len(pcm) / 2 / RATE <= self.s.control_prompt_seconds:
                prompt = control_prompt(self.s)  # a short utterance may be a control word
            elif self.s.wake_mode == "wake" and self.s.wake_words:
                prompt = wake_prompt(self.s.wake_words)
            else:
                prompt = ""
            return ll_stt.transcribe_file(self.s, wav, prompt=prompt)

    def worker(self) -> None:
        while True:
            job = self.jobs.get()
            if job is None:
                return
            pcm, ended, token = job if len(job) == 3 else (*job, 0)
            try:
                result = self.transcribe(pcm)
            except Exception as err:  # noqa: BLE001 - never leave TTS paused on a failure
                self._settle_for(token, False, "error")
                if isinstance(err, SttError):
                    self.emit({"event": "error", "code": err.code, "message": err.message})
                else:
                    self.emit({"event": "error", "code": "transcription_failed", "message": type(err).__name__})
                continue
            latency = int((self.clock() - ended) * 1000)
            self.handle_text(result.get("text", ""), latency, token)

    def _settle_for(self, token: int, prompt: bool, why: str) -> None:
        if token and self.barge.active and self.barge.token == token:
            self.barge.settle(prompt, why)

    def handle_text(self, text: str, latency_ms: int, token: int = 0) -> None:
        self.counts["utterances"] += 1
        mode = self.s.wake_mode
        if mode == "wake" and self.clock() < self.followup_until:
            mode = "always"  # the wake word alone opened a follow-up window
        action = control_word(text, self.s) if self.s.controls else ""
        if action:
            self.control(action, token)
            return
        accepted, out = wake_gate(text, self.s.wake_words, mode)
        # The interruption this utterance caused: a prompt (wake word passed) discards
        # the paused speech, anything else lets it carry on.
        self._settle_for(token, accepted, "prompt" if accepted else ("not_addressed" if text.strip() else "empty"))
        if not accepted:
            self.counts["ignored"] += 1
            # Only the fact, never the words, of an utterance without the wake word.
            self.emit({"event": "ignored", "reason": "no_wake_word" if text.strip() else "empty", "latency_ms": latency_ms})
            self.write_state()
            return
        if not out:
            self.followup_until = self.clock() + self.s.hf_followup_seconds
            self.emit({"event": "wake", "latency_ms": latency_ms})
            self.write_state()
            return
        self.followup_until = 0.0
        self.counts["accepted"] += 1
        self.deliver(out, latency_ms)
        self.emit({"event": "utterance", "text": out, "latency_ms": latency_ms})
        self.write_state()

    def control(self, action: str, token: int) -> None:
        """A control word: act on Piper, never deliver it as a prompt."""
        self.counts["controls"] = self.counts.get("controls", 0) + 1
        ll_stt.log(self.s, f"control: {action}")  # the action only, never the transcript
        ok = True
        if action == "hush":
            if token and self.barge.active and self.barge.token == token:
                self.barge.settle(True, "hush", current_only=True)
            else:
                for pid in playing_players(self.s):  # not paused (barge-in off or stop): end what plays
                    _signal(pid, signal.SIGTERM)
        elif action == "mute":
            ok = piper_cmd(self.s, "mute")  # Piper's mute also stops what is speaking
            self._settle_for(token, True, "mute")
        elif action == "unmute":
            self._settle_for(token, False, "unmute")
            ok = piper_cmd(self.s, "unmute")
            if ok:
                piper_cmd(self.s, "say", self.s.control_unmute_reply, wait=False)
        elif action in ("volume_down", "volume_up"):
            # Piper's own playback volume (never the system volume); the confirmation
            # is spoken at the new level, so it is also how it sounds.
            self._settle_for(token, False, action)
            out = piper_output(self.s, "volume", "down" if action == "volume_down" else "up")
            ok = out is not None
            if ok:
                m = re.search(r"(\d+)%", piper_output(self.s, "volume") or out or "")
                if m:
                    piper_cmd(self.s, "say", self.s.control_volume_reply.format(percent=m.group(1)), wait=False)
        if not ok:
            self._settle_for(token, False, "control_unavailable")
            self.emit({"event": "error", "code": "piper_dir_missing",
                       "message": f"'{action}' needs LLSTT_PIPER_DIR (the claude-code-piper-tts checkout)"})
        self.emit({"event": "control", "action": action, "ok": ok})
        self.write_state()

    # -- pause conditions
    def pause_reason(self, last_lock_poll: list) -> str:
        if self.clock() >= self.ends_at:
            return "max_session"
        f = pause_file_present(self.s.pause_files)
        if f:
            return "pause_file"
        if self.capture is not None and self.capture.kind == "helper":
            if self.capture.screen_locked:
                return "screen_locked"
        elif self.clock() - last_lock_poll[0] >= 2.0:
            last_lock_poll[0] = self.clock()
            last_lock_poll[1] = screen_locked_poll(self.s.capture_helper)
        if last_lock_poll[1] and (self.capture is None or self.capture.kind != "helper"):
            return "screen_locked"
        return ""

    def open_capture(self) -> None:
        aec_pref = self.s.aec
        helper_ok = bool(self.s.capture_helper) and os.access(self.s.capture_helper, os.X_OK)
        if aec_pref == "on" and not helper_ok:
            raise SttError("aec_unavailable", "LLSTT_AEC=on but the capture helper is not built; run 'll-stt build-helper'")
        use_helper = helper_ok and aec_pref != "off"
        cap = self.capture_factory(use_helper, aec_pref != "off")
        cap.ready.wait(10)
        if use_helper and (cap.error or not cap.aec):
            if aec_pref == "on":
                cap.stop()
                raise SttError("aec_unavailable", f"echo cancellation is unavailable: {cap.error or 'voice processing refused'}")
            if cap.error:
                ll_stt.log(self.s, f"capture helper failed ({cap.error}); falling back to {self.s.recorder_kind()} without AEC")
                cap.stop()
                cap = self.capture_factory(False, False)
                cap.ready.wait(5)
        self.capture = cap
        duplex = "full" if cap.aec else "half"
        self.write_state(on=True, state="listening", reason="", aec=cap.aec, duplex=duplex, capture=cap.kind)
        self.emit({"event": "state", "state": "listening", "aec": cap.aec, "duplex": duplex, "capture": cap.kind})

    def close_capture(self) -> None:
        if self.capture:
            self.capture.stop()
            self.capture = None
        if self.seg.active:
            self.barge.settle(False, "interrupted")  # that utterance is dropped
        self.seg.reset()
        self.lock.release()

    # -- main loop
    def run(self) -> str:
        self.worker_thread = threading.Thread(target=self.worker, daemon=True)
        self.worker_thread.start()
        self.barge.recover()
        last_lock_poll = [0.0, False]
        last_check = 0.0
        reason = ""
        paused = ""
        try:
            while not self.stop_event.is_set():
                now = self.clock()
                if now - last_check >= 1.0 or self.capture is None:
                    last_check = now
                    self.sweep_inbox()
                    why = self.pause_reason(last_lock_poll)
                    if why == "max_session":
                        reason = "max_session"
                        break
                    if why and not paused:
                        self.close_capture()
                        paused = why
                        self.write_state(on=True, state="paused", reason=why)
                        self.emit({"event": "state", "state": "paused", "reason": why})
                    elif not why and (paused or self.capture is None):
                        paused = ""
                        self.open_capture()
                    if paused:
                        self.barge.poll()
                        self.stop_event.wait(1.0)
                        continue
                frame = self.capture.read()
                if len(frame) < FRAME_BYTES:
                    if self.stop_event.is_set():
                        break
                    ll_stt.log(self.s, f"capture ended ({self.capture.error or 'no data'}); reopening")
                    self.close_capture()
                    self.stop_event.wait(1.0)
                    continue
                self.on_frame(frame)
        finally:
            self.close_capture()
            self.jobs.put(None)
            self.worker_thread.join(60)  # finish the utterance already captured
            self.barge.settle(False, "shutdown")
            for f in self.inbox.iterdir():
                f.unlink(missing_ok=True)
            self.write_state(on=False, state="off", reason=reason or "stopped")
            self.emit({"event": "state", "state": "off", "reason": reason or "stopped"})
        return reason or "stopped"

    def on_frame(self, frame: bytes) -> None:
        aec = bool(self.capture and self.capture.aec)
        if not aec:
            # Half duplex: the mic is deaf while TTS speaks and for a moment after.
            if tts_speaking(self.s):
                self.half_mute_until = self.clock() + self.s.hf_tts_tail
            if self.clock() < self.half_mute_until:
                if self.seg.active or self.seg.history:
                    self.seg.reset()
                return
        self.barge.poll()
        for kind, pcm in self.seg.feed(frame):
            if kind == "start":
                self.on_speech_start(aec)
            elif kind == "end":
                self.lock.release()
                self.jobs.put((pcm, self.clock(), self.barge.token if self.barge.active else 0))
                self.emit({"event": "speech_end", "seconds": round(len(pcm) / 2 / RATE, 2)})

    def on_speech_start(self, aec: bool) -> None:
        self.emit({"event": "speech_start"})
        if aec and self.s.barge_in != "off" and not self.barge.active and tts_speaking(self.s):
            self.counts["barge_ins"] += 1
            self.barge.begin(self.s.barge_in)
        # Hold Piper's lock while the person talks, so new speech waits for them.
        if self.s.tts_policy != "ignore":
            self._try_lock()

    def _try_lock(self) -> None:
        lock = self.s.tts_lock
        try:
            lock.mkdir()
        except FileExistsError:
            owner = ll_stt.read_pid(lock / "pid")
            if owner and not ll_stt.pid_alive(owner):
                shutil.rmtree(lock, ignore_errors=True)
                return self._try_lock()
            return
        except OSError:
            return
        (lock / "pid").write_text(f"{os.getpid()}\n")
        (lock / "host").write_text("stt\n")
        self.lock.held = True


# ----------------------------------------------------------------- control --

def pid_file(s: Settings) -> Path:
    return ll_stt.private_dir(s.run_dir) / "handsfree.pid"


def running_pid(s: Settings) -> int:
    pid = ll_stt.read_pid(pid_file(s))
    return pid if pid and ll_stt.pid_alive(pid) else 0


def run_foreground(s: Settings, as_json: bool) -> int:
    if running_pid(s) and running_pid(s) != os.getpid():
        raise SttError("busy", "hands-free listening is already on; 'll-stt handsfree off' first")
    pid_file(s).write_text(f"{os.getpid()}\n")
    if s.autostart and s.whisper_server and not ll_stt.server_health(s):
        try:
            ll_stt.server_start(s)
        except SttError as err:
            ll_stt.log(s, f"server did not start ({err.code}); transcribing with whisper-cli")

    def emit(ev: dict) -> None:
        if as_json:
            print(json.dumps(ev), flush=True)
        elif ev["event"] == "utterance":
            print(ev["text"], flush=True)
        elif ev["event"] == "state":
            extra = f" ({ev.get('duplex')} duplex, capture {ev.get('capture')})" if ev["state"] == "listening" else ""
            print(f"[{ev['state']}{': ' + ev['reason'] if ev.get('reason') else ''}{extra}]", flush=True)

    hf = HandsFree(s, emit=emit)

    def on_signal(*_):
        hf.stop_event.set()
        if hf.capture:
            hf.capture.stop()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    ll_stt.log(s, f"hands-free on: wake={s.wake_mode}, aec={s.aec}, max {s.hf_max_minutes:g} min")
    try:
        reason = hf.run()
    finally:
        if ll_stt.read_pid(pid_file(s)) == os.getpid():
            pid_file(s).unlink(missing_ok=True)
    ll_stt.log(s, f"hands-free off ({reason}): {hf.counts['utterances']} utterances, {hf.counts['accepted']} accepted")
    return 0


def turn_on(s: Settings) -> dict:
    if running_pid(s):
        return status(s)
    logf = open(s.log_path, "ab")
    subprocess.Popen([sys.executable, "-I", str(Path(ll_stt.__file__).resolve()), "handsfree", "run"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=logf, start_new_session=True,
                     cwd=str(ll_stt.PROJECT_DIR))
    deadline = time.time() + 20
    while time.time() < deadline:
        time.sleep(0.2)
        st = status(s)
        if st.get("on") and st.get("state") in ("listening", "paused"):
            return st
        if not running_pid(s) and time.time() > deadline - 18:
            break  # it exited; the state file says why
    return status(s)


def turn_off(s: Settings) -> bool:
    pid = running_pid(s)
    if not pid:
        return False
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not ll_stt.pid_alive(pid):
            break
        time.sleep(0.1)
    return True


def status(s: Settings) -> dict:
    path = s.run_dir / "handsfree.json"
    try:
        st = json.loads(path.read_text())
    except (OSError, ValueError):
        st = {"on": False, "state": "off"}
    if st.get("on") and not running_pid(s):
        st.update(on=False, state="off", reason=st.get("reason") or "exited")
    return st


# ------------------------------------------------------------- measurement --

def words_of(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def wer(reference: str, hypothesis: str, free_insertions: set[str] | frozenset = frozenset()) -> float:
    """Word error rate: word-level edit distance over the reference length.

    Inserted words in free_insertions cost nothing, so leaked echo words do not count
    against the person's phrase (echo leakage is measured separately). Removing such
    words from the transcript instead would also delete the phrase's own "the" and
    "and" and report errors that are not there.
    """
    ref, hyp = words_of(reference), words_of(hypothesis)
    if not ref:
        return 0.0 if not [w for w in hyp if w not in free_insertions] else 1.0
    prev = [0]
    for h in hyp:
        prev.append(prev[-1] + (0 if h in free_insertions else 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            ins = 0 if h in free_insertions else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + ins, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def leaked(echo: str, hypothesis: str, spoken: str = "") -> float:
    """Share of the echo sentence's distinct words that appear in the transcript.

    Words the person also said (`spoken`) are left out on both sides, or a phrase's
    own "the" and "and" would count as leaked echo.
    """
    own = set(words_of(spoken))
    e = set(words_of(echo)) - own
    return len(e & (set(words_of(hypothesis)) - own)) / len(e) if e else 0.0
