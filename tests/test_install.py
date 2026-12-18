"""install.sh against a temp HOME, stub whisper.cpp/ffmpeg binaries and a fake model.

Nothing is downloaded: the fake model comes from LLSTT_MODEL_SOURCE_DIR and is
hash-checked against a temporary manifest (LLSTT_MANIFEST).
"""
import hashlib
import json
import os
import subprocess

import pytest

from conftest import ROOT

FAKE = b"not really a whisper model"


@pytest.fixture
def sandbox(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("whisper-cli", "whisper-server", "ffmpeg"):
        (stubs / name).write_text("#!/bin/bash\nexit 0\n")
        (stubs / name).chmod(0o755)
    src = tmp_path / "src"
    src.mkdir()
    (src / "ggml-fake.bin").write_bytes(FAKE)
    manifest = json.loads((ROOT / "models" / "manifest.json").read_text())
    manifest["default_model"] = "fake"
    manifest["base_url"] = "http://invalid.example"
    manifest["models"] = {"fake": {"file": "ggml-fake.bin", "bytes": len(FAKE), "sha256": hashlib.sha256(FAKE).hexdigest(),
                                   "english_only": True, "license": "MIT", "description": "test"}}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(home), "LLSTT_MANIFEST": str(tmp_path / "manifest.json"),
           "LLSTT_MODEL_SOURCE_DIR": str(src), "LLSTT_LOG": str(tmp_path / "log")}
    return tmp_path, home, env, src


def run(env, *args):
    return subprocess.run(["bash", str(ROOT / "install.sh"), "--no-helper", *args], env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def test_install_writes_config_and_verifies_model(sandbox):
    tmp, home, env, _ = sandbox
    r = run(env, "--no-server", "--model", "fake")
    assert r.returncode == 0, r.stdout + r.stderr
    config = home / ".config" / "ll-stt" / "config.sh"
    assert config.is_file()
    assert (home / ".local" / "share" / "ll-stt" / "models" / "ggml-fake.bin").read_bytes() == FAKE
    assert "model fake verified" in r.stdout
    assert ': "${LLSTT_MODEL:=fake}"' in config.read_text()
    # Claude Code settings are never touched.
    assert not (home / ".claude").exists()


def test_install_keeps_an_existing_config(sandbox):
    tmp, home, env, _ = sandbox
    config = home / ".config" / "ll-stt" / "config.sh"
    config.parent.mkdir(parents=True)
    config.write_text(': "${LLSTT_MODEL:=fake}"; export LLSTT_MODEL\n# mine\n')
    r = run(env, "--no-server")
    assert r.returncode == 0, r.stderr
    assert "# mine" in config.read_text()


def test_install_refuses_a_model_with_the_wrong_hash(sandbox):
    tmp, home, env, src = sandbox
    (src / "ggml-fake.bin").write_bytes(b"tampered bytes of the same.")
    r = run(env, "--no-server", "--model", "fake")
    assert r.returncode != 0
    assert "hash mismatch" in (r.stdout + r.stderr)
    assert not (home / ".local" / "share" / "ll-stt" / "models" / "ggml-fake.bin").exists()


def test_missing_whisper_without_a_tty_is_reported_not_installed(sandbox):
    tmp, home, env, _ = sandbox
    os.remove(tmp / "stubs" / "whisper-cli")
    (tmp / "stubs" / "brew").write_text("#!/bin/bash\necho brew-called >> \"$HOME/brew.log\"\nexit 0\n")
    (tmp / "stubs" / "brew").chmod(0o755)
    r = run(env, "--no-server")
    assert r.returncode != 0
    assert "brew install whisper-cpp" in r.stderr
    assert not (home / "brew.log").exists()
