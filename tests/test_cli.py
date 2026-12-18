"""The CLI: transcribe the bundled sample, and listen through a simulated microphone.

The simulated microphone is ffmpeg reading a file in real time (LLSTT_FFMPEG_INPUT
'-re -i file'), so the silence detection and trimming run exactly as they do on a
real input device, without one.
"""
import json
import subprocess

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
