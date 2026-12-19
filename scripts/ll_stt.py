#!/usr/bin/env python3
"""ll-stt: local speech to text with whisper.cpp.

Standard library only. Run it through bin/ll-stt, which sources the user config
(~/.config/ll-stt/config.sh) first so every setting is an LLSTT_* environment
variable by the time this module reads it.

Audio never leaves the machine: recording is a local ffmpeg or sox process,
transcription is a local whisper.cpp process, and the HTTP server binds a
loopback address only.
"""
from __future__ import annotations

import argparse
import array
import glob
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
MANIFEST_PATH = Path(os.environ.get("LLSTT_MANIFEST") or PROJECT_DIR / "models" / "manifest.json")

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NOTHING_HEARD, EXIT_CANCELLED = 0, 1, 2, 3, 4

RATE = 16000
FRAME_SAMPLES = 480  # 30 ms at 16 kHz
FRAME_BYTES = FRAME_SAMPLES * 2
PLAYERS = {"afplay", "ffplay", "aplay", "paplay", "play"}
MODES = ("draft", "send")
TTS_POLICIES = ("stop", "wait", "ignore")
LISTEN_UNTIL = ("silence", "stop")


class SttError(Exception):
    """An error with a stable code, shown to people and returned as JSON."""

    def __init__(self, code: str, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


# ------------------------------------------------------------------ settings --

def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _num(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _words(name: str, default: str) -> list[str]:
    return [w.strip() for w in _env(name, default).split(",") if w.strip()]


def load_manifest() -> dict:
    with open(MANIFEST_PATH, encoding="utf-8") as fh:
        return json.load(fh)


class Settings:
    def __init__(self) -> None:
        manifest = load_manifest()
        self.manifest = manifest
        self.config = Path(_env("LLSTT_CONFIG", "~/.config/ll-stt/config.sh")).expanduser()
        self.data_dir = Path(_env("LLSTT_DATA_DIR", "~/.local/share/ll-stt")).expanduser()
        self.models_dir = Path(_env("LLSTT_MODEL_DIR", str(self.data_dir / "models"))).expanduser()
        self.run_dir = self.data_dir / "run"
        self.model = _env("LLSTT_MODEL", manifest["default_model"])
        self.language = _env("LLSTT_LANGUAGE", "en")
        self.host = _env("LLSTT_HOST", "127.0.0.1")
        self.port = int(_num("LLSTT_PORT", 5112))
        self.mode = _env("LLSTT_MODE", "draft")
        self.listen_until = _env("LLSTT_LISTEN_UNTIL", "silence")
        self.max_seconds = max(1.0, _num("LLSTT_MAX_SECONDS", 30))
        self.silence_seconds = max(0.3, _num("LLSTT_SILENCE_SECONDS", 1.5))
        self.start_timeout = max(1.0, _num("LLSTT_START_TIMEOUT", 8))
        self.speech_db = _num("LLSTT_SPEECH_DB", -45)
        self.speech_margin_db = _num("LLSTT_SPEECH_MARGIN_DB", 10)
        self.recorder = _env("LLSTT_RECORDER", "auto")
        self.device = _env("LLSTT_INPUT_DEVICE", "default")
        self.ffmpeg_input = _env("LLSTT_FFMPEG_INPUT", "")
        self.tts_lock = Path(_env("LLSTT_TTS_LOCK_DIR", _env("LLTTS_LOCK_DIR", "/tmp/ll-tts-audio.lock")))
        self.tts_pid_glob = _env("LLSTT_TTS_PID_GLOB", "/tmp/ll-tts-playing.*.pid")
        self.tts_policy = _env("LLSTT_TTS_POLICY", "stop")
        self.tts_wait = max(1.0, _num("LLSTT_TTS_WAIT", 30))
        self.autostart = _env("LLSTT_SERVER_AUTOSTART", "true") == "true"
        self.max_upload = int(_num("LLSTT_MAX_UPLOAD_MB", 25) * 1024 * 1024)
        self.max_request_seconds = _num("LLSTT_MAX_REQUEST_SECONDS", 600)
        self.threads = _env("LLSTT_THREADS", "")
        self.whisper_cli = _env("LLSTT_WHISPER_CLI", shutil.which("whisper-cli") or "")
        self.whisper_server = _env("LLSTT_WHISPER_SERVER", shutil.which("whisper-server") or "")
        self.ffmpeg = _env("LLSTT_FFMPEG", shutil.which("ffmpeg") or "")
        self.sox_rec = _env("LLSTT_SOX_REC", shutil.which("rec") or "")
        self.log_path = Path(_env("LLSTT_LOG", "/tmp/ll-stt.log"))
        # Hands-free (full duplex).
        self.capture_helper = _env("LLSTT_CAPTURE_HELPER", str(self.data_dir / "bin" / "ll-stt-capture"))
        self.aec = _env("LLSTT_AEC", "auto")  # auto | on | off
        self.wake_mode = _env("LLSTT_WAKE", "wake")  # wake | always
        self.wake_words = [w.strip() for w in _env("LLSTT_WAKE_WORDS", "claude,claud").split(",") if w.strip()]
        # pause (SIGSTOP the TTS, then resume or discard) | stop | duck | off; true/false as pause/off.
        self.barge_in = {"true": "pause", "false": "off"}.get(_env("LLSTT_BARGE_IN", "pause"), _env("LLSTT_BARGE_IN", "pause"))
        if self.barge_in not in ("pause", "stop", "duck", "off"):
            self.barge_in = "pause"
        # Control words: the whole utterance (wake word and "please" allowed) is one of these.
        self.controls = _env("LLSTT_CONTROLS", "true") == "true"
        self.control_hush = _words("LLSTT_CONTROL_HUSH", "hush,shh,shush,quiet,ssh,ush,shash")
        self.control_mute = _words("LLSTT_CONTROL_MUTE", "mute")
        self.control_unmute = _words("LLSTT_CONTROL_UNMUTE", "unmute")
        self.control_unmute_reply = _env("LLSTT_CONTROL_UNMUTE_REPLY", "Voice on")
        self.control_volume_down = _words("LLSTT_CONTROL_VOLUME_DOWN", "volume lower,volume down,quieter,softer")
        self.control_volume_up = _words("LLSTT_CONTROL_VOLUME_UP", "volume higher,volume up,louder")
        self.control_volume_reply = _env("LLSTT_CONTROL_VOLUME_REPLY", "Volume {percent} percent")
        # Utterances up to this long are transcribed with the control words as a prompt.
        self.control_prompt_seconds = _num("LLSTT_CONTROL_PROMPT_SECONDS", 1.5)
        self.barge_in_timeout = max(1.0, _num("LLSTT_BARGE_IN_TIMEOUT", 30))
        self.duck_level = int(min(100, max(0, _num("LLSTT_DUCK_LEVEL", 20))))
        self.piper_dir = _env("LLSTT_PIPER_DIR", "")
        self.pause_files = [p.strip() for p in _env("LLSTT_PAUSE_FILES", "").split(",") if p.strip()]
        self.hf_max_minutes = max(1.0, _num("LLSTT_HF_MAX_MINUTES", 60))
        self.hf_end_silence = max(0.3, _num("LLSTT_HF_SILENCE_SECONDS", 1.0))
        self.hf_min_speech = max(0.06, _num("LLSTT_HF_MIN_SPEECH_SECONDS", 0.25))
        self.hf_followup_seconds = max(0.0, _num("LLSTT_HF_FOLLOWUP_SECONDS", 10))
        self.hf_timestamps = _env("LLSTT_HF_TIMESTAMPS", "false") == "true"
        self.hf_tts_tail = max(0.0, _num("LLSTT_HF_TTS_TAIL_SECONDS", 0.4))

    # -- derived
    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def model_info(self, name: str | None = None) -> dict | None:
        return self.manifest["models"].get(name or self.model)

    def model_path(self, name: str | None = None) -> Path:
        info = self.model_info(name)
        if not info:
            raise SttError("model_unknown", f"unknown model '{name or self.model}'. Run 'll-stt models' to see the options.")
        return self.models_dir / info["file"]

    def recorder_kind(self) -> str:
        if self.recorder == "ffmpeg":
            return "ffmpeg" if self.ffmpeg else ""
        if self.recorder == "sox":
            return "sox" if self.sox_rec else ""
        return "ffmpeg" if self.ffmpeg else ("sox" if self.sox_rec else "")


def log(s: Settings, message: str) -> None:
    # Never pass transcript text or audio here; sizes, durations and codes only.
    try:
        with open(s.log_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%H:%M:%S')}] ll-stt[{os.getpid()}]: {message}\n")
    except OSError:
        pass


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def check_loopback(host: str) -> None:
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise SttError("host_not_loopback", f"LLSTT_HOST must be a loopback address (got '{host}'); the server never listens beyond this machine.")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pid(path: Path) -> int:
    try:
        return int(path.read_text().strip() or "0")
    except (OSError, ValueError):
        return 0


# ------------------------------------------------------------------- config --

_VALUE = re.compile(r"^[A-Za-z0-9._:/@+-]+$")


def config_set(s: Settings, name: str, value: str, pattern: re.Pattern | None = None) -> None:
    """Write NAME=value into the user config, in the ': "${NAME:=value}"' style.

    That style lets an exported environment variable still override the file, the
    same convention as the Piper TTS project's config.sh. An existing line for NAME
    is updated in place and keeps its form: the ': "${NAME:=...}"' style or a plain
    'export NAME="..."' (whose trailing comment is kept). Later duplicates are dropped.
    """
    if not (pattern or _VALUE).match(value):
        raise SttError("invalid_value", f"refusing to write an unusual value for {name}")
    s.config.parent.mkdir(parents=True, exist_ok=True)
    text = s.config.read_text(encoding="utf-8") if s.config.exists() else "# ll-stt user config; see config.example.sh\n"
    default_style = re.compile(rf'^: "\$\{{{name}:=[^}}]*\}}".*$')
    export_style = re.compile(rf'^\s*(?:export\s+)?{name}=(?:"[^"]*"|\'[^\']*\'|[^\s#]*)(?P<rest>\s*#.*)?\s*$')
    # An apostrophe is not safe inside ': "${NAME:=...}"' (bash reads it as an open quote), so use a plain export.
    fresh = f'export {name}="{value}"' if "'" in value else f': "${{{name}:={value}}}"; export {name}'
    out: list[str] = []
    done = False
    for line in text.split("\n"):
        m = export_style.match(line)
        if default_style.match(line) or m:
            if done:
                continue
            done = True
            out.append(f'export {name}="{value}"{m.group("rest") or ""}' if m else fresh)
        else:
            out.append(line)
    text = "\n".join(out)
    if not done:
        text = text.rstrip("\n") + "\n" + fresh + "\n"
    s.config.write_text(text, encoding="utf-8")


MAX_WAKE_WORDS = 10
_WAKE_WORD = re.compile(r"^[^\W\d_]+(?:['-][^\W\d_]+)*$")
_WAKE_LIST = re.compile(r"^[^\W\d_'-](?:[^\W\d_'-]|['-]|,)*$")


def parse_wake_words(raw: str) -> list[str]:
    """Validate a comma list: 1-10 words of 2-24 letters (internal ' or -), lowercased, unique, order kept."""
    words: list[str] = []
    for part in raw.replace("\u2019", "'").split(","):
        w = part.strip().lower()
        if not w:
            continue
        if not 2 <= len(w) <= 24 or not _WAKE_WORD.match(w):
            raise SttError("usage", f"invalid wake word {part.strip()!r}: use 2-24 letters (an internal apostrophe or hyphen is fine)", EXIT_USAGE)
        if w not in words:
            words.append(w)
    if not words:
        raise SttError("usage", "give at least one wake word, e.g. claude,claud", EXIT_USAGE)
    if len(words) > MAX_WAKE_WORDS:
        raise SttError("usage", f"at most {MAX_WAKE_WORDS} wake words (got {len(words)})", EXIT_USAGE)
    return words


# ------------------------------------------------------------------- models --

def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def model_installed(s: Settings, name: str) -> bool:
    info = s.model_info(name)
    if not info:
        return False
    path = s.models_dir / info["file"]
    return path.is_file() and path.stat().st_size == info["bytes"]


def verified_marker(s: Settings, name: str) -> Path:
    return s.models_dir / f".{s.manifest['models'][name]['file']}.sha256"


def model_verified(s: Settings, name: str) -> bool:
    """Hash once, then trust a marker that records the hash and the file's size and mtime."""
    if not model_installed(s, name):
        return False
    info = s.model_info(name)
    path = s.models_dir / info["file"]
    marker = verified_marker(s, name)
    stamp = f"{info['sha256']} {path.stat().st_size} {int(path.stat().st_mtime)}"
    try:
        if marker.read_text().strip() == stamp:
            return True
    except OSError:
        pass
    if sha256_of(path) != info["sha256"]:
        return False
    marker.write_text(stamp + "\n")
    return True


def install_model(s: Settings, name: str, quiet: bool = False) -> Path:
    info = s.model_info(name)
    if not info:
        raise SttError("model_unknown", f"unknown model '{name}'. Run 'll-stt models' to see the options.")
    s.models_dir.mkdir(parents=True, exist_ok=True)
    path = s.models_dir / info["file"]
    if model_verified(s, name):
        if not quiet:
            print(f"{name} is installed and verified.")
        return path

    source = os.environ.get("LLSTT_MODEL_SOURCE_DIR", "")
    part = path.with_suffix(path.suffix + ".part")
    if source and (Path(source) / info["file"]).is_file():
        if not quiet:
            print(f"Copying {name} from {source}...")
        shutil.copyfile(Path(source) / info["file"], part)
    else:
        url = f"{s.manifest['base_url']}/{info['file']}"
        if not quiet:
            print(f"Downloading {name} ({info['bytes'] // 1_000_000} MB)...")
        curl = shutil.which("curl")
        if not curl:
            raise SttError("curl_missing", "curl is needed to download models")
        argv = [curl, "-fL", "--retry", "2", "-o", str(part), url]
        argv.insert(2, "-s" if quiet else "--progress-bar")
        if subprocess.call(argv) != 0:
            part.unlink(missing_ok=True)
            raise SttError("download_failed", f"download failed for {name}")

    # Fail closed: never install bytes that do not match the pinned revision.
    if sha256_of(part) != info["sha256"]:
        part.unlink(missing_ok=True)
        raise SttError("hash_mismatch", f"hash mismatch for {name}. Removed the download; refusing to install.")
    os.replace(part, path)
    verified_marker(s, name).unlink(missing_ok=True)
    model_verified(s, name)
    if not quiet:
        print(f"Verified {name} against the pinned revision {s.manifest['revision'][:12]}.")
    return path


def require_model(s: Settings, name: str) -> Path:
    if not model_installed(s, name):
        raise SttError("model_missing", f"model {name} is not installed. Run: ll-stt models install {name}")
    if not model_verified(s, name):
        raise SttError("hash_mismatch", f"model {name} does not match its pinned SHA-256. Reinstall it: ll-stt models install {name}")
    return s.model_path(name)


# ------------------------------------------------------------- transcription --

_NON_SPEECH = re.compile(r"\[\s*[A-Z_ ]+\s*\]|\(\s*(?:music|silence|inaudible|blank_audio)\s*\)", re.I)


def clean_text(text: str) -> str:
    """Drop whisper's non-speech markers ([BLANK_AUDIO], [MUSIC]) and tidy spaces."""
    text = _NON_SPEECH.sub(" ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def wav_info(path: Path) -> tuple[int, int, int, float] | None:
    try:
        with wave.open(str(path), "rb") as w:
            frames, rate = w.getnframes(), w.getframerate()
            return w.getnchannels(), w.getsampwidth(), rate, frames / float(rate or 1)
    except (wave.Error, EOFError, OSError):
        return None


def to_wav16k(s: Settings, src: Path, dst: Path) -> float:
    """Convert any input ffmpeg can decode into 16 kHz mono 16-bit WAV; return its seconds."""
    info = wav_info(src)
    if info and info[:3] == (1, 2, RATE):
        shutil.copyfile(src, dst)
        return info[3]
    if not s.ffmpeg:
        raise SttError("ffmpeg_missing", "ffmpeg is needed to convert audio that is not 16 kHz mono WAV")
    proc = subprocess.run(
        [s.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-vn", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", "-f", "wav", str(dst)],
        capture_output=True, timeout=120,
    )
    out = wav_info(dst)
    if proc.returncode != 0 or not out:
        raise SttError("audio_unreadable", "the audio could not be decoded")
    return out[3]


def language_for(s: Settings, model: str, requested: str | None) -> str:
    lang = (requested or s.language or "en").strip()
    lang = lang.split("-")[0].split("_")[0].lower() if lang != "auto" else "auto"
    if not re.fullmatch(r"[a-z]{2,3}|auto", lang):
        raise SttError("unsupported_language", f"language '{requested}' is not an ISO-639-1 code")
    info = s.model_info(model) or {}
    if info.get("english_only") and lang not in ("en", "auto"):
        raise SttError("unsupported_language", f"model {model} is English only; install a multilingual model for '{lang}'")
    if info.get("english_only"):
        lang = "en"
    return lang


def transcribe_cli(s: Settings, wav: Path, model: str, language: str, prompt: str = "", temperature: float | None = None) -> dict:
    if not s.whisper_cli:
        raise SttError("whisper_missing", "whisper-cli was not found. Install whisper.cpp (brew install whisper-cpp).")
    model_path = require_model(s, model)
    with tempfile.TemporaryDirectory(prefix="ll-stt-") as tmp:
        base = Path(tmp) / "out"
        argv = [s.whisper_cli, "-m", str(model_path), "-f", str(wav), "-l", language, "-np", "-oj", "-of", str(base)]
        if s.threads:
            argv += ["-t", s.threads]
        if prompt:
            argv += ["--prompt", prompt]
        if temperature is not None:
            argv += ["-tp", str(temperature)]
        proc = subprocess.run(argv, capture_output=True, timeout=600)
        out = base.with_suffix(".json")
        if proc.returncode != 0 or not out.is_file():
            log(s, f"whisper-cli failed rc={proc.returncode}: {proc.stderr.decode(errors='replace')[-300:]}")
            raise SttError("transcription_failed", "whisper-cli failed; see the log")
        data = json.loads(out.read_text(encoding="utf-8", errors="replace"))
    segments = []
    for i, seg in enumerate(data.get("transcription", [])):
        off = seg.get("offsets", {})
        segments.append({"id": i, "start": off.get("from", 0) / 1000.0, "end": off.get("to", 0) / 1000.0, "text": seg.get("text", "")})
    lang = (data.get("result") or {}).get("language") or language
    return {"text": "".join(seg["text"] for seg in segments), "segments": segments, "language": lang}


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = f"ll-stt-{uuid.uuid4().hex}"
    out = bytearray()
    for name, value in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    for name, (filename, payload, ctype) in files.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode()
        out += payload + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class Engine:
    """Transcription for the server: a warm whisper-server child on a private unix
    socket for the default model, whisper-cli for anything else or as a fallback."""

    def __init__(self, s: Settings):
        self.s = s
        self.proc: subprocess.Popen | None = None
        self.sock = str(private_dir(s.run_dir) / "whisper.sock")
        self.lock = threading.Lock()

    @property
    def backend(self) -> str:
        return "whisper-server" if self.proc and self.proc.poll() is None else "whisper-cli"

    def start(self) -> None:
        if not self.s.whisper_server:
            log(self.s, "whisper-server not found; using whisper-cli per request")
            return
        model_path = require_model(self.s, self.s.model)
        Path(self.sock).unlink(missing_ok=True)
        lang = language_for(self.s, self.s.model, None)
        argv = [self.s.whisper_server, "-m", str(model_path), "--host", self.sock, "-l", lang]
        if self.s.threads:
            argv += ["-t", self.s.threads]
        logf = open(self.s.log_path, "ab")
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf)
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.proc.poll() is not None:
                log(self.s, f"whisper-server exited rc={self.proc.returncode}; using whisper-cli")
                self.proc = None
                return
            if os.path.exists(self.sock):
                try:
                    conn = _UnixConnection(self.sock, 2)
                    conn.request("GET", "/")
                    conn.getresponse().read()
                    conn.close()
                    log(self.s, f"whisper-server warm with {self.s.model}")
                    return
                except OSError:
                    pass
            time.sleep(0.1)
        log(self.s, "whisper-server did not come up in 60s; using whisper-cli")
        self.stop()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        Path(self.sock).unlink(missing_ok=True)

    def _via_server(self, wav: Path, language: str, prompt: str, temperature: float | None) -> dict:
        fields = {"response_format": "verbose_json", "language": language}
        if prompt:
            fields["prompt"] = prompt
        if temperature is not None:
            fields["temperature"] = str(temperature)
        body, ctype = multipart(fields, {"file": ("audio.wav", wav.read_bytes(), "audio/wav")})
        conn = _UnixConnection(self.sock, 600)
        try:
            conn.request("POST", "/inference", body=body, headers={"Content-Type": ctype})
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        if resp.status != 200:
            raise OSError(f"whisper-server answered {resp.status}")
        data = json.loads(raw)
        if "error" in data:
            raise OSError("whisper-server reported an error")
        segments = [{"id": seg.get("id", i), "start": seg.get("start", 0.0), "end": seg.get("end", 0.0), "text": seg.get("text", "")}
                    for i, seg in enumerate(data.get("segments") or [])]
        return {"text": data.get("text", ""), "segments": segments, "language": data.get("language") or language}

    def transcribe(self, wav: Path, model: str, language: str, prompt: str = "", temperature: float | None = None) -> tuple[dict, str]:
        with self.lock:
            if model == self.s.model and self.proc and self.proc.poll() is None:
                try:
                    return self._via_server(wav, language, prompt, temperature), "whisper-server"
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    log(self.s, f"whisper-server request failed ({exc}); restarting it and using whisper-cli")
                    self.stop()
                    threading.Thread(target=self.start, daemon=True).start()
            return transcribe_cli(self.s, wav, model, language, prompt, temperature), "whisper-cli"


# ----------------------------------------------------------- server client --

def server_health(s: Settings, timeout: float = 0.5) -> dict | None:
    try:
        with urllib.request.urlopen(f"{s.base_url}/health", timeout=timeout) as resp:
            data = json.loads(resp.read())
            return data if data.get("service") == "ll-stt" else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def transcribe_via_server(s: Settings, wav: Path, model: str, language: str, prompt: str = "") -> dict:
    fields = {"model": model, "language": language, "response_format": "verbose_json"}
    if prompt:
        fields["prompt"] = prompt
    body, ctype = multipart(fields,
                            {"file": ("recording.wav", wav.read_bytes(), "audio/wav")})
    req = urllib.request.Request(f"{s.base_url}/v1/audio/transcriptions", data=body, method="POST",
                                 headers={"Content-Type": ctype, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.loads(resp.read())


def transcribe_file(s: Settings, src: Path, model: str | None = None, language: str | None = None, prompt: str = "") -> dict:
    """Transcribe a local file: through the warm server when it is up, else whisper-cli."""
    model = model or s.model
    lang = language_for(s, model, language)
    start = time.time()
    with tempfile.TemporaryDirectory(prefix="ll-stt-") as tmp:
        wav = Path(tmp) / "audio.wav"
        seconds = to_wav16k(s, src, wav)
        result, backend = None, "whisper-cli"
        if server_health(s):
            try:
                data = transcribe_via_server(s, wav, model, lang, prompt)
                result, backend = {"text": data.get("text", ""), "language": data.get("language", lang)}, "server"
            except (OSError, ValueError, urllib.error.URLError) as exc:
                log(s, f"server transcription failed ({exc}); falling back to whisper-cli")
        if result is None:
            result = transcribe_cli(s, wav, model, lang, prompt)
            if s.autostart and s.whisper_server and not server_health(s):
                spawn_server(s)
    text = clean_text(result["text"])
    elapsed = int((time.time() - start) * 1000)
    log(s, f"transcribed {seconds:.1f}s of audio in {elapsed}ms via {backend} ({len(text)} chars)")
    return {"text": text, "model": model, "language": lang if lang != "auto" else (result.get("language") or lang),
            "audio_seconds": round(seconds, 2), "transcribe_ms": elapsed, "backend": backend}


# ----------------------------------------------------------------- recording --

def recorder_argv(s: Settings) -> list[str]:
    kind = s.recorder_kind()
    if kind == "ffmpeg":
        if s.ffmpeg_input:
            source = shlex.split(s.ffmpeg_input)
        elif sys.platform == "darwin":
            source = ["-f", "avfoundation", "-i", f":{s.device}"]
        else:
            source = ["-f", "pulse", "-i", s.device]
        return [s.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *source,
                "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    if kind == "sox":
        return [s.sox_rec, "-q", "-r", str(RATE), "-c", "1", "-b", "16", "-e", "signed-integer", "-t", "raw", "-"]
    raise SttError("recorder_missing", "no recorder found: install ffmpeg (brew install ffmpeg) or sox (brew install sox)")


def frame_db(frame: bytes) -> tuple[float, int]:
    samples = array.array("h")
    samples.frombytes(frame)
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return -120.0, 0
    peak = max(abs(min(samples)), abs(max(samples)))
    rms = math.sqrt(sum(x * x for x in samples) / len(samples))
    return (20 * math.log10(rms / 32768.0) if rms > 0 else -120.0), peak


class TtsLock:
    """Share the Piper TTS project's audio lock so the mic does not record speech.

    The lock is a directory (mkdir is atomic) holding the owner's pid and host;
    Piper's speak.sh in serial mode waits while it exists, and treats a lock whose
    pid is dead as stale. Holding it while recording therefore pauses queued and
    new TTS utterances. What is already playing is stopped (policy 'stop'), waited
    for ('wait'), or left alone ('ignore', which also skips the lock).
    """

    def __init__(self, s: Settings):
        self.s = s
        self.held = False

    def stop_players(self) -> int:
        stopped = 0
        for pid_file in glob.glob(self.s.tts_pid_glob):
            pid = read_pid(Path(pid_file))
            if not pid_alive(pid):
                continue
            comm = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True).stdout.strip()
            # Only ever an audio player, never whatever process reused a stale pid.
            if os.path.basename(comm) in PLAYERS:
                try:
                    os.kill(pid, signal.SIGTERM)
                    stopped += 1
                except OSError:
                    pass
        if stopped:
            log(self.s, f"stopped {stopped} TTS player(s) to listen")
        return stopped

    def acquire(self) -> None:
        policy = self.s.tts_policy
        if policy == "ignore":
            return
        if policy == "stop":
            self.stop_players()
        deadline = time.time() + (5.0 if policy == "stop" else self.s.tts_wait)
        lock = self.s.tts_lock
        while True:
            try:
                lock.mkdir()
            except FileExistsError:
                owner = read_pid(lock / "pid")
                if owner and not pid_alive(owner):
                    shutil.rmtree(lock, ignore_errors=True)
                    continue
                if time.time() >= deadline:
                    log(self.s, "TTS held the audio lock too long; taking it")
                    shutil.rmtree(lock, ignore_errors=True)
                    continue
                if policy == "stop":
                    self.stop_players()
                time.sleep(0.05)
                continue
            except OSError as exc:
                log(self.s, f"could not take the TTS audio lock ({exc}); listening anyway")
                return
            (lock / "pid").write_text(f"{os.getpid()}\n")
            (lock / "host").write_text("stt\n")
            self.held = True
            return

    def release(self) -> None:
        if self.held and read_pid(self.s.tts_lock / "pid") == os.getpid():
            shutil.rmtree(self.s.tts_lock, ignore_errors=True)
        self.held = False


class Recording:
    def __init__(self) -> None:
        self.finish = False
        self.cancel = False


def record(s: Settings, until: str = "silence", max_seconds: float | None = None, fixed: bool = False) -> tuple[bytes, dict]:
    """Record 16 kHz mono PCM from the default input until silence, stop, or the cap.

    Speech is a frame louder than both LLSTT_SPEECH_DB and the measured noise floor
    plus LLSTT_SPEECH_MARGIN_DB. SIGINT or SIGUSR1 finishes early (keeping the
    audio), SIGTERM cancels.
    """
    argv = recorder_argv(s)
    max_seconds = max_seconds or s.max_seconds
    state = Recording()
    old = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGUSR1, signal.SIGTERM)}

    def on_finish(*_):
        state.finish = True

    def on_cancel(*_):
        state.cancel = True

    signal.signal(signal.SIGINT, on_finish)
    signal.signal(signal.SIGUSR1, on_finish)
    signal.signal(signal.SIGTERM, on_cancel)
    errf = tempfile.TemporaryFile()
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf, start_new_session=True)
    frames: list[bytes] = []
    noise: float | None = None
    calib: list[float] = []
    voiced_run = 0
    first_voice = last_voice = None
    peak = 0
    loudest = -120.0
    try:
        while True:
            frame = proc.stdout.read(FRAME_BYTES)
            if not frame or len(frame) < FRAME_BYTES:
                break
            frames.append(frame)
            t = len(frames) * FRAME_SAMPLES / RATE
            db, fpeak = frame_db(frame)
            peak = max(peak, fpeak)
            loudest = max(loudest, db)
            if noise is None:
                calib.append(db)
                if len(calib) >= 10:  # 300 ms of room tone
                    noise = sorted(calib)[len(calib) // 2]
            threshold = max(s.speech_db, (noise if noise is not None else -120.0) + s.speech_margin_db)
            if db > threshold:
                voiced_run += 1
                if voiced_run >= 3:
                    last_voice = t
                    if first_voice is None:
                        first_voice = t - 3 * FRAME_SAMPLES / RATE
            else:
                voiced_run = 0
                if noise is not None and first_voice is None:
                    noise = 0.95 * noise + 0.05 * db
            if state.cancel or state.finish or t >= max_seconds:
                break
            if fixed or until != "silence":
                continue
            if first_voice is not None and t - last_voice >= s.silence_seconds:
                break
            if first_voice is None and t >= s.start_timeout:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
        for sig, handler in old.items():
            signal.signal(sig, handler)
    errf.seek(0)
    err = errf.read().decode(errors="replace").strip()
    errf.close()
    seconds = len(frames) * FRAME_SAMPLES / RATE
    stats = {"seconds": round(seconds, 2), "peak_db": round(20 * math.log10(peak / 32768.0), 1) if peak else -120.0,
             "loudest_frame_db": round(loudest, 1), "noise_db": round(noise, 1) if noise is not None else None,
             "speech": first_voice is not None, "cancelled": state.cancel, "finished_early": state.finish,
             "recorder": s.recorder_kind()}
    if state.cancel:
        raise SttError("cancelled", "listening cancelled", EXIT_CANCELLED)
    if not frames:
        log(s, f"recorder produced no audio: {err[-300:]}")
        raise SttError("recorder_failed", f"the recorder produced no audio{': ' + err.splitlines()[-1] if err else ''}")
    if peak == 0:
        raise SttError("microphone_silent",
                       "the microphone returned pure silence. On macOS, allow microphone access for your terminal app in "
                       "System Settings > Privacy & Security > Microphone, then restart the terminal.")
    pcm = b"".join(frames)
    if not fixed and until == "silence" and first_voice is not None:
        # Trim long leading and trailing silence: whisper invents words in it.
        start = max(0, int((first_voice - 0.3) * RATE)) * 2
        end = min(len(pcm), int((last_voice + 0.5) * RATE) * 2)
        pcm = pcm[start:end]
    return pcm, stats


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)


def recording_pid_file(s: Settings) -> Path:
    return private_dir(s.run_dir) / "recording.pid"


def listen(s: Settings, until: str, max_seconds: float | None, save: str | None) -> dict:
    if handsfree_status(s).get("on"):
        raise SttError("busy", "hands-free listening is on; turn it off first ('ll-stt handsfree off')")
    pid_file = recording_pid_file(s)
    other = read_pid(pid_file)
    if other and other != os.getpid() and pid_alive(other):
        raise SttError("busy", "already listening; run 'll-stt stop' to finish or 'll-stt cancel' to discard")
    pid_file.write_text(f"{os.getpid()}\n")
    lock = TtsLock(s)
    try:
        lock.acquire()
        try:
            pcm, stats = record(s, until, max_seconds)
        finally:
            lock.release()
    finally:
        if read_pid(pid_file) == os.getpid():
            pid_file.unlink(missing_ok=True)
    if until == "silence" and not stats["speech"] and not stats["finished_early"]:
        log(s, f"nothing heard in {stats['seconds']}s (loudest {stats['loudest_frame_db']} dB, floor {stats['noise_db']} dB)")
        raise SttError("nothing_heard", "nothing heard; speak a little louder or closer to the microphone", EXIT_NOTHING_HEARD)
    with tempfile.TemporaryDirectory(prefix="ll-stt-") as tmp:
        wav = Path(tmp) / "recording.wav"
        write_wav(wav, pcm)
        if save:
            shutil.copyfile(wav, save)
        result = transcribe_file(s, wav)
    result["recorded_seconds"] = stats["seconds"]
    if not result["text"]:
        raise SttError("nothing_heard", "no words were recognised", EXIT_NOTHING_HEARD)
    return result


def signal_recording(s: Settings, sig: int) -> bool:
    pid = read_pid(s.run_dir / "recording.pid")
    if pid and pid_alive(pid):
        os.kill(pid, sig)
        return True
    return False


# -------------------------------------------------------------- server ctl --

def server_pid_file(s: Settings) -> Path:
    return private_dir(s.run_dir) / "server.pid"


def spawn_server(s: Settings) -> subprocess.Popen:
    logf = open(s.log_path, "ab")
    return subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "serve", "run"],
                            stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, start_new_session=True,
                            cwd=str(PROJECT_DIR))


