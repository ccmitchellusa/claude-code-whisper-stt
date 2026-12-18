"""The shared audio lock with the Piper TTS project, exercised on lock directories only.

Nothing is spoken or played: the TTS side is a lock directory holding a pid, and a
"player" is a sleep process, which stop_players must leave alone because it is not
an audio player.
"""
import os
import subprocess
import time

import pytest

import ll_stt


@pytest.fixture
def settings(env, monkeypatch):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return ll_stt.Settings()


def hold(lock, pid, host="claude"):
    lock.mkdir()
    (lock / "pid").write_text(f"{pid}\n")
    (lock / "host").write_text(f"{host}\n")


def test_takes_and_releases_a_free_lock(settings):
    lock = ll_stt.TtsLock(settings)
    lock.acquire()
    assert (settings.tts_lock / "host").read_text().strip() == "stt"
    assert ll_stt.read_pid(settings.tts_lock / "pid") == os.getpid()
    lock.release()
    assert not settings.tts_lock.exists()


def test_clears_a_stale_lock(settings):
    dead = subprocess.Popen(["true"])
    dead.wait()
    hold(settings.tts_lock, dead.pid)
    lock = ll_stt.TtsLock(settings)
    lock.acquire()
    assert lock.held and ll_stt.read_pid(settings.tts_lock / "pid") == os.getpid()
    lock.release()


def test_wait_policy_waits_for_speech_to_finish(settings):
    settings.tts_policy = "wait"
    speaker = subprocess.Popen(["sleep", "30"])
    try:
        hold(settings.tts_lock, speaker.pid)
        # Speech "finishes" after 0.4s: the holder releases its lock.
        subprocess.Popen(["bash", "-c", f"sleep 0.4; rm -rf '{settings.tts_lock}'"])
        start = time.time()
        lock = ll_stt.TtsLock(settings)
        lock.acquire()
        waited = time.time() - start
        assert 0.3 < waited < 3
        assert (settings.tts_lock / "host").read_text().strip() == "stt"
        lock.release()
    finally:
        speaker.kill()


def test_wait_policy_takes_a_wedged_lock_after_the_timeout(settings):
    settings.tts_policy = "wait"
    settings.tts_wait = 1.0
    speaker = subprocess.Popen(["sleep", "30"])
    try:
        hold(settings.tts_lock, speaker.pid)
        start = time.time()
        lock = ll_stt.TtsLock(settings)
        lock.acquire()
        assert 0.9 < time.time() - start < 3
        assert lock.held
        lock.release()
    finally:
        speaker.kill()


def test_release_never_drops_someone_elses_lock(settings):
    lock = ll_stt.TtsLock(settings)
    lock.acquire()
    (settings.tts_lock / "pid").write_text("1\n")  # someone else took it over
    lock.release()
    assert settings.tts_lock.exists()


def test_ignore_policy_skips_the_lock(settings):
    settings.tts_policy = "ignore"
    lock = ll_stt.TtsLock(settings)
    lock.acquire()
    assert not settings.tts_lock.exists() and not lock.held


def test_stop_players_only_signals_audio_players(settings, tmp_path):
    not_a_player = subprocess.Popen(["sleep", "30"])
    try:
        (tmp_path / "ll-tts-playing.claude.pid").write_text(f"{not_a_player.pid}\n")
        assert ll_stt.TtsLock(settings).stop_players() == 0
        assert not_a_player.poll() is None
    finally:
        not_a_player.kill()


def test_config_set_rewrites_in_place(settings):
    ll_stt.config_set(settings, "LLSTT_MODE", "send")
    ll_stt.config_set(settings, "LLSTT_MODE", "draft")
    text = settings.config.read_text()
    assert text.count("LLSTT_MODE") == 2  # one assignment line, mentioned twice on it
    assert ': "${LLSTT_MODE:=draft}"; export LLSTT_MODE' in text
    with pytest.raises(ll_stt.SttError):
        ll_stt.config_set(settings, "LLSTT_MODE", "$(rm -rf ~)")


def test_clean_text_drops_non_speech_markers():
    assert ll_stt.clean_text(" [BLANK_AUDIO] hello  there [MUSIC] ") == "hello there"
    assert ll_stt.clean_text("[BLANK_AUDIO]") == ""
