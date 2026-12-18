# Whisper STT voice input for the Pi coding agent

A [Pi](https://github.com/earendil-works/pi) package that gives Pi sessions the same voice
input capabilities as the Claude Code plugin in this repository. It drives `bin/ll-stt`
and the local whisper.cpp daemon, so audio never leaves this machine:

- `/listen`: speak a prompt, transcribe locally, and review in the editor (or send immediately).
- `/listen hold`: push to talk (record until stopped).
- Hands-free mode: `/listen on|off`, wake word ("Claude, …"), barge-in (pause/resume of TTS), control words (hush, mute/unmute, volume up/down), auto-pause and session limit.
- Keyboard shortcut `Ctrl+Shift+L` for push to talk.
- Clear always-visible microphone indicators: status line in footer (`ctx.ui.setStatus`) and a widget above the editor (`ctx.ui.setWidget`).
- Voice Input overlay (`/listen-panel` or `/listen panel`): status, models, mic test, mode, wake mode, barge-in, ends-on, and server controls.

## Install

You need a checkout of this repository set up once (`./install.sh` in the repository root downloads and verifies a Whisper model, builds the capture helper, and starts the server). `ffmpeg` and `whisper-cpp` (or `sox` / `rec`) are required.

Then install the package from the checkout:

```bash
pi install /path/to/claude-code-whisper-stt/pi-extension
```

That is a local-path install: Pi loads the extension directly from the checkout without copying it, so `git pull` updates it (run `/reload` in Pi).

Try it for one session without installing:

```bash
pi -e /path/to/claude-code-whisper-stt/pi-extension
```

The extension automatically finds the checkout in the parent folder. If you move or publish the package elsewhere, point it at the checkout with an environment variable:

```bash
export LLSTT_PROJECT_DIR=/path/to/claude-code-whisper-stt
```

Remove it with:

```bash
pi remove /path/to/claude-code-whisper-stt/pi-extension
```

## What it does

### Voice Input & Drafting

- `/listen`: records audio from your microphone until a pause (or silence timeout), transcribes locally using `whisper.cpp`, and inserts the text into the editor prompt as a draft for review.
- If text is already in the editor, the transcript is appended with a leading space.
- If `mode` is configured to `send`, the transcript is submitted directly as a user prompt.
- `/listen hold`: records continuously until `/listen`, `/listen stop`, or `Ctrl+Shift+L` finishes the recording.
- `/listen stop`: finishes and transcribes the recording in progress.
- `/listen cancel`: discards the recording in progress.
- `Ctrl+Shift+L`: push-to-talk keyboard shortcut to start or finish recording.

### Hands-free Mode

- `/listen on`: starts hands-free background listening with `scripts/handsfree.py`.
- `/listen off`: stops hands-free listening.
- **Wake word**: in `wake` mode, speech starting with the wake word (e.g. "Claude, run the test suite") is transcribed and delivered. In `always` mode, every utterance becomes a prompt.
- **Barge-in**: pauses or ducks TTS playback while you speak, resuming or discarding speech appropriately.
- **Control words**: single-word commands like `hush` (stop current speech), `mute`, `unmute`, `volume down`, `volume up`.
- **Auto-pause**: hands-free automatically pauses when the screen locks or orchestration pauses, and resumes when unlocked.
- **Session limit**: automatically limits continuous microphone sessions for privacy.

### Indicators

While the microphone is open, Pi displays clear always-visible indicators:

- **Footer status line**: shows `mic: listening…` during single-shot recording, or `mic: hands-free listening` / `mic: hands-free paused (reason)`.
- **Widget above editor**: shows a red indicator banner while the microphone is open (`● HANDS-FREE ON...` or `● LISTENING...`), or yellow when paused (`❚❚ HANDS-FREE PAUSED...`).

## Commands

| Command | Description |
|---|---|
| `/listen` | Start single-shot recording, or finish if listening |
| `/listen hold` | Push to talk: record until stopped |
| `/listen stop` | Finish recording and transcribe |
| `/listen cancel` | Cancel recording and discard audio |
| `/listen on` | Start hands-free listening |
| `/listen off` | Stop hands-free listening |
| `/listen status` | Show current STT configuration and server status |
| `/listen panel`, `/listen-panel` | Open the Voice Input settings overlay |

## The Voice Input Overlay

Pi has no docked side pane, so settings and controls are presented in a keyboard-driven overlay opened by `/listen-panel` or `/listen panel`.

| Key | Action |
|---|---|
| `Tab`, `Shift+Tab`, `1`, `2` | Switch between Settings & Actions and Models tabs |
| `↑` `↓` | Navigate rows |
| `←` `→` | Change/cycle highlighted setting value |
| `Enter`, `Space` | Activate selected action or toggle setting |
| `f` | Toggle hands-free on/off |
| `l` | Toggle listen |
| `h` | Listen until stopped (hold) |
| `x` | Stop and transcribe |
| `c` | Cancel recording |
| `k` | Run 3-second microphone level test |
| `r` | Refresh status |
| `Esc`, `q` | Close overlay |

**Settings & Actions Tab**:
- Toggle hands-free and listening states.
- Run microphone level test.
- Mode: `draft (review first)` vs `send (immediately)`.
- Hands-free wake: `wake word` vs `every utterance (always)`.
- Barge-in policy: `pause`, `duck`, `stop`, `off`.
- Ends on: `silence` (pause detection) vs `stop only`.
- TTS policy while listening: `stop`, `wait`, `ignore`.
- Server: Start / stop the local whisper transcription server.

**Models Tab**:
- Lists all Whisper models with size, English/multilingual capability, and installation state.
- Select any model with `Enter` to switch to it (downloads automatically if not already installed).

## Develop

```bash
cd pi-extension
npm install
npm test          # Node.js built-in test runner, no audio/microphone needed
npm run typecheck # TypeScript strict type check
```

The test suite mocks the Pi extension context and CLI execution, verifying events, commands, shortcut dispatch, inbox polling, and overlay rendering without touching hardware.

| File | Purpose |
|---|---|
| `src/index.ts` | Extension lifecycle hooks, commands, shortcuts, timers, and footer/widget indicators |
| `src/cli.ts` | Process runner and typed interface to `bin/ll-stt` |
| `src/panel.ts` | Keyboard-operable Voice Input TUI overlay |
| `src/text.ts` | Text formatting, status lines, widgets, and reason strings |
