"""The ll-stt HTTP server: an OpenAI-compatible transcription endpoint on loopback.

    POST /v1/audio/transcriptions   multipart: file, model, language, prompt,
                                    temperature, response_format
    GET  /v1/models                 the installed models (and the whisper-1 alias)
    GET  /health                    service, model, backend

Contract details and the AICP integration are in docs/aicp-integration.md.
Uploaded audio is written to a private temporary directory, transcribed by
whisper.cpp on this machine and deleted; neither audio nor text is logged.
"""
from __future__ import annotations

import email.parser
import email.policy
import json
import os
import signal
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import ll_stt
from ll_stt import Engine, Settings, SttError

ALIASES = ("whisper-1",)
FORMATS = ("json", "text", "verbose_json", "srt", "vtt")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, param: str | None = None,
                 kind: str = "invalid_request_error"):
        super().__init__(message)
        self.status, self.code, self.message, self.param, self.kind = status, code, message, param, kind


def resolve_model(s: Settings, requested: str) -> str:
    """Map an OpenAI model id to a local model; unknown or uninstalled ids are a 404."""
    name = (requested or "").strip()
    if not name or name in ALIASES:
        return s.model
    for prefix in ("ggml-", "whisper-", "openai/whisper-"):
        if name.startswith(prefix) and name[len(prefix):] in s.manifest["models"]:
            name = name[len(prefix):]
    if name.endswith(".bin"):
        name = name[:-4]
    if name not in s.manifest["models"]:
        raise ApiError(404, "model_not_found", f"The model '{requested}' does not exist.", "model")
    if not ll_stt.model_installed(s, name):
        raise ApiError(404, "model_not_found", f"The model '{requested}' is not installed on this machine.", "model")
    return name


def parse_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    if not content_type.lower().startswith("multipart/form-data"):
        raise ApiError(400, "invalid_content_type", "Send the audio as multipart/form-data.")
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    if not msg.is_multipart():
        raise ApiError(400, "invalid_multipart", "The multipart body could not be parsed.")
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is not None:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8", errors="replace")
    return fields, files


def _stamp(seconds: float, sep: str) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d}{sep}{ms:03d}"


def captions(segments: list[dict], kind: str) -> str:
    lines = ["WEBVTT", ""] if kind == "vtt" else []
    sep = "." if kind == "vtt" else ","
    for i, seg in enumerate(segments, 1):
        if kind == "srt":
            lines.append(str(i))
        lines.append(f"{_stamp(seg['start'], sep)} --> {_stamp(seg['end'], sep)}")
        lines.append(ll_stt.clean_text(seg["text"]))
        lines.append("")
    return "\n".join(lines)


