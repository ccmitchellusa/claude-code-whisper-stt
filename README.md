# Whisper speech to text for Claude Code

Talk to Claude Code instead of typing. `/listen` records from your microphone
until you pause, transcribes the recording on your own machine with
[whisper.cpp](https://github.com/ggml-org/whisper.cpp), and puts the text in the
prompt box for you to review and send. The same engine runs as a local
OpenAI-compatible transcription server (`POST /v1/audio/transcriptions` on
127.0.0.1), so AICP Chat on a local deployment, or any other OpenAI-style
client, can use it too.

It is the listening half of [claude-code-piper-tts](https://github.com/ccmitchellusa/claude-code-piper-tts),
and it shares that project's audio lock so the microphone never records Claude
reading a response aloud.

## Privacy: everything stays on this machine

- Recording is a local ffmpeg (or sox) process reading the default input device.
- Transcription is whisper.cpp running locally. No cloud API exists in this
  project, and no audio, text or telemetry is sent anywhere.
- Recordings are written to a private temporary directory and deleted once
  transcribed. Use `--save` only if you want to keep one.
- The server binds a loopback address only (a non-loopback `LLSTT_HOST` is
  refused) and refuses browser requests.
- Logs (`/tmp/ll-stt.log`) record durations, sizes and error codes, never audio
  or words.
- Recording starts only when you ask for it (`/listen`, `ll-stt listen`).
  Hands-free listening is an explicit on/off with a visible indicator, pauses
  while the screen is locked, and ends at a time limit (see below).

The only network use is the one-time model download from Hugging Face, pinned
to one immutable revision and checked against a SHA-256.

## Why whisper.cpp

whisper.cpp was chosen over faster-whisper for three reasons:

- **Speed on Apple silicon.** whisper.cpp uses Metal. On an M-series Mac,
  base.en transcribes the bundled 3.5 s sample in about 0.1 s with the model
  warm in `whisper-server`, and in about 0.6 s cold through `whisper-cli`.
  faster-whisper (CTranslate2) has no Metal backend and runs on CPU on a Mac.
- **No Python dependencies.** It is one Homebrew package (`brew install
  whisper-cpp`) that provides `whisper-cli` and `whisper-server`. This project's
  own code uses only the Python standard library, so there is no virtualenv,
  numpy or onnxruntime to keep working.
- **Warm server built in.** `whisper-server` keeps a model in memory, which
  `ll-stt serve` runs behind its OpenAI-compatible front end. This mirrors the
  warm Piper daemon in the TTS project.

## Install

```bash
./install.sh
```

The installer checks for `python3` (3.9 or later, which macOS provides),
`curl`, whisper.cpp and ffmpeg, and offers to `brew install` whatever is
missing. It writes `~/.config/ll-stt/config.sh` (an existing config is kept),
downloads the model and **verifies its hash**, then starts the server. It does
not touch Claude Code's settings.

Flags:

- `--model NAME`: install and select another model (default `base.en`)
- `--no-server`: do not start the server
- `--no-helper`: do not build the Swift capture helper. It is built on macOS
  when `swiftc` is present (Xcode Command Line Tools) and provides echo
  cancellation for hands-free listening.
- `--with-plugin`: also add this repo as a Claude Code plugin marketplace and
  install the plugin
- `-y`, `--yes`: never prompt, and install missing Homebrew packages without
  asking. When stdin is not a terminal the installer never prompts, and missing
  packages are reported instead of installed.

Prerequisites, if you prefer to install them yourself:

```bash
brew install whisper-cpp ffmpeg
```

sox (`brew install sox`, whose `rec` records audio) also works as the recorder,
but ffmpeg is still needed to transcribe anything other than 16 kHz mono WAV.

### Microphone permission (macOS)

macOS asks for microphone access the first time a program records, and it asks
on behalf of the **terminal app** (Terminal, iTerm2, Ghostty, the VS Code
terminal and so on), not ffmpeg. Run `bin/ll-stt mic-test` once and allow the
prompt. If access was denied, macOS hands the recorder pure digital silence;
`ll-stt` detects this and reports `microphone_silent`. To fix it, enable your
terminal in **System Settings > Privacy & Security > Microphone**, then restart
the terminal.

## Usage

```bash
bin/ll-stt listen                 # speak; a 1.5 s pause ends it; the text is printed
bin/ll-stt listen --until stop    # push to talk: record until 'll-stt stop' (or the 30 s cap)
bin/ll-stt stop                   # finish now and transcribe
bin/ll-stt cancel                 # discard the recording
bin/ll-stt transcribe memo.m4a    # any format ffmpeg reads
bin/ll-stt mic-test               # three seconds, then the level and a verdict
bin/ll-stt status                 # model, recorder, server, TTS lock
bin/ll-stt models                 # list; models install|use|rm NAME
bin/ll-stt serve start|stop|restart|status|logs
```

Add `--json` to any command for machine-readable output.

Exit codes: 0 ok, 1 error, 2 usage, 3 nothing heard, 4 cancelled.

Pipe it anywhere:

```bash
bin/ll-stt listen | pbcopy
```

How listening ends: the first 300 ms measure the room's noise floor. A 30 ms
frame counts as speech when it is louder than both `LLSTT_SPEECH_DB` (-45 dBFS)
and the floor plus `LLSTT_SPEECH_MARGIN_DB` (10 dB). After speech, a pause of
`LLSTT_SILENCE_SECONDS` (1.5 s) ends the recording; with no speech within
`LLSTT_START_TIMEOUT` (8 s) it gives up with "nothing heard". `LLSTT_MAX_SECONDS`
(30 s) caps every recording. Long leading and trailing silence is trimmed
before transcription, because Whisper tends to invent words in silence.

Configuration lives in `~/.config/ll-stt/config.sh`; `config.example.sh`
documents every option. Environment variables override the file:

```bash
LLSTT_MODEL=small.en bin/ll-stt transcribe interview.wav
```

## Claude Code plugin

`claude-code-plugin/` is a Claude Code plugin (`whisper-voice-input`):

- **`/listen`**: start listening. The status line shows `mic: listening…`.
  Pause and the transcript lands in the prompt box at the cursor, shown in
  italics until you edit it. Review it, edit it, press Enter. `/listen` again
  while listening finishes at once. `/listen hold` records until `/listen`
  again (push to talk), and `/listen cancel` discards. The command runs
  immediately even while Claude is working, so you can dictate the next prompt
  during a turn.
- **Mode**: `draft` (the default) leaves the text in the box. `send` submits it
  as your prompt straight away. Draft is the default because speech
  recognition makes mistakes, and a wrong word in an instruction to an agent is
  worth catching first.
- **`/listen on` / `/listen off`**: hands-free (below). While it is on, `/listen`
  alone just reminds you to speak.
- **`/listen-panel`**: opens the Voice Input pane, which this plugin owns (the
  Piper TTS plugin keeps its own Voice pane for speech output). It shows model, language,
  recorder, server state and TTS lock, plus buttons for Listen, Listen until
  stopped, Stop and transcribe, Cancel and Mic test. It also has toggles for
  mode (draft or send), how listening ends (pause or stop only) and the TTS
  policy, a server start/stop button, the last transcript, and the model list
  with Use / Install and use.

Install it from this repo as a marketplace:

```bash
claude plugin marketplace add /path/to/claude-code-whisper-stt
claude plugin install whisper-voice-input@whisper-stt-plugins
# or, for one session:
claude --plugin-dir /path/to/claude-code-whisper-stt/claude-code-plugin
```

Then set `projectDir` (plugin `whisper-voice-input`, in `/config`) to the
absolute path of this checkout; a leading `~` is expanded. An installed plugin
runs from the plugin cache and cannot find the checkout on its own. Until you
set it, the pane shows a single red line saying so.

In the pane, `f` turns hands-free on or off, `l` starts listening, `h` starts
push to talk, `x` stops and transcribes, `c` cancels and `k` runs the mic
test. `w` saves the wake words and `t` tests them. None of these keys clash with
the Piper Voice pane's own. The wake words row lists the words (the primary
marked), the transcriber hint and the gate, with a text field (comma list;
Enter or `w` saves) and a Test button that checks a sample such as "Nybble,
this is a test." against the gate without any audio. The pane
shows the hands-free indicator, model, mode, wake words, barge-in mode
(`ll-stt barge pause|duck|stop|off`), the control words, the mic test and
the server.

## Pi coding agent extension

`pi-extension/` is a [Pi](https://github.com/earendil-works/pi) package (`pi-whisper-voice-input`):

- **`/listen`**: records from your microphone, transcribes locally, and inserts the text into the editor prompt as a draft for review (or submits directly in `send` mode). `/listen again` finishes recording. `/listen hold` records until stopped (push to talk). `/listen cancel` discards.
- **Push to talk shortcut**: `Ctrl+Shift+L` starts or finishes recording.
- **`/listen on` / `/listen off`**: hands-free listening with wake words ("Claude, …"), echo cancellation, barge-in, control words (`hush`, `mute`, `volume down`), and auto-pause.
- **Always-visible indicator**: status line in footer (`ctx.ui.setStatus`) and indicator widget above the editor (`ctx.ui.setWidget`) whenever the microphone is open or paused.
- **`/listen-panel`**: keyboard-operable Voice Input overlay for settings, mic test, mode, barge-in, and Whisper models.

Install the package from your checkout:

```bash
pi install /path/to/claude-code-whisper-stt/pi-extension
# or try it for one session:
pi -e /path/to/claude-code-whisper-stt/pi-extension
```

See [pi-extension/README.md](pi-extension/README.md) for full details.

## Hands-free (full duplex)

```bash
bin/ll-stt build-helper        # once: the echo-cancelling capture helper (Swift, about 30 s)
bin/ll-stt handsfree on        # background; /listen on in Claude Code
bin/ll-stt handsfree status
bin/ll-stt handsfree off       # /listen off
bin/ll-stt handsfree run       # foreground in a terminal: prints each accepted utterance
```

Hands-free listens continuously, with no button to press. An energy VAD
segments what you say into utterances: one starts after 250 ms of speech and
ends after a 1.0 s pause (`LLSTT_HF_SILENCE_SECONDS`). Each utterance is
transcribed locally and then gated:

- **Wake word** (`LLSTT_WAKE=wake`, the default): only an utterance that
  starts with "Claude" becomes a prompt, as in "Claude, run the tests" or
  "Hey Claude: …". Matching ignores case and the punctuation after the name;
  the wake word itself is removed and the rest is delivered. "Claude." on its
  own opens a 10 s window in which the next utterance needs no wake word.
  Configure the words with `LLSTT_WAKE_WORDS` (default `claude,claud`). The
  transcriber is primed with the first word ("The assistant's name is
  Claude.") so Whisper spells it consistently.
- **Always** (`ll-stt wake always`): every utterance becomes a prompt.

Show or change the wake words from the CLI or the Voice Input pane:

```
ll-stt wake-words                       # show them, the transcriber hint and the gate
ll-stt wake-words "nybble, nibble"      # set: 1-10 words, 2-24 letters each (an internal ' or -
                                        # is fine), lowercased, de-duplicated; the first is primary
ll-stt wake-test "Nybble, run it."      # no audio: accepted or ignored, and the text delivered
```

Setting the words rewrites the `LLSTT_WAKE_WORDS` line in the config in place
(whichever form it has, keeping its comment). A running hands-free session
reads its settings once when it starts, so `wake-words` restarts it to apply
the change and says so; otherwise the next session uses them. Add `--json` for
machine-readable output.

In Claude Code, an accepted utterance goes into the prompt box as a draft, or
is submitted in `send` mode, exactly as with `/listen`.

### Echo cancellation and barge-in

`helpers/ll-stt-capture.swift` is a small capture program built locally with
`swiftc`; no Xcode project is needed. It records through AVAudioEngine with
macOS's voice-processing I/O (`setVoiceProcessingEnabled`), which is the echo
canceller FaceTime uses, and streams 16 kHz mono PCM to the Python side. The
canceller references everything the Mac plays, so Piper's speech through
`afplay` is removed from the microphone signal. Other apps' audio is no longer
ducked while it runs.

With echo cancellation (**full duplex**):

- Claude's speech is not transcribed. Measured on an Apple-silicon MacBook Pro
  with its built-in speakers and microphone (`ll-stt aec-test --no-person`):
  with cancellation, 0% of a Piper sentence's words reached the transcript
  and the residual level was -51 to -57 dBFS; without it, 95% of the words
  were transcribed, at -22.5 dBFS.
- **Barge-in** (`LLSTT_BARGE_IN`, default `pause`): when you start speaking
  while Piper talks, its playing `afplay`, found through Piper's
  `/tmp/ll-tts-playing.*.pid` files, is frozen with SIGSTOP and falls silent
  within about 100 ms. When your utterance has been transcribed:
  - It **passed the wake word** (a prompt, or "Claude." on its own): the rest
    of the speech is discarded. With `LLSTT_PIPER_DIR` set, this uses Piper's
    own `ll-tts-voice.sh stop`; otherwise the frozen player is ended.
  - **Anything else** (talking to someone in the room, a cough): the player is
    continued with SIGCONT and resumes exactly where it paused.

  A player that Piper starts while you are still talking is paused too.
  `duck` lowers the output volume to `LLSTT_DUCK_LEVEL` (20%) instead of
  freezing, then restores it. `stop` stops the speech as soon as you start, and
  `off` lets you talk over it.

  Paused speech never stays frozen:
  - it resumes after `LLSTT_BARGE_IN_TIMEOUT` (30 s) whatever happens;
  - every other way out resumes it as well: a failed transcription, a pause
    condition, hands-free turning off, or the player exiting on its own;
  - the paused pids are recorded, so if `ll-stt` itself is killed, the next
    hands-free start resumes them.

Without it (the helper is not built, voice processing fails, or
`LLSTT_AEC=off`) hands-free runs **half duplex**. The microphone is deaf
while Piper speaks and for 0.4 s after, so Claude still is not transcribed,
but you cannot interrupt it. `LLSTT_AEC=on` refuses to start without
cancellation instead of falling back.

Measure it on your own Mac:

```bash
bin/ll-stt aec-test                          # you read a phrase while Piper talks, AEC on and off
bin/ll-stt aec-test --synthetic              # no person: a generated voice mixed into the real recording
bin/ll-stt aec-test --models base.en,small.en  # compare models on the same recordings
bin/ll-stt aec-test --barge-in               # the realistic case through hands-free (below)
```

The first three report, with and without cancellation, how much of the TTS
leaked into the transcript and the word error rate of the phrase. Leaked echo
words are not counted against the phrase, and words the person also said are
not counted as leaked.

`--barge-in` runs the real hands-free loop with barge-in `pause`. An
announcement plays and you interrupt it three times:
1. Speak without the wake word: the announcement should pause and then resume.
2. Say "Claude, …": it should pause and then be discarded.
3. With `LLSTT_PIPER_DIR` set, Piper's own `speak.sh` plays two queued
   messages and you say "Hush" during the first: the first should stop and
   the second still play. The test
reports how soon after you started speaking the speech paused, what happened
to it, and the WER of the prompt. With `--no-person` it checks that the
announcement plays through without a false barge-in.

Measured on an Apple-silicon MacBook Pro:
- `--barge-in --no-person` played a 17 s announcement through with no false
  trigger.
- `--synthetic` (the real echo-cancelled recording plus a generated voice at
  -26 and -32 dBFS) gave 0% WER and 0% leak with cancellation, for both
  base.en and small.en. Without cancellation it gave 73 to 88% WER and 95%
  leak.

small.en brings no gain in that test and is about three times slower, so
base.en stays the default. The synthetic test cannot show how the canceller
treats a real voice during double talk; the live `aec-test` and `--barge-in`
can.

### Control words

A short utterance that is *only* a control word acts on Piper and never
reaches the prompt box. It needs no wake word, but "Claude, hush." works too,
and so does a "please" before or after.

| Say | Does |
| --- | --- |
| "Hush", "Shh", "Shush", "Quiet" | Stop only the message playing now; Piper's queue carries on |
| "Mute" | Piper's own `mute` (persistent; also stops what is speaking) |
| "Unmute" | Piper's `unmute`, then it says "Voice on" |
| "Volume down", "Volume lower", "Quieter", "Softer" | Piper's own volume 10% lower, confirmed aloud at the new level ("Volume 80 percent") |
| "Volume up", "Volume higher", "Louder" | Piper's own volume 10% higher, confirmed the same way |

Inside a sentence these are ordinary words: "mute the build log warnings" is
a prompt. Spellings are matched loosely, so "Shh.", "Shhh!", "SSSH." and
"S-H-H-H." are all one word. Utterances of 1.5 s or less are transcribed with
the control words as a vocabulary prompt. In tests with synthesized voices,
base.en wrote "Mute" as "NUT." and "Hush" as "Ash." without the prompt, and
"Mute." and "Hush." with it. The cost is that a burst of noise may be heard as
"Shh". At worst that ends the current message; it can never mute. The words
are configurable (`LLSTT_CONTROL_HUSH`, `_MUTE`, `_UNMUTE`, `_VOLUME_DOWN`,
`_VOLUME_UP`). Mute, unmute and volume need `LLSTT_PIPER_DIR`, and volume needs
a Piper version with `ll-tts-voice.sh volume`. The volume is Piper's
playback volume only, never the system volume. A message that is already
playing keeps its volume, and the next one uses the new level. The log records only `control: hush`, never
the transcript.

### Privacy for an open microphone

- On only when you turn it on. The Voice Input pane shows a red **HANDS-FREE
  ON: microphone open** line, and the status line reads `mic: hands-free
  listening`, for as long as it runs. macOS also shows its orange
  microphone-in-use dot.
- **Pauses with the microphone closed** while the screen is locked, and while
  any file in `LLSTT_PAUSE_FILES` exists (for example an orchestrator's
  "paused" flag). It resumes on its own when the condition clears.
- A **hard maximum session** of `LLSTT_HF_MAX_MINUTES` (60) turns it off. The
  Claude Code plugin also turns it off when the session ends.
- Utterances are transcribed locally and never logged. One that fails the wake
  word is discarded without being written anywhere. An accepted one sits in a
  private (0700) inbox only until the plugin picks it up, and is deleted after
  two minutes if nobody does.

Latency, measured on the same Mac with base.en and the warm server: text is
ready about 0.15 s after the utterance is segmented, which means about 1.15 s
after you stop speaking, because the 1.0 s end-of-utterance pause
(`LLSTT_HF_SILENCE_SECONDS`) has to pass first. It is 1.0 s rather than 0.8 s
so that a pause mid-sentence does not split a prompt, which would leave its
second half without the wake word. Idle CPU
while listening: the helper with voice processing uses about 10% of one core
and the Python side about 0.3%. Without echo cancellation the helper uses
about 0.5%.

## Living with Piper TTS

When [claude-code-piper-tts](https://github.com/ccmitchellusa/claude-code-piper-tts)
is installed, Claude may be talking when you want to speak. Its speech must not
end up in your transcript, so while recording, `ll-stt` holds Piper's audio
lock (`/tmp/ll-tts-audio.lock`, the same `mkdir` lock with a pid and host file)
under the host name `stt`:

- **Queued and new utterances wait.** Piper's `serial` mode (its default)
  waits for the lock, so whatever Claude wants to say next is held until you
  stop talking, then plays. Nothing is lost.
- **What is already playing** follows `LLSTT_TTS_POLICY` (`ll-stt tts ...` or
  the pane):
  - `stop` (default): end the current utterance at once. Only processes named
    in Piper's own `/tmp/ll-tts-playing.*.pid` files that really are audio
    players are signalled, so no other audio on the Mac is touched.
  - `wait`: let it finish first, up to `LLSTT_TTS_WAIT` (30 s).
  - `ignore`: no coordination at all.
- The lock is released as soon as recording ends, before transcription, so
  speech resumes without waiting for Whisper.

Two limits follow from Piper's design. Its `parallel` and `preempt` modes do not
take the lock, so they can still talk over a recording; use `serial`. Piper
waits at most `LLTTS_QUEUE_TIMEOUT` (60 s) before taking a lock anyway, so keep
`LLSTT_MAX_SECONDS` below that (the default is 30). If this process is killed,
the lock is left holding a dead pid, which Piper already treats as stale.

## AICP

`ll-stt serve` is a drop-in endpoint for AICP local's `openai-compatible` STT
provider. From a Rancher Desktop pod it is
`http://192.168.5.2:5112/v1`. The contract, settings and verification are in
[docs/aicp-integration.md](docs/aicp-integration.md).

## Models and licensing

Models are **not** committed. `install.sh` and `ll-stt models install` fetch
them from one pinned revision of
[ggerganov/whisper.cpp](https://huggingface.co/ggerganov/whisper.cpp) and refuse
any file whose SHA-256 differs from `models/manifest.json`. After a file is
verified once, a marker records its hash, size and modification time, so later
runs do not rehash 150 MB every time.

| Model | Size | Notes |
| --- | --- | --- |
| tiny.en | 78 MB | fastest, least accurate |
| **base.en** | 148 MB | default; good dictation accuracy |
| small.en | 488 MB | better on names and jargon; about 3x slower |
| tiny, base, small | 78 to 488 MB | multilingual; set `LLSTT_LANGUAGE` or pass a language |

The OpenAI Whisper weights are MIT licensed, and whisper.cpp and its GGML
conversions are MIT. This project only runs the whisper.cpp binaries as separate
processes. Models live in `~/.local/share/ll-stt/models` (`LLSTT_DATA_DIR`,
`LLSTT_MODEL_DIR`); `LLSTT_MODEL_SOURCE_DIR` copies from a local folder instead
of downloading, still hash-checked.

## Layout

```
bin/ll-stt               the CLI (sources the config, runs scripts/ll_stt.py)
scripts/ll_stt.py        recording, silence detection, TTS lock, models, transcription
scripts/stt_server.py    the OpenAI-compatible HTTP server
scripts/handsfree.py     hands-free: segmentation, wake word, barge-in, pausing
scripts/aec_test.py      echo-cancellation measurement
helpers/ll-stt-capture.swift  capture with macOS voice processing (echo cancellation)
models/manifest.json     pinned model revision and hashes
claude-code-plugin/      the Claude Code plugin (/listen, Voice Input pane)
pi-extension/            the Pi coding agent extension (/listen, /listen-panel)
install.sh, config.example.sh
```

Configuration is `~/.config/ll-stt/config.sh`. Data (models, pid files, the
whisper-server socket) is in `~/.local/share/ll-stt`. The log is
`/tmp/ll-stt.log`.

## Tests

```bash
uv run pytest                          # CLI, server contract, TTS lock, installer
claude plugin test claude-code-plugin  # the plugin, against a mocked engine
claude plugin validate claude-code-plugin
cd pi-extension && npm test            # Pi extension test suite (Node test runner)
```

No test uses a real microphone or plays sound. Listening is tested by having
ffmpeg read a file in real time as if it were the input device
(`LLSTT_FFMPEG_INPUT`), so silence detection, trimming and the TTS lock run as
they do live. The lock tests use lock directories and stand-in processes. The
transcription tests use `tests/fixtures/fox.wav`, a 3.5 s sentence synthesized
locally with Piper's public-domain `en_US-ljspeech-high` voice. They are
skipped when whisper.cpp or a model (tiny.en or base.en in
`~/.local/share/ll-stt/models`, or `LLSTT_TEST_MODEL_DIR`) is missing.

## License

MIT. See [LICENSE](LICENSE).
