# Using ll-stt as AICP local's speech-to-text provider

AICP Chat takes speech input only through server-side speech adapters. The
browser records, the Chat facade transcribes, and the transcript comes back as
an editable draft. On a local deployment (Rancher Desktop or Podman) the
speech-recognition adapter is AICP's **OpenAI-compatible STT adapter**
(provider kind `openai-compatible-stt`). It calls
`POST {endpoint}/v1/audio/transcriptions` on a deployment-configured endpoint.
`ll-stt serve` implements that endpoint on the Mac, using whisper.cpp with a
warm model. No code changes are needed on either side; AICP only needs
configuration.

```
browser (MediaRecorder, 16 kHz WAV)
   |  POST /ui/chat/v1/sessions/{id}:transcribe      (AICP's own route, CSRF, session owner)
   v
AICP Chat facade -> openai-compatible-stt adapter
   |  POST http://192.168.5.2:5112/v1/audio/transcriptions   (pod -> Mac loopback)
   v
ll-stt serve (127.0.0.1:5112) -> whisper-server child on a private unix socket
```

Audio and text stay on the machine. The server binds loopback only, has no
outbound calls, writes each upload to a private temporary directory that is
deleted after the request, and logs sizes and durations but never audio or
words.

## The contract

The server implements this. `tests/test_server.py` checks every line below.

### `POST /v1/audio/transcriptions`

Request: `multipart/form-data` with a `Content-Length` header (chunked uploads
are refused with 411).

| Part | Required | Accepted values |
| --- | --- | --- |
| `file` | yes | Any audio ffmpeg can decode. 16 kHz mono 16-bit WAV (what AICP sends) is used as is. At most `LLSTT_MAX_UPLOAD_MB` (25 MB) and `LLSTT_MAX_REQUEST_SECONDS` (600 s) of audio. |
| `model` | no | `whisper-1` or empty: the server's active model. A local name such as `base.en` (also `ggml-base.en`, `whisper-base.en`) selects that model if it is installed. Anything else returns 404 `model_not_found`. |
| `language` | no | ISO-639-1 (`en`), or a BCP-47 tag (`en-US`), which is cut to its primary subtag. English-only (`.en`) models refuse every other language with 400 `unsupported_language`. `auto` detects the language on multilingual models. |
| `prompt` | no | An initial prompt (vocabulary hints), up to 1000 characters. |
| `temperature` | no | 0 to 1. |
| `response_format` | no | `json` (default), `text`, `verbose_json`, `srt`, `vtt`. |

Responses:

| Status | Body |
| --- | --- |
| 200 `json` | `{"text": "...", "usage": {"type": "duration", "seconds": N}}`. `text` is trimmed, and whisper's non-speech markers such as `[BLANK_AUDIO]` are removed. Silence gives `""`, which AICP maps to `transcript_empty`. |
| 200 `verbose_json` | `{"task", "language", "duration", "text", "segments": [{"id", "start", "end", "text"}], "usage"}` |
| 200 `text` / `srt` / `vtt` | Plain text or captions |
| 400 | `missing_file`, `invalid_content_type`, `invalid_multipart`, `audio_unreadable`, `unsupported_language`, `unsupported_response_format`, `invalid_temperature` |
| 403 | `browser_origin_refused`: any request that carries an `Origin` header |
| 404 | `model_not_found`; `not_found` for other routes (including `/v1/audio/translations`) |
| 411 | `length_required` |
| 413 | `file_too_large`, `audio_too_long` |
| 500 | `server_error`, `transcription_failed` |

Errors use the OpenAI shape: `{"error": {"message", "type", "param", "code"}}`.
AICP maps statuses to its closed reason codes itself (401/403 to
`not_authorized`, 404 to `provider_route_unavailable`, 413 to `audio_too_long`,
429 to `rate_limited`, 5xx to `provider_unavailable`, others to
`provider_rejected`), so the body is diagnostic only. AICP never shows it to
the browser.

### `GET /v1/models` and `GET /health`

`/v1/models` lists `whisper-1` and each installed model.
`/health` returns `{"service": "ll-stt", "status": "ok", "model", "backend", ...}`.
AICP's adapter does not call either one: it reports the configured model as
its only model. Both are there for probes and other clients.

