"""Shared fixtures. Nothing here records from a real microphone or plays audio.

Tests that need whisper.cpp and an installed model are skipped when either is
missing; point LLSTT_TEST_MODEL_DIR at a folder holding ggml-tiny.en.bin or
ggml-base.en.bin (default ~/.local/share/ll-stt/models).
"""
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "fox.wav"
sys.path.insert(0, str(ROOT / "scripts"))

MODEL_DIR = Path(os.environ.get("LLSTT_TEST_MODEL_DIR", "~/.local/share/ll-stt/models")).expanduser()
MANIFEST = json.loads((ROOT / "models" / "manifest.json").read_text())


def available_model():
    for name in ("tiny.en", "base.en"):
        if (MODEL_DIR / MANIFEST["models"][name]["file"]).is_file():
            return name
    return None


MODEL = available_model()
HAVE_WHISPER = bool(shutil.which("whisper-cli")) and MODEL is not None
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
needs_whisper = pytest.mark.skipif(not HAVE_WHISPER, reason="whisper-cli or a model is not installed")
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg is not installed")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def env(tmp_path):
    """An environment with its own config, data dir, lock and log; models from MODEL_DIR."""
    e = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "LLSTT_CONFIG": str(tmp_path / "config.sh"),
        "LLSTT_DATA_DIR": str(tmp_path / "data"),
        "LLSTT_MODEL_DIR": str(MODEL_DIR),
        "LLSTT_MODEL": MODEL or "base.en",
        "LLSTT_PORT": str(free_port()),
        "LLSTT_LOG": str(tmp_path / "ll-stt.log"),
        "LLSTT_TTS_LOCK_DIR": str(tmp_path / "tts.lock"),
        "LLSTT_TTS_PID_GLOB": str(tmp_path / "ll-tts-playing.*.pid"),
        "LLSTT_SERVER_AUTOSTART": "false",
    }
    (tmp_path / "home").mkdir()
    return e


def cli(env, *args, timeout=120):
    return subprocess.run(["bash", str(ROOT / "bin" / "ll-stt"), *args], env=env, capture_output=True, text=True, timeout=timeout)