def server_start(s: Settings, wait: float = 30.0) -> dict:
    check_loopback(s.host)
    health = server_health(s)
    if health:
        return health
    require_model(s, s.model)
    proc = spawn_server(s)
    deadline = time.time() + wait
    while time.time() < deadline:
        health = server_health(s)
        if health:
            return health
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    raise SttError("server_failed", f"the server did not start; see {s.log_path}")


def server_stop(s: Settings) -> bool:
    pid = read_pid(server_pid_file(s))
    if not pid or not pid_alive(pid):
        server_pid_file(s).unlink(missing_ok=True)
        return False
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    return True


# ------------------------------------------------------------------ status --

def status(s: Settings) -> dict:
    health = server_health(s)
    lock_owner = read_pid(s.tts_lock / "pid") if s.tts_lock.is_dir() else 0
    try:
        lock_host = (s.tts_lock / "host").read_text().strip() if lock_owner else ""
    except OSError:
        lock_host = ""
    recording = read_pid(s.run_dir / "recording.pid")
    models = []
    for name, info in s.manifest["models"].items():
        models.append({"name": name, "mb": round(info["bytes"] / 1_000_000), "english_only": info["english_only"],
                       "license": info["license"], "description": info["description"],
                       "installed": model_installed(s, name), "active": name == s.model})
    return {
        "model": s.model,
        "model_installed": model_installed(s, s.model),
        "language": s.language,
        "mode": s.mode if s.mode in MODES else "draft",
        "listen_until": s.listen_until if s.listen_until in LISTEN_UNTIL else "silence",
        "max_seconds": s.max_seconds,
        "silence_seconds": s.silence_seconds,
        "recorder": s.recorder_kind() or "none",
        "input_device": s.device,
        "whisper_cli": s.whisper_cli or None,
        "whisper_server": s.whisper_server or None,
        "server": "up" if health else "down",
        "server_backend": (health or {}).get("backend"),
        "endpoint": f"{s.base_url}/v1/audio/transcriptions",
        "listening": bool(recording and pid_alive(recording)),
        "tts_policy": s.tts_policy if s.tts_policy in TTS_POLICIES else "stop",
        "tts_lock": {"held": bool(lock_owner and pid_alive(lock_owner)), "host": lock_host},
        "config": str(s.config),
        "data_dir": str(s.data_dir),
        "handsfree": handsfree_status(s),
        "capture_helper": s.capture_helper if os.access(s.capture_helper, os.X_OK) else None,
        "aec": s.aec,
        "wake": s.wake_mode,
        "wake_words": s.wake_words,
        "wake_hint": _handsfree().wake_prompt(s.wake_words) if s.wake_words else "",
        "barge_in": s.barge_in,
        "controls": ({"hush": s.control_hush, "mute": s.control_mute, "unmute": s.control_unmute,
                      "volume_down": s.control_volume_down, "volume_up": s.control_volume_up} if s.controls else None),
        "models": models,
    }


