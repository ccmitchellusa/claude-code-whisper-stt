# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Hands-free (feat/full-duplex)

#### Added

- `ll-stt handsfree on|off|status|run`: continuous listening with VAD
  segmentation, and `/listen on|off` in the Claude Code plugin.
- Echo cancellation through a Swift capture helper on macOS voice processing
  (`ll-stt build-helper`), with a half-duplex fallback that mutes the mic
  while TTS speaks.
- Barge-in: speaking over Piper runs its stop command and holds its audio lock
  until the utterance ends.
- Wake-word gate ("Claude, …", configurable, or `always`) with a follow-up
  window after a bare wake word.
- Privacy controls: an explicit on/off, a pane indicator and status line,
  pausing with the mic closed on screen lock or pause files, a maximum session
  length, and turning off when the Claude Code session ends.
- `ll-stt aec-test` to measure echo leakage and double-talk word error rate.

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