class App:
    def __init__(self, s: Settings):
        self.s = s
        self.engine = Engine(s)
        self.tmp = ll_stt.private_dir(s.run_dir / "uploads")

    def health(self) -> dict:
        return {"service": "ll-stt", "status": "ok", "model": self.s.model, "backend": self.engine.backend,
                "language": self.s.language, "max_upload_bytes": self.s.max_upload,
                "max_audio_seconds": self.s.max_request_seconds}

    def models(self) -> dict:
        now = int(time.time())
        data = [{"id": alias, "object": "model", "created": now, "owned_by": "ll-stt", "root": self.s.model}
                for alias in ALIASES]
        for name, info in self.s.manifest["models"].items():
            if ll_stt.model_installed(self.s, name):
                data.append({"id": name, "object": "model", "created": now, "owned_by": "ll-stt",
                             "english_only": info["english_only"], "default": name == self.s.model})
        return {"object": "list", "data": data}

    def transcribe(self, fields: dict[str, str], files: dict[str, tuple[str, bytes]]) -> tuple[str, bytes]:
        if "file" not in files or not files["file"][1]:
            raise ApiError(400, "missing_file", "A non-empty 'file' part is required.", "file")
        fmt = (fields.get("response_format") or "json").strip()
        if fmt not in FORMATS:
            raise ApiError(400, "unsupported_response_format", f"response_format must be one of {', '.join(FORMATS)}.", "response_format")
        model = resolve_model(self.s, fields.get("model", ""))
        try:
            language = ll_stt.language_for(self.s, model, fields.get("language") or None)
        except SttError as err:
            raise ApiError(400, err.code, err.message, "language") from err
        temperature = None
        if fields.get("temperature"):
            try:
                temperature = min(1.0, max(0.0, float(fields["temperature"])))
            except ValueError as exc:
                raise ApiError(400, "invalid_temperature", "temperature must be a number.", "temperature") from exc
        prompt = (fields.get("prompt") or "")[:1000]

        with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
            src = Path(tmp) / "upload"
            src.write_bytes(files["file"][1])
            wav = Path(tmp) / "audio.wav"
            try:
                seconds = ll_stt.to_wav16k(self.s, src, wav)
            except SttError as err:
                raise ApiError(400, err.code, err.message, "file") from err
            if seconds > self.s.max_request_seconds:
                raise ApiError(413, "audio_too_long", f"Audio longer than {self.s.max_request_seconds:g} seconds is refused.", "file")
            started = time.time()
            try:
                result, backend = self.engine.transcribe(wav, model, language, prompt, temperature)
            except SttError as err:
                raise ApiError(500, err.code, err.message, kind="server_error") from err
        text = ll_stt.clean_text(result["text"])
        ll_stt.log(self.s, f"request: {seconds:.1f}s audio, {model}, {int((time.time() - started) * 1000)}ms via {backend}, {len(text)} chars")
        usage = {"type": "duration", "seconds": max(1, int(round(seconds)))}
        if fmt == "json":
            return "application/json", json.dumps({"text": text, "usage": usage}).encode()
        if fmt == "text":
            return "text/plain; charset=utf-8", (text + "\n").encode()
        if fmt == "verbose_json":
            segments = [{**seg, "text": ll_stt.clean_text(seg["text"])} for seg in result["segments"]]
            body = {"task": "transcribe", "language": result.get("language") or language, "duration": round(seconds, 3),
                    "text": text, "segments": segments, "usage": usage}
            return "application/json", json.dumps(body).encode()
        return ("text/vtt; charset=utf-8" if fmt == "vtt" else "application/x-subrip; charset=utf-8",
                captions(result["segments"], fmt).encode())


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ll-stt"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # request lines only; never bodies
            ll_stt.log(app.s, "http " + (fmt % args))

        def _send(self, status: int, ctype: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: dict) -> None:
            self._send(status, "application/json", json.dumps(obj).encode())

        def _error(self, err: ApiError) -> None:
            self._json(err.status, {"error": {"message": err.message, "type": err.kind, "param": err.param, "code": err.code}})

        def _refuse_browsers(self) -> bool:
            # A web page can POST a form to loopback without a CORS preflight. Browsers
            # always send Origin on such requests and server-side clients do not, so
            # refusing any Origin keeps pages out without needing a credential.
            if self.headers.get("Origin"):
                self._error(ApiError(403, "browser_origin_refused", "Browser requests are not accepted.", kind="permission_error"))
                return True
            return False

        def _path(self) -> str:
            return self.path.split("?", 1)[0].rstrip("/") or "/"

        def do_GET(self):  # noqa: N802
            if self._refuse_browsers():
                return
            path = self._path()
            if path in ("/health", "/v1/health"):
                self._json(200, app.health())
            elif path == "/v1/models":
                self._json(200, app.models())
            elif path.startswith("/v1/models/"):
                wanted = path[len("/v1/models/"):]
                found = [m for m in app.models()["data"] if m["id"] == wanted]
                if found:
                    self._json(200, found[0])
                else:
                    self._error(ApiError(404, "model_not_found", f"The model '{wanted}' does not exist.", "model"))
            else:
                self._error(ApiError(404, "not_found", "No such route."))

        def do_POST(self):  # noqa: N802
            if self._refuse_browsers():
                self.close_connection = True
                return
            if self._path() not in ("/v1/audio/transcriptions", "/audio/transcriptions"):
                self.close_connection = True
                self._error(ApiError(404, "not_found", "No such route."))
                return
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                self.close_connection = True
                self._error(ApiError(411, "length_required", "Content-Length is required."))
                return
            if int(length) > app.s.max_upload:
                self.close_connection = True
                # Drain (and discard) a modestly oversized body so the client reads the 413
                # instead of a broken pipe; anything far larger is simply cut off.
                remaining = int(length) if int(length) <= 8 * app.s.max_upload else 0
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 1 << 16))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                self._error(ApiError(413, "file_too_large", f"Uploads are limited to {app.s.max_upload // (1024 * 1024)} MB.", "file"))
                return
            body = self.rfile.read(int(length))
            try:
                fields, files = parse_form(self.headers.get("Content-Type", ""), body)
                ctype, out = app.transcribe(fields, files)
                self._send(200, ctype, out)
            except ApiError as err:
                self._error(err)
            except Exception as exc:  # noqa: BLE001 - never leak a traceback to the client
                ll_stt.log(app.s, f"request failed: {type(exc).__name__}")
                self._error(ApiError(500, "server_error", "Transcription failed.", kind="server_error"))

    return Handler


def run(s: Settings) -> int:
    app = App(s)
    server = ThreadingHTTPServer((s.host, s.port), make_handler(app))
    server.daemon_threads = True
    pid_file = ll_stt.server_pid_file(s)
    pid_file.write_text(f"{os.getpid()}\n")
    app.engine.start()
    ll_stt.log(s, f"serving {s.model} via {app.engine.backend} on {s.base_url}")

    def shutdown(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        app.engine.stop()
        server.server_close()
        if ll_stt.read_pid(pid_file) == os.getpid():
            pid_file.unlink(missing_ok=True)
        ll_stt.log(s, "server stopped")
    return 0