def _handsfree():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.modules.setdefault("ll_stt", sys.modules[__name__])
    import handsfree  # noqa: PLC0415
    return handsfree


def handsfree_status(s: Settings) -> dict:
    return _handsfree().status(s)


def build_helper(s: Settings, quiet: bool = False) -> str:
    src = PROJECT_DIR / "helpers" / "ll-stt-capture.swift"
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise SttError("swiftc_missing", "swiftc was not found; install the Xcode Command Line Tools (xcode-select --install)")
    out = Path(s.capture_helper)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".building")
    if not quiet:
        print(f"Building {out} (about 30 s)...")
    proc = subprocess.run([swiftc, "-O", "-suppress-warnings", "-o", str(tmp), str(src)], capture_output=True, text=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise SttError("build_failed", "swiftc failed: " + proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "swiftc failed")
    os.replace(tmp, out)
    return str(out)


def cmd_handsfree(s: Settings, args) -> int:
    hf = _handsfree()
    action = args.action or "status"
    if action == "run":
        return hf.run_foreground(s, args.json)
    if action == "on":
        st = hf.turn_on(s)
        if args.json:
            print(json.dumps(st))
        elif st.get("on"):
            gate = "every utterance" if s.wake_mode == "always" else f"wake word {s.wake_words[0] if s.wake_words else ''!r}"
            until = time.strftime("%H:%M", time.localtime(st.get("ends_at", 0)))
            reason = f" ({st['reason']})" if st.get("reason") else ""
            print(f"Hands-free on: {st.get('state')}{reason}, {st.get('duplex', '?')} duplex, {gate}, until {until}")
        else:
            raise SttError("handsfree_failed", f"hands-free did not start ({st.get('reason', 'unknown')}); see {s.log_path}")
        return 0
    if action == "off":
        stopped = hf.turn_off(s)
        print(json.dumps({"stopped": stopped}) if args.json else ("Hands-free off." if stopped else "Hands-free was not on."))
        return 0
    st = hf.status(s)
    print(json.dumps(st) if args.json else
          (f"{st.get('state')}{': ' + st['reason'] if st.get('reason') else ''}"
           + (f" · {st.get('duplex')} duplex · {st.get('accepted', 0)}/{st.get('utterances', 0)} utterances accepted" if st.get("on") else "")))
    return 0


def cmd_aec_test(s: Settings, args) -> int:
    _handsfree()  # puts the script folder on sys.path
    import aec_test  # noqa: PLC0415
    return aec_test.run(s, args)


# --------------------------------------------------------------------- cli --

def emit_error(err: SttError, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"error": {"code": err.code, "message": err.message}}))
    else:
        print(f"ERROR: {err.message}", file=sys.stderr)
    return err.exit_code


