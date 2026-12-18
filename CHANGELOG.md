# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### 2026-12-18

#### Added

- `ll-stt` CLI: `listen` (silence or push-to-talk stop), `stop`, `cancel`,
  `transcribe`, `serve`, `models`, `status`, `mic-test`, `mode`, `tts`, `until`.
- whisper.cpp engine: a warm `whisper-server` on a private unix socket, with
  `whisper-cli` as the fallback.
- Pinned, SHA-256 verified Whisper models (tiny/base/small, English-only and
  multilingual).
- OpenAI-compatible `POST /v1/audio/transcriptions` on loopback for AICP local
  and other clients, plus `/v1/models` and `/health`.
- Shared audio lock with claude-code-piper-tts, so TTS speech is stopped or
  awaited and held back while listening.
- Detection of a denied microphone permission (pure digital silence).
- Claude Code plugin `whisper-voice-input`: `/listen` puts the transcript in the
  prompt box (draft) or sends it, and `/listen-panel` opens the Voice Input pane.
- Installer, tests and AICP integration notes.
