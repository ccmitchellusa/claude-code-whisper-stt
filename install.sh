#!/bin/bash
# Installer for local Whisper speech to text (claude-code-whisper-stt).
#
# Checks dependencies (offering to install whisper.cpp and ffmpeg with Homebrew),
# writes ~/.config/ll-stt/config.sh if it does not exist, downloads and
# hash-verifies the model, and starts the local transcription server. It edits
# no Claude Code settings: voice input in Claude Code is the plugin in
# claude-code-plugin/ (see --with-plugin).
#
# Usage: install.sh [--model NAME] [--no-server] [--no-helper] [--with-plugin] [-y|--yes]
#   --model NAME   the model to install and select (default base.en)
#   --no-server    do not start the server now
#   --no-helper    do not build the Swift capture helper (echo cancellation for
#                  hands-free listening; built on macOS when swiftc is present)
#   --with-plugin  add this repo as a Claude Code plugin marketplace and install
#                  the whisper-voice-input plugin (needs the claude CLI)
#   -y, --yes      never prompt; install missing Homebrew packages without asking
# When stdin is not a terminal the installer does not prompt either; missing
# packages are then reported, not installed, unless --yes is given.

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}OK${NC} $*"; }
warn() { echo -e "${YELLOW}!!${NC} $*"; }
die()  { echo -e "${RED}ERROR${NC} $*" >&2; exit 1; }

MODEL=""; START_SERVER=1; WITH_PLUGIN=0; ASSUME_YES=0; BUILD_HELPER=1
while [ $# -gt 0 ]; do
  case "$1" in
    --model)       MODEL="${2:-}"; [ -n "$MODEL" ] || die "--model needs a name"; shift ;;
    --no-server)   START_SERVER=0 ;;
    --no-helper)   BUILD_HELPER=0 ;;
    --with-plugin) WITH_PLUGIN=1 ;;
    -y|--yes)      ASSUME_YES=1 ;;
    -h|--help)     sed -n '2,/^set -euo/p' "$0" | sed '$d;s/^# \{0,1\}//'; exit 0 ;;
    *)             die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

confirm() {
  [ "$ASSUME_YES" = "1" ] && return 0
  [ -t 0 ] || return 1
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy] ]]
}

brew_install() {
  local pkg="$1" why="$2"
  if ! command -v brew >/dev/null 2>&1; then
    die "$why is missing; install $pkg with your package manager"
  fi
  if confirm "$why is missing. Install it with 'brew install $pkg'?"; then
    brew install "$pkg"
  else
    die "$why is missing (brew install $pkg)"
  fi
}

echo "======================================"
echo "Local Whisper speech to text"
echo "======================================"
echo

# ------------------------------------------------------------ prerequisites --
command -v curl >/dev/null 2>&1 || die "curl is not installed"
PY=""
for p in /usr/bin/python3 python3; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then PY="$p"; break; fi
done
[ -n "$PY" ] || die "python3 3.9 or later is required (xcode-select --install provides one on macOS)"
ok "curl, python3 ($("$PY" -c 'import platform; print(platform.python_version())'))"

command -v whisper-cli >/dev/null 2>&1 || brew_install whisper-cpp "whisper.cpp (whisper-cli)"
ok "whisper.cpp: $(command -v whisper-cli)"
command -v whisper-server >/dev/null 2>&1 \
  && ok "whisper-server present (warm model for the server)" \
  || warn "whisper-server not found; the server will run whisper-cli per request (slower)"

if command -v ffmpeg >/dev/null 2>&1; then
  ok "ffmpeg: $(command -v ffmpeg)"
elif command -v rec >/dev/null 2>&1; then
  warn "ffmpeg not found; recording with sox, but only 16 kHz mono WAV files can be transcribed"
else
  brew_install ffmpeg "ffmpeg (microphone capture and audio conversion)"
  ok "ffmpeg: $(command -v ffmpeg)"
fi

# ------------------------------------------------------------------- config --
CONFIG="${LLSTT_CONFIG:-$HOME/.config/ll-stt/config.sh}"
if [ -f "$CONFIG" ]; then
  ok "config kept: $CONFIG"
else
  mkdir -p "$(dirname "$CONFIG")"
  cp "$SCRIPT_DIR/config.example.sh" "$CONFIG"
  ok "config written: $CONFIG"
fi

# -------------------------------------------------------------------- model --
CLI="$SCRIPT_DIR/bin/ll-stt"
chmod +x "$CLI"
if [ -n "$MODEL" ]; then
  "$CLI" models use "$MODEL" || die "could not install $MODEL"
else
  MODEL="$(LLSTT_CONFIG="$CONFIG" "$CLI" status --json | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["model"])')"
  "$CLI" models install "$MODEL" || die "could not install $MODEL"
fi
ok "model $MODEL verified"

# ------------------------------------------------------------------- helper --
if [ "$BUILD_HELPER" = "1" ] && [ "$(uname)" = "Darwin" ]; then
  if command -v swiftc >/dev/null 2>&1; then
    "$CLI" build-helper && ok "capture helper built (echo cancellation for hands-free)" \
      || warn "capture helper did not build; hands-free falls back to half duplex"
  else
    warn "swiftc not found (xcode-select --install); hands-free will run half duplex, without echo cancellation"
  fi
fi

# ------------------------------------------------------------------- server --
if [ "$START_SERVER" = "1" ]; then
  "$CLI" serve start || die "the server did not start (see /tmp/ll-stt.log)"
fi

# ------------------------------------------------------------------- plugin --
if [ "$WITH_PLUGIN" = "1" ]; then
  command -v claude >/dev/null 2>&1 || die "the claude CLI is not on PATH"
  claude plugin marketplace add "$SCRIPT_DIR" || warn "marketplace add failed (already added?)"
  claude plugin install whisper-voice-input@whisper-stt-plugins
  ok "plugin installed; set projectDir to $SCRIPT_DIR in /config (plugin whisper-voice-input)"
fi

echo
echo "Try it:"
echo "  $CLI mic-test        # check the microphone (macOS asks your terminal for access once)"
echo "  $CLI listen          # speak, pause, and the text is printed"
echo
if [ "$WITH_PLUGIN" = "0" ]; then
  echo "Claude Code voice input (/listen):"
  echo "  claude plugin marketplace add $SCRIPT_DIR"
  echo "  claude plugin install whisper-voice-input@whisper-stt-plugins"
  echo "  then set projectDir to $SCRIPT_DIR in /config (plugin whisper-voice-input)"
fi