def cmd_models(s: Settings, args) -> int:
    action = args.action or "list"
    if action == "list":
        rows = status(s)["models"]
        if args.json:
            print(json.dumps(rows))
            return 0
        print(f"{'MODEL':<10} {'MB':>5}  {'LANG':<12} {'STATUS':<10} DESCRIPTION")
        for row in rows:
            state = ("active" if row["active"] else "") if row["installed"] else "-"
            state = "installed" if row["installed"] and not row["active"] else state
            if row["active"] and not row["installed"]:
                state = "active,missing"
            lang = "English" if row["english_only"] else "multilingual"
            print(f"{row['name']:<10} {row['mb']:>5}  {lang:<12} {state:<10} {row['description']}")
        return 0
    if not args.name:
        raise SttError("usage", f"usage: ll-stt models {action} <name>", EXIT_USAGE)
    if action == "install":
        install_model(s, args.name, quiet=args.json)
        if args.json:
            print(json.dumps({"installed": args.name}))
        return 0
    if action == "use":
        install_model(s, args.name, quiet=args.json)
        config_set(s, "LLSTT_MODEL", args.name)
        was_up = server_health(s) is not None
        if was_up:
            server_stop(s)
            os.environ["LLSTT_MODEL"] = args.name
            server_start(Settings())
        msg = f"Using {args.name}{' (server restarted)' if was_up else ''}."
        print(json.dumps({"model": args.name, "server_restarted": was_up}) if args.json else msg)
        return 0
    if action == "rm":
        if args.name == s.model:
            raise SttError("model_active", f"{args.name} is the active model; switch first with 'll-stt models use <other>'")
        path = s.model_path(args.name)
        path.unlink(missing_ok=True)
        verified_marker(s, args.name).unlink(missing_ok=True)
        print(f"Removed {args.name}.")
        return 0
    raise SttError("usage", "usage: ll-stt models [list|install|use|rm] [name]", EXIT_USAGE)


