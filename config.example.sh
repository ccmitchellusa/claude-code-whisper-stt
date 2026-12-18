# Copy to ~/.config/ll-stt/config.sh and edit (install.sh does this for you).
# Sourced by bin/ll-stt. Real environment variables take precedence over
# anything set here, so you can override per invocation:
#   LLSTT_MODEL=small.en bin/ll-stt transcribe memo.m4a

# --- model ----------------------------------------------------------------
# tiny.en | base.en (default) | small.en | tiny | base | small
# English-only (.en) models are faster and more accurate for English.
: "${LLSTT_MODEL:=base.en}"; export LLSTT_MODEL
# ISO-639-1 code, or auto (multilingual models only).
: "${LLSTT_LANGUAGE:=en}"; export LLSTT_LANGUAGE
# Models live in <LLSTT_DATA_DIR>/models unless LLSTT_MODEL_DIR says otherwise.
# : "${LLSTT_DATA_DIR:=$HOME/.local/share/ll-stt}"; export LLSTT_DATA_DIR
# Copy models from a local folder instead of downloading (still hash-checked).
# export LLSTT_MODEL_SOURCE_DIR=/path/to/ggml-models

# --- listening --------------------------------------------------------------
# silence: stop after a pause; stop: record until 'll-stt stop' (push to talk).
: "${LLSTT_LISTEN_UNTIL:=silence}"; export LLSTT_LISTEN_UNTIL
: "${LLSTT_MAX_SECONDS:=30}"; export LLSTT_MAX_SECONDS
: "${LLSTT_SILENCE_SECONDS:=1.5}"; export LLSTT_SILENCE_SECONDS
# Give up when no speech starts within this many seconds.
: "${LLSTT_START_TIMEOUT:=8}"; export LLSTT_START_TIMEOUT
# A frame counts as speech when louder than both of these (dBFS):
: "${LLSTT_SPEECH_DB:=-45}"; export LLSTT_SPEECH_DB
: "${LLSTT_SPEECH_MARGIN_DB:=10}"; export LLSTT_SPEECH_MARGIN_DB   # above the room's noise floor

# --- microphone -------------------------------------------------------------
# auto (ffmpeg, else sox) | ffmpeg | sox
: "${LLSTT_RECORDER:=auto}"; export LLSTT_RECORDER
# ffmpeg on macOS: an avfoundation audio device name or index, or "default"
# (the system input). List them: ffmpeg -f avfoundation -list_devices true -i ""
: "${LLSTT_INPUT_DEVICE:=default}"; export LLSTT_INPUT_DEVICE
# Full ffmpeg input arguments, replacing the device above (Linux: "-f alsa -i default").
# export LLSTT_FFMPEG_INPUT="-f pulse -i default"

# --- Piper TTS --------------------------------------------------------------
# What to do with claude-code-piper-tts speech while listening, so the mic does
# not record it: stop (end the current utterance; queued ones wait), wait (let
# it finish first), ignore (no coordination at all).
: "${LLSTT_TTS_POLICY:=stop}"; export LLSTT_TTS_POLICY
# Must match LLTTS_LOCK_DIR in the Piper config if you changed it there.
# export LLSTT_TTS_LOCK_DIR=/tmp/ll-tts-audio.lock

# --- Claude Code plugin -----------------------------------------------------
# draft: put the transcript in the prompt box to review; send: submit it at once.
: "${LLSTT_MODE:=draft}"; export LLSTT_MODE

