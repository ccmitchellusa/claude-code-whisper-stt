"""The OpenAI-compatible endpoint contract that AICP's openai-compatible STT adapter relies on.

See docs/aicp-integration.md. The server runs on a free loopback port with its own data
dir; requests are built the way AICP's adapter builds them (multipart file
'recording.wav', model, language as a primary subtag, response_format json).
"""
import json
import time
import urllib.error
import urllib.request
import uuid

import pytest

from conftest import FIXTURE, MODEL, cli, needs_whisper

pytestmark = needs_whisper


def form(fields, file_bytes=None, filename="recording.wav"):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    if file_bytes is not None:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 "Content-Type: audio/wav\r\n\r\n").encode() + file_bytes + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import os
    from conftest import free_port, MODEL_DIR
    tmp = tmp_path_factory.mktemp("srv")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "LLSTT_CONFIG": str(tmp / "config.sh"),
           "LLSTT_DATA_DIR": str(tmp / "data"), "LLSTT_MODEL_DIR": str(MODEL_DIR), "LLSTT_MODEL": MODEL,
           "LLSTT_PORT": str(free_port()), "LLSTT_LOG": str(tmp / "log"), "LLSTT_MAX_UPLOAD_MB": "1",
           "LLSTT_MAX_REQUEST_SECONDS": "30"}
    r = cli(env, "serve", "start", timeout=90)
    assert r.returncode == 0, r.stderr + (tmp / "log").read_text()
    base = f"http://127.0.0.1:{env['LLSTT_PORT']}"
    yield base, env, tmp
    cli(env, "serve", "stop")


def post(base, fields, file_bytes=None, headers=None, path="/v1/audio/transcriptions"):
    body, ctype = form(fields, file_bytes)
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers={"Content-Type": ctype, "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.headers.get("Content-Type"), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type"), err.read()


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as resp:
        return json.loads(resp.read())


AUDIO = FIXTURE.read_bytes()


def test_health(server):
    base, _, _ = server
    h = get(base, "/health")
    assert h["service"] == "ll-stt" and h["model"] == MODEL
    assert h["backend"] in ("whisper-server", "whisper-cli")


def test_aicp_shaped_request(server):
    base, _, _ = server
    status, ctype, body = post(base, {"model": "whisper-1", "language": "en", "response_format": "json"}, AUDIO)
    assert status == 200 and ctype.startswith("application/json")
    data = json.loads(body)
    assert "quick brown" in data["text"].lower()
    assert data["text"] == data["text"].strip()


def test_local_model_name_and_no_model(server):
    base, _, _ = server
    for fields in ({"model": MODEL}, {"model": f"ggml-{MODEL}"}, {}):
        status, _, body = post(base, fields, AUDIO)
        assert status == 200, body


def test_text_verbose_and_captions(server):
    base, _, _ = server
    status, ctype, body = post(base, {"response_format": "text"}, AUDIO)
    assert status == 200 and ctype.startswith("text/plain") and b"quick" in body.lower()
    status, _, body = post(base, {"response_format": "verbose_json"}, AUDIO)
    v = json.loads(body)
    assert v["task"] == "transcribe" and v["segments"] and 3.0 < v["duration"] < 4.0
    status, _, body = post(base, {"response_format": "srt"}, AUDIO)
    assert body.startswith(b"1\n00:00:00,000 --> ")
    status, _, body = post(base, {"response_format": "vtt"}, AUDIO)
    assert body.startswith(b"WEBVTT")


def err(body):
    return json.loads(body)["error"]


def test_unknown_model_is_404(server):
    status, _, body = post(server[0], {"model": "gpt-4o-transcribe"}, AUDIO)
    assert status == 404 and err(body)["code"] == "model_not_found" and err(body)["param"] == "model"


def test_language_refused_on_english_model(server):
    status, _, body = post(server[0], {"language": "fr"}, AUDIO)
    assert status == 400 and err(body)["code"] == "unsupported_language"


def test_missing_file_and_bad_format(server):
    status, _, body = post(server[0], {"model": "whisper-1"})
    assert status == 400 and err(body)["code"] == "missing_file"
    status, _, body = post(server[0], {"response_format": "mp3"}, AUDIO)
    assert status == 400 and err(body)["code"] == "unsupported_response_format"


def test_undecodable_audio(server):
    status, _, body = post(server[0], {}, b"this is not audio" * 10)
    assert status == 400 and err(body)["code"] == "audio_unreadable"


def test_upload_limit_is_413(server):
    status, _, body = post(server[0], {}, b"\0" * (1024 * 1024 + 10))
    assert status == 413 and err(body)["code"] == "file_too_large"


def test_browser_origin_is_refused(server):
    status, _, body = post(server[0], {}, AUDIO, headers={"Origin": "https://example.com"})
    assert status == 403 and err(body)["code"] == "browser_origin_refused"


def test_models_list(server):
    ids = [m["id"] for m in get(server[0], "/v1/models")["data"]]
    assert "whisper-1" in ids and MODEL in ids


def test_unknown_route(server):
    status, _, _ = post(server[0], {}, AUDIO, path="/v1/audio/translations")
    assert status == 404


def test_cli_uses_the_warm_server(server):
    _, env, _ = server
    r = cli(env, "transcribe", str(FIXTURE), "--json")
    assert json.loads(r.stdout)["backend"] == "server"


def test_neither_audio_nor_text_is_logged(server):
    _, _, tmp = server
    post(server[0], {}, AUDIO)
    time.sleep(0.2)
    log = (tmp / "log").read_text().lower()
    assert "quick brown" not in log
    assert "chars" in log  # sizes are logged, words are not
    # Uploads are deleted after each request.
    assert not any((tmp / "data" / "run" / "uploads").iterdir())