### Authentication

There is none. AICP refuses to send a credential over plain HTTP, and the
server is loopback-only. Instead of a key, the server refuses any request that
carries an `Origin` header. A web page can POST a form to loopback without a
CORS preflight, but browsers always send `Origin` on such requests, while
server-side clients such as AICP's httpx adapter do not. The endpoint also only
transcribes audio the caller uploads. It cannot open the microphone.

## Reaching the Mac from AICP local (Rancher Desktop)

Rancher Desktop's VM forwards `192.168.5.2` (also named `host.lima.internal`)
to the Mac's loopback interface. That is how AICP local's inference profile
already reaches Ollama on the Mac. A pod can therefore reach `ll-stt serve` on
`127.0.0.1:5112` without the server listening on any other interface. This was
verified from the AICP app pod: `/health` answered, and AICP's own
`OpenAICompatibleSpeechToTextAdapter` transcribed `tests/fixtures/fox.wav`
through this server.

Use the **IP address** in the endpoint. AICP's speech endpoint validator
(`speech/provider_endpoint.py`) accepts plain HTTP only for loopback,
private-range IPs, a few single-label service names and `.local`/`.svc` names,
so it refuses `http://host.lima.internal:5112` with
`provider_route_unavailable`. Accepting that name would be an AICP change; it is
not needed, because `192.168.5.2` is a private address and passes.

## AICP settings

These are AICP deployment settings (they come from AICP's `config.py`; nothing
in this repo reads them):

```dotenv
IBMCLOUD_MCP_CHAT_SPEECH_STT_PROVIDER=openai-compatible
IBMCLOUD_MCP_CHAT_SPEECH_STT_ENDPOINT=http://192.168.5.2:5112/v1
IBMCLOUD_MCP_CHAT_SPEECH_STT_MODEL_ID=whisper-1
IBMCLOUD_MCP_CHAT_SPEECH_STT_LANGUAGES=["en-US"]
```

- `MODEL_ID=whisper-1` means "whatever model `ll-stt` has active", so
  `ll-stt models use small.en` changes accuracy without touching AICP. To pin
  the model instead, use its name (`base.en`). The server then returns 404 if
  that model is ever removed, which AICP reports as
  `provider_route_unavailable`.
- `LANGUAGES` must match the model. An `.en` model takes only English tags.
  For other languages, install a multilingual model (`ll-stt models use base`)
  and list their tags, for example `["en-US","fr-FR"]`.
- AICP caps push-to-talk recordings at 60 seconds, well within the server's
  limits.
- Keep `IBMCLOUD_MCP_CHAT_SPEECH_STT_CREDENTIAL_SECRET_REF` empty. A
  credential over plain HTTP is refused by design.

AICP's own Docker Compose speech overlay runs a Speaches container instead.
Either one satisfies the same adapter. `ll-stt` suits a Mac because whisper.cpp
uses Metal on Apple silicon (base.en answers a 3.5 s clip in about 0.1 s warm),
while a Linux container in the VM runs on CPU only.

## Running the server for AICP

```bash
bin/ll-stt serve start      # background; survives the terminal; logs to /tmp/ll-stt.log
bin/ll-stt serve status
curl -s http://127.0.0.1:5112/health
```

To have it start at login, run `bin/ll-stt serve run` (foreground) from a
launchd agent.

## Push-to-talk only in AICP

AICP offers full duplex only through a provider with a server-side streaming
recognition API. `ll-stt serve` is batch (`/v1/audio/transcriptions`), so AICP
Chat uses it for push-to-talk. Claude Code's hands-free mode (`/listen on`)
is local to this project: the microphone, echo cancellation and segmentation
run in `ll-stt`, and no streaming endpoint is exposed.

## Sharing the microphone with Claude Code

The Claude Code `/listen` command and AICP Chat both use the same server for
warm transcription, but they record differently. `/listen` records from the
Mac's microphone through `ll-stt listen`. AICP records in the browser and only
uploads audio. They do not contend for the server: whisper-server handles one
request at a time and the front end queues the rest.