def cmd_serve(s: Settings, args) -> int:
    action = args.action or "run"
    if action == "run":
        check_loopback(s.host)
        # Run under -I the script folder is not on sys.path; and the server must share
        # this module object (one SttError class), not import a second copy of it.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        sys.modules.setdefault("ll_stt", sys.modules[__name__])
        import stt_server  # noqa: PLC0415 - only the server needs it
        return stt_server.run(s)
    if action == "start":
        health = server_start(s)
        print(f"Serving {health['model']} via {health['backend']} on {s.base_url}/v1/audio/transcriptions")
        return 0
    if action == "stop":
        print("Stopped." if server_stop(s) else "Not running.")
        return 0
    if action == "restart":
        server_stop(s)
        health = server_start(s)
        print(f"Serving {health['model']} via {health['backend']} on {s.base_url}")
        return 0
    if action == "status":
        health = server_health(s)
        if args.json:
            print(json.dumps(health or {"status": "down"}))
        else:
            print(f"up: {health['model']} via {health['backend']} on {s.base_url}" if health else "down")
        return 0 if health else 1
    if action == "logs":
        os.execvp("tail", ["tail", "-n", "50", "-f", str(s.log_path)])
    raise SttError("usage", "usage: ll-stt serve [run|start|stop|restart|status|logs]", EXIT_USAGE)