# --- hands-free (ll-stt handsfree on|off, /listen on|off) -------------------
# Echo cancellation: auto (the Swift helper's macOS voice processing when built,
# else half duplex), on (require it), off (half duplex: deaf while TTS speaks).
: "${LLSTT_AEC:=auto}"; export LLSTT_AEC
# wake: only utterances starting with a wake word become prompts; always: every one.
: "${LLSTT_WAKE:=wake}"; export LLSTT_WAKE
: "${LLSTT_WAKE_WORDS:=claude,claud}"; export LLSTT_WAKE_WORDS
# After the wake word alone ("Claude."), the next utterance within this many seconds needs none.
: "${LLSTT_HF_FOLLOWUP_SECONDS:=10}"; export LLSTT_HF_FOLLOWUP_SECONDS
# The pause after speech that ends an utterance.
: "${LLSTT_HF_SILENCE_SECONDS:=1.0}"; export LLSTT_HF_SILENCE_SECONDS
# Hard limit: hands-free turns itself off after this many minutes.
: "${LLSTT_HF_MAX_MINUTES:=60}"; export LLSTT_HF_MAX_MINUTES
# Speaking over TTS (barge-in; needs echo cancellation):
#   pause - freeze it at once; a prompt (wake word) discards the rest, anything else resumes it
#   duck  - lower the output volume instead, then restore it (a prompt still discards)
#   stop  - stop it as soon as you start speaking
#   off   - talk over it
: "${LLSTT_BARGE_IN:=pause}"; export LLSTT_BARGE_IN
# A paused TTS always resumes after this many seconds, whatever happens.
: "${LLSTT_BARGE_IN_TIMEOUT:=30}"; export LLSTT_BARGE_IN_TIMEOUT
# duck: the volume while you speak, as a percentage of the current one.
: "${LLSTT_DUCK_LEVEL:=20}"; export LLSTT_DUCK_LEVEL
# Control words: an utterance that is ONLY one of these (an optional leading wake
# word and "please" allowed) acts on Piper and never becomes a prompt; inside a
# longer sentence they are ordinary words. Comma-separated; spellings are matched
# loosely (Shh, Shhh, SSSH and S-H-H-H are one word).
#   hush   - stop only the message playing now; Piper's queue carries on
#   mute   - Piper's mute (persistent; also stops what is speaking)
#   unmute - Piper's unmute, then it says LLSTT_CONTROL_UNMUTE_REPLY
: "${LLSTT_CONTROLS:=true}"; export LLSTT_CONTROLS
: "${LLSTT_CONTROL_HUSH:=hush,shh,shush,quiet,ssh,ush,shash}"; export LLSTT_CONTROL_HUSH
: "${LLSTT_CONTROL_MUTE:=mute}"; export LLSTT_CONTROL_MUTE
: "${LLSTT_CONTROL_UNMUTE:=unmute}"; export LLSTT_CONTROL_UNMUTE
: "${LLSTT_CONTROL_UNMUTE_REPLY:=Voice on}"; export LLSTT_CONTROL_UNMUTE_REPLY
#   volume down / up - Piper's own volume -/+ 10%, confirmed aloud at the new level
: "${LLSTT_CONTROL_VOLUME_DOWN:=volume lower,volume down,quieter,softer}"; export LLSTT_CONTROL_VOLUME_DOWN
: "${LLSTT_CONTROL_VOLUME_UP:=volume higher,volume up,louder}"; export LLSTT_CONTROL_VOLUME_UP
# The claude-code-piper-tts checkout, so barge-in uses its own 'stop' command
# (otherwise only its audio players are stopped).
# export LLSTT_PIPER_DIR=$HOME/Code/claude-code-piper-tts
# Pause (microphone closed) while any of these files exists; comma-separated.
# export LLSTT_PAUSE_FILES=$HOME/.local/share/my-orchestrator/paused.json

# --- server -----------------------------------------------------------------
# The OpenAI-compatible endpoint for AICP local and other clients. Loopback only.
: "${LLSTT_PORT:=5112}"; export LLSTT_PORT
: "${LLSTT_HOST:=127.0.0.1}"; export LLSTT_HOST
# Start the server in the background after a CLI transcription, so the next one
# is warm (a model held in memory answers in ~0.1s instead of ~0.6s).
: "${LLSTT_SERVER_AUTOSTART:=true}"; export LLSTT_SERVER_AUTOSTART
: "${LLSTT_MAX_UPLOAD_MB:=25}"; export LLSTT_MAX_UPLOAD_MB
: "${LLSTT_MAX_REQUEST_SECONDS:=600}"; export LLSTT_MAX_REQUEST_SECONDS
# export LLSTT_THREADS=4
