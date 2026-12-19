"""The CLI: transcribe the bundled sample, and listen through a simulated microphone.

The simulated microphone is ffmpeg reading a file in real time (LLSTT_FFMPEG_INPUT
'-re -i file'), so the silence detection and trimming run exactly as they do on a
real input device, without one.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from conftest import FIXTURE, cli, needs_ffmpeg, needs_whisper


def words(text):
    return text.lower().replace(",", "").replace(".", "")


@needs_whisper
def test_transcribe_sample(env):
    r = cli(env, "transcribe", str(FIXTURE), "--json")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert "quick brown fox" in words(out["text"])
    assert "lazy" in words(out["text"])
    assert out["backend"] == "whisper-cli"
    assert out["language"] == "en"


@needs_whisper
def test_transcribe_plain_prints_text_only(env):
    r = cli(env, "transcribe", str(FIXTURE))
    assert r.returncode == 0
    assert r.stdout.strip().lower().startswith(("the quick", "quick"))


def test_transcribe_missing_file(env):
    r = cli(env, "transcribe", "/nonexistent.wav", "--json")
    assert r.returncode == 2
    assert json.loads(r.stdout)["error"]["code"] == "file_missing"


@needs_whisper
def test_english_model_refuses_other_language(env):
    r = cli(env, "transcribe", str(FIXTURE), "--language", "fr", "--json")
    assert json.loads(r.stdout)["error"]["code"] == "unsupported_language"


def padded(tmp_path, before=0.8, after=3.0):
    out = tmp_path / "padded.wav"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-t", str(before), "-i", "anullsrc=r=16000:cl=mono",
                    "-i", str(FIXTURE),
                    "-f", "lavfi", "-t", str(after), "-i", "anullsrc=r=16000:cl=mono",
                    "-filter_complex", "[0][1][2]concat=n=3:v=0:a=1,volume=1",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)], check=True)
    return out


def noisy_silence(tmp_path, seconds=4):
    """Low-level noise: a microphone that works but hears no one."""
    out = tmp_path / "room.wav"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-t", str(seconds),
                    "-i", "anoisesrc=r=16000:a=0.001:c=pink", "-ac", "1", "-c:a", "pcm_s16le", str(out)], check=True)
    return out


@needs_whisper
@needs_ffmpeg
def test_listen_stops_on_silence_and_transcribes(env, tmp_path):
    src = padded(tmp_path)
    env = {**env, "LLSTT_FFMPEG_INPUT": f"-re -i {src}", "LLSTT_SILENCE_SECONDS": "1.0"}
    r = cli(env, "listen", "--json", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert "quick brown fox" in words(out["text"])
    # 0.8s lead + 3.5s speech + 1.0s of silence ends it, well before the file's 3s tail runs out.
    assert out["recorded_seconds"] < 6.5
    # Leading and trailing silence are trimmed before transcription.
    assert out["audio_seconds"] < out["recorded_seconds"]


@needs_ffmpeg
def test_listen_nothing_heard(env, tmp_path):
    src = noisy_silence(tmp_path)
    env = {**env, "LLSTT_FFMPEG_INPUT": f"-re -i {src}", "LLSTT_START_TIMEOUT": "1.5"}
    r = cli(env, "listen", "--json", timeout=30)
    assert r.returncode == 3
    assert json.loads(r.stdout)["error"]["code"] == "nothing_heard"


@needs_ffmpeg
def test_listen_digital_silence_means_mic_permission(env, tmp_path):
    env = {**env, "LLSTT_FFMPEG_INPUT": "-re -f lavfi -t 2 -i anullsrc=r=16000:cl=mono", "LLSTT_START_TIMEOUT": "1"}
    r = cli(env, "listen", "--json", timeout=30)
    assert r.returncode == 1
    err = json.loads(r.stdout)["error"]
    assert err["code"] == "microphone_silent"
    assert "Privacy & Security" in err["message"]


@needs_ffmpeg
def test_listen_holds_the_tts_lock_while_recording(env, tmp_path):
    import time
    from pathlib import Path
    lock = Path(env["LLSTT_TTS_LOCK_DIR"])
    src = noisy_silence(tmp_path)
    env = {**env, "LLSTT_FFMPEG_INPUT": f"-re -i {src}", "LLSTT_START_TIMEOUT": "2"}
    proc = subprocess.Popen(["bash", str(FIXTURE.parents[2] / "bin" / "ll-stt"), "listen", "--json"], env=env,
                            stdout=subprocess.PIPE, text=True)
    seen = False
    for _ in range(40):
        if (lock / "host").is_file():
            seen = (lock / "host").read_text().strip() == "stt"
            break
        time.sleep(0.05)
    proc.communicate(timeout=30)
    assert seen, "listening did not take the shared TTS audio lock"
    assert not lock.exists(), "the lock was not released after recording"


def test_status_json(env):
    r = cli(env, "status", "--json")
    assert r.returncode == 0
    st = json.loads(r.stdout)
    assert st["mode"] == "draft"
    assert st["server"] == "down"
    assert st["endpoint"].startswith("http://127.0.0.1:")
    assert {m["name"] for m in st["models"]} >= {"tiny.en", "base.en", "small.en"}


def test_mode_and_policy_persist_in_config(env):
    assert cli(env, "mode", "send").returncode == 0
    assert cli(env, "tts", "wait").returncode == 0
    st = json.loads(cli(env, "status", "--json").stdout)
    assert (st["mode"], st["tts_policy"]) == ("send", "wait")
    assert cli(env, "mode", "loud").returncode == 2
    # An exported variable still overrides the file.
    st = json.loads(cli({**env, "LLSTT_MODE": "draft"}, "status", "--json").stdout)
    assert st["mode"] == "draft"


def test_stop_when_not_listening(env):
    r = cli(env, "stop")
    assert r.returncode == 0 and "Not listening" in r.stdout


def test_non_loopback_host_is_refused(env):
    r = cli({**env, "LLSTT_HOST": "0.0.0.0"}, "serve", "start")
    assert r.returncode == 1
    assert "loopback" in r.stderr


# ---------------------------------------------------------------- wake words --

OWNER_LINE = 'export LLSTT_WAKE_WORDS="nybble,nibble,claude,claud"  # my words'


def test_wake_words_show_and_set(env):
    r = cli(env, "wake-words", "--json")
    assert json.loads(r.stdout)["wake_words"] == ["claude", "claud"]
    r = cli(env, "wake-words", "Nybble, Nibble,nibble, O'Neil-x")
    assert r.returncode == 0
    assert "wake words: nybble (primary), nibble, o'neil-x" in r.stdout
    assert "hint: The assistant's name is Nybble." in r.stdout
    assert "Hands-free is not running" in r.stdout
    info = json.loads(cli(env, "wake-words", "--json").stdout)
    assert (info["wake_words"], info["primary"], info["mode"]) == (["nybble", "nibble", "o'neil-x"], "nybble", "wake")
    assert info["hint"] == "The assistant's name is Nybble."


@pytest.mark.parametrize("bad", ["", " , ", "a", "x" * 25, "ab;rm", "two words", "ab1", "'ab", "ab-", ",".join(f"wo{c}d" for c in "abcdefghijk")])
def test_wake_words_validation(env, bad):
    r = cli(env, "wake-words", bad)
    assert r.returncode == 2, r.stdout
    assert not Path(env["LLSTT_CONFIG"]).exists()


def test_wake_words_updates_the_line_in_place(env):
    cfg = Path(env["LLSTT_CONFIG"])
    cfg.write_text(f'# top\n{OWNER_LINE}\n: "${{LLSTT_WAKE:=wake}}"; export LLSTT_WAKE\n')
    assert cli(env, "wake-words", "nybble,claude").returncode == 0
    assert cfg.read_text() == '# top\nexport LLSTT_WAKE_WORDS="nybble,claude"  # my words\n: "${LLSTT_WAKE:=wake}"; export LLSTT_WAKE\n'
    assert cli(env, "wake-words", "robo").returncode == 0
    assert cfg.read_text().count("LLSTT_WAKE_WORDS") == 1
    assert json.loads(cli(env, "wake-words", "--json").stdout)["wake_words"] == ["robo"]


def test_wake_words_default_style_and_no_duplicates(env):
    cfg = Path(env["LLSTT_CONFIG"])
    assert cli(env, "wake-words", "robo,bot").returncode == 0
    assert cli(env, "wake-words", "bot,robo").returncode == 0
    text = cfg.read_text()
    assert text.count("LLSTT_WAKE_WORDS") == 2  # one line: ':= ' and 'export'
    assert text.count('LLSTT_WAKE_WORDS:=bot,robo') == 1


def test_wake_test_gate(env):
    cli(env, "wake-words", "nybble,claude")
    r = json.loads(cli(env, "wake-test", "Nybble, this is a test.", "--json").stdout)
    assert (r["accepted"], r["delivered"]) == (True, "This is a test.")
    r = json.loads(cli(env, "wake-test", "this is a test.", "--json").stdout)
    assert (r["accepted"], r["delivered"], r["reason"]) == (False, "", "no wake word")
    assert cli(env, "wake-test", "Nybble.").stdout.startswith("accepted: wake word alone")
    assert cli(env, "wake-test", "hello there").stdout.startswith("ignored: no wake word")
    cli(env, "wake", "always")
    assert json.loads(cli(env, "wake-test", "hello there", "--json").stdout)["accepted"] is True


def test_wake_words_restarts_a_running_session(env, monkeypatch, capsys):
    import ll_stt
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LLSTT_WAKE_WORDS", "claude,claud")  # the command sets it; monkeypatch restores it
    hf = ll_stt._handsfree()
    calls = []
    monkeypatch.setattr(hf, "running_pid", lambda s: 4242)
    monkeypatch.setattr(hf, "turn_off", lambda s: calls.append("off") or True)
    monkeypatch.setattr(hf, "turn_on", lambda s: calls.append(("on", os.environ["LLSTT_WAKE_WORDS"])) or {"on": True})
    assert ll_stt.main(["wake-words", "robo,bot"]) == 0
    assert calls == ["off", ("on", "robo,bot")]
    assert "restarted so it uses the new wake words" in capsys.readouterr().out