def cmd_mic_test(s: Settings, args) -> int:
    lock = TtsLock(s)
    lock.acquire()
    try:
        _, stats = record(s, fixed=True, max_seconds=args.seconds)
    finally:
        lock.release()
    verdict = "ok" if stats["speech"] else ("quiet" if stats["peak_db"] < -50 else "no_speech")
    stats["verdict"] = verdict
    if args.json:
        print(json.dumps(stats))
    else:
        print(f"recorder {stats['recorder']} · {stats['seconds']}s · peak {stats['peak_db']} dB · noise floor {stats['noise_db']} dB")
        print({"ok": "Speech detected: the microphone works.",
               "quiet": "Very quiet: check the input device and its level.",
               "no_speech": "The microphone works but no speech was detected; speak during the test."}[verdict])
    return 0


def choice(s: Settings, name: str, allowed: tuple[str, ...], value: str | None, current: str, as_json: bool) -> int:
    if value is None:
        print(json.dumps({name: current}) if as_json else current)
        return 0
    if value not in allowed:
        raise SttError("usage", f"expected one of: {', '.join(allowed)}", EXIT_USAGE)
    config_set(s, {"mode": "LLSTT_MODE", "tts": "LLSTT_TTS_POLICY", "until": "LLSTT_LISTEN_UNTIL", "wake": "LLSTT_WAKE",
                   "barge": "LLSTT_BARGE_IN"}[name], value)
    print(json.dumps({name: value}) if as_json else f"{name}: {value}")
    return 0


