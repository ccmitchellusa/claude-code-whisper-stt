# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Wake words in the Voice Input pane (feat/wake-words-pane)

#### Added

- `ll-stt wake-words [<comma list>] [--json]` shows or sets the wake words
  (1-10 words, 2-24 letters, lowercased, de-duplicated, first is primary),
  prints the transcriber hint sentence, updates the existing config line in
  place (including a plain `export LLSTT_WAKE_WORDS="..."  # comment`), and
  restarts a running hands-free session so it picks the change up.
- `ll-stt wake-test "<text>" [--json]` shows whether a sentence passes the
  wake-word gate and what is delivered, without any audio.
- The Voice Input pane has a wake words row (primary marked, hint, gate), an
  editable field, `w` Save and `t` Test. `status --json` gains `wake_hint`.

### Barge-in pause and resume (feat/handsfree-pause-resume)

#### Changed

- Barge-in pauses TTS (SIGSTOP) instead of stopping it. The utterance decides
  what happens next: a prompt discards the rest, anything else resumes it.
  `LLSTT_BARGE_IN` is now `pause` (the default), `duck`, `stop` or `off`;
  `true` and `false` still work.
- Hands-free ends an utterance after a 1.0 s pause (was 0.8 s).

#### Added

- Barge-in safety: a hard resume timeout, resuming on every exit path, and
  recovery of players a killed session left paused.
- `aec-test --barge-in`, `--synthetic`, `--models` and `--person-db`.
- Control words in hands-free: "hush" (and "shh", "shush", "quiet") stops only
  the current message, "mute" and "unmute" use Piper's mute. They count only as
  the whole utterance; the word lists are configurable; short utterances get a
  vocabulary prompt.
- A third `aec-test --barge-in` round: "hush" over two queued Piper messages.
- Voice input settings appear as a section of the Piper TTS plugin's Voice pane
  when that plugin is installed (`/listen-panel` opens it), with the standalone
  Voice Input pane as the fallback. The pane title no longer shows the mode.
  Hotkeys no longer clash with Piper's; `ll-stt barge` sets the barge-in mode.
- Volume control words ("volume down", "quieter", "softer", "volume up",
  "louder") step Piper's own volume and confirm it aloud at the new level.

#### Fixed

- aec-test scoring: echo words were removed from the transcript before
  scoring, which also deleted the phrase's own common words. That inflated the
  person WER (27% for a correct transcript) and the echo leak.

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

### Changed (2026-12-18)
- Voice input has its own Voice Input pane again; it no longer draws inside the Piper TTS plugin's Voice pane (each plugin owns its pane). `/listen-panel` opens it.