def wake_info(s: Settings) -> dict:
    hint = _handsfree().wake_prompt(s.wake_words) if s.wake_words else ""
    return {"wake_words": s.wake_words, "primary": s.wake_words[0] if s.wake_words else None, "hint": hint,
            "hint_used": s.wake_mode == "wake" and bool(hint), "mode": s.wake_mode}


def cmd_wake_words(s: Settings, args) -> int:
    result: dict = {}
    if args.value is not None:
        words = parse_wake_words(args.value)
        value = ",".join(words)
        config_set(s, "LLSTT_WAKE_WORDS", value, _WAKE_LIST)
        s.wake_words = words
        os.environ["LLSTT_WAKE_WORDS"] = value  # a restarted session inherits it over the old exported value
        hf = _handsfree()
        if hf.running_pid(s):
            # A hands-free session reads its settings once, when it starts: restart it.
            hf.turn_off(s)
            st = hf.turn_on(s)
            result["handsfree"] = "restarted" if st.get("on") else "restart_failed"
        else:
            result["handsfree"] = "not_running"
    info = {**wake_info(s), **result}
    if args.json:
        print(json.dumps(info))
        return 0
    marked = [f"{w} (primary)" if i == 0 else w for i, w in enumerate(info["wake_words"])]
    print("wake words: " + ", ".join(marked))
    print(f"hint: {info['hint']}" + ("" if info["hint_used"] else f" (not used while the gate is {s.wake_mode!r})"))
    print(f"mode: {info['mode']}")
    note = {"restarted": "Hands-free was running: restarted so it uses the new wake words.",
            "restart_failed": f"Hands-free was running but did not restart; see {s.log_path}.",
            "not_running": "Hands-free is not running; the next one started uses the new wake words."}.get(info.get("handsfree", ""))
    if note:
        print(note)
    return 1 if info.get("handsfree") == "restart_failed" else 0


def cmd_wake_test(s: Settings, args) -> int:
    accepted, out = _handsfree().wake_gate(args.text, s.wake_words, s.wake_mode)
    if accepted and out:
        verdict, reason = "accepted", "delivered"
    elif accepted:
        verdict, reason = "accepted", "wake word alone: opens a follow-up window, delivers nothing"
    else:
        verdict, reason = "ignored", "empty" if not args.text.strip() else "no wake word"
    info = {"accepted": accepted, "delivered": out, "reason": reason, "mode": s.wake_mode, "wake_words": s.wake_words}
    if args.json:
        print(json.dumps(info))
    elif accepted and out:
        print(f"accepted: delivers {out!r} (gate {s.wake_mode})")
    else:
        print(f"{verdict}: {reason} (gate {s.wake_mode})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ll-stt", description="Local speech to text with whisper.cpp; audio never leaves this machine.")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("listen", help="record from the microphone, transcribe, print the text")
    p.add_argument("--until", choices=LISTEN_UNTIL, help="stop on silence (default) or only on 'll-stt stop'")
    p.add_argument("--max", type=float, help="maximum seconds to record")
    p.add_argument("--save", help="also keep the recording as this WAV file")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("transcribe", help="transcribe an audio file")
    p.add_argument("file")
    p.add_argument("--model")
    p.add_argument("--language")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("serve", help="the local OpenAI-compatible transcription server")
    p.add_argument("action", nargs="?", choices=["run", "start", "stop", "restart", "status", "logs"])
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("models", help="list, install, select or remove Whisper models")
    p.add_argument("action", nargs="?", choices=["list", "install", "use", "rm"])
    p.add_argument("name", nargs="?")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("status", help="settings, models, server and microphone state")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("mic-test", help="record a few seconds and report the input level")
    p.add_argument("--seconds", type=float, default=3.0)
    p.add_argument("--json", action="store_true", dest="json_sub")

    for name, helptext in (("mode", "draft (review before sending) or send"),
                           ("tts", "what to do with Piper TTS speech while listening: stop, wait, ignore"),
                           ("until", "how listening ends: silence or stop")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("value", nargs="?")
        p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("handsfree", help="hands-free listening: on, off, status, or run in the foreground")
    p.add_argument("action", nargs="?", choices=["on", "off", "status", "run"])
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("barge", help="speaking over TTS: pause (default), duck, stop or off")
    p.add_argument("value", nargs="?")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("wake", help="hands-free input gate: wake (needs the wake word) or always")
    p.add_argument("value", nargs="?")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("wake-words", help="show or set the wake words (comma list; the first is primary)")
    p.add_argument("value", nargs="?")
    p.add_argument("--json", action="store_true", dest="json_sub")

    p = sub.add_parser("wake-test", help="show how a sentence passes the wake-word gate (no audio)")
    p.add_argument("text")
    p.add_argument("--json", action="store_true", dest="json_sub")

    sub.add_parser("build-helper", help="compile the Swift capture helper (echo cancellation)")

    p = sub.add_parser("aec-test", help="measure echo cancellation: play TTS while you read a phrase")
    p.add_argument("--rounds", type=int, default=1)
    p.add_argument("--no-person", action="store_true", help="echo only: nobody speaks")
    p.add_argument("--synthetic", action="store_true",
                   help="no person needed: mix a generated voice into the real (echo-cancelled) recording")
    p.add_argument("--person-db", type=float, default=-26.0, help="--synthetic: the voice's level in dBFS RMS")
    p.add_argument("--models", help="comma-separated models to compare on the same recordings (default: the active one)")
    p.add_argument("--barge-in", action="store_true",
                   help="real barge-in through hands-free: TTS starts, you interrupt; reports pause latency, resume/discard, WER")
    p.add_argument("--json", action="store_true", dest="json_sub")

    sub.add_parser("stop", help="finish the current recording now and transcribe it")
    sub.add_parser("cancel", help="discard the current recording")

    args = parser.parse_args(argv)
    args.json = bool(args.json or getattr(args, "json_sub", False))
    if not args.command:
        parser.print_help()
        return EXIT_USAGE
    try:
        s = Settings()
        if args.command == "listen":
            until = args.until or (s.listen_until if s.listen_until in LISTEN_UNTIL else "silence")
            result = listen(s, until, args.max, args.save)
            print(json.dumps(result) if args.json else result["text"])
            return 0
        if args.command == "transcribe":
            src = Path(args.file)
            if not src.is_file():
                raise SttError("file_missing", f"no such file: {src}", EXIT_USAGE)
            result = transcribe_file(s, src, args.model, args.language)
            print(json.dumps(result) if args.json else result["text"])
            return 0
        if args.command == "serve":
            return cmd_serve(s, args)
        if args.command == "models":
            return cmd_models(s, args)
        if args.command == "status":
            st = status(s)
            if args.json:
                print(json.dumps(st))
            else:
                print(f"model     {st['model']}{'' if st['model_installed'] else ' (NOT INSTALLED)'} · language {st['language']}")
                print(f"mode      {st['mode']} · listen until {st['listen_until']} (max {st['max_seconds']:g}s, silence {st['silence_seconds']:g}s)")
                print(f"recorder  {st['recorder']} · device {st['input_device']} · TTS while listening: {st['tts_policy']}")
                print(f"engine    whisper-cli {st['whisper_cli'] or 'MISSING'} · whisper-server {st['whisper_server'] or 'missing'}")
                print(f"server    {st['server']}{' (' + st['server_backend'] + ')' if st['server_backend'] else ''} · {st['endpoint']}")
                print(f"config    {st['config']}")
            return 0
        if args.command == "mic-test":
            return cmd_mic_test(s, args)
        if args.command == "mode":
            return choice(s, "mode", MODES, args.value, s.mode, args.json)
        if args.command == "tts":
            return choice(s, "tts", TTS_POLICIES, args.value, s.tts_policy, args.json)
        if args.command == "until":
            return choice(s, "until", LISTEN_UNTIL, args.value, s.listen_until, args.json)
        if args.command == "handsfree":
            return cmd_handsfree(s, args)
        if args.command == "barge":
            return choice(s, "barge", ("pause", "duck", "stop", "off"), args.value, s.barge_in, args.json)
        if args.command == "wake":
            return choice(s, "wake", ("wake", "always"), args.value, s.wake_mode, args.json)
        if args.command == "wake-words":
            return cmd_wake_words(s, args)
        if args.command == "wake-test":
            return cmd_wake_test(s, args)
        if args.command == "build-helper":
            print(f"Built {build_helper(s)}")
            return 0
        if args.command == "aec-test":
            return cmd_aec_test(s, args)
        if args.command == "stop":
            print("Finishing the recording." if signal_recording(s, signal.SIGUSR1) else "Not listening.")
            return 0
        if args.command == "cancel":
            print("Cancelled." if signal_recording(s, signal.SIGTERM) else "Not listening.")
            return 0
    except SttError as err:
        return emit_error(err, args.json)
    except KeyboardInterrupt:
        return EXIT_CANCELLED
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
