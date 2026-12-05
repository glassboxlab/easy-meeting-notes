#!/bin/zsh
# One command for a new Mac: installs whisper.cpp, downloads the speech models (about
# 1.6 GB, skipped when already there), builds the menu bar app and starts the dashboard.
# Safe to run again; it only does what is missing.
set -euo pipefail
here="${0:A:h}"
models="$HOME/Library/Application Support/MeetingTranscriber/models"

if [[ "$(uname)" != "Darwin" ]]; then echo "This runs on macOS only." >&2; exit 1; fi
if [[ "$(sw_vers -productVersion | cut -d. -f1)" -lt 14 ]]; then echo "macOS 14.4 or later is needed." >&2; exit 1; fi
command -v swiftc >/dev/null || { echo "Install the Xcode Command Line Tools first: xcode-select --install" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 not found. Run: xcode-select --install" >&2; exit 1; }

if ! command -v whisper-cli >/dev/null; then
    command -v brew >/dev/null || { echo "Install Homebrew first (https://brew.sh), then run this again." >&2; exit 1; }
    echo "Installing whisper.cpp with Homebrew..."
    brew install whisper-cpp
fi

mkdir -p "$models"
fetch() {  # name, address
    [[ -s "$models/$1" ]] && return 0
    echo "Downloading $1..."
    curl -L --fail --progress-bar -o "$models/$1.part" "$2"
    mv "$models/$1.part" "$models/$1"
}
fetch ggml-silero-v5.1.2.bin https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin
fetch ggml-large-v3-turbo.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin

"$here/install.sh"
"$here/install_dashboard.sh"

cat <<'DONE'

Done. Look for the waveform icon in the menu bar.
- macOS will ask for Microphone, System Audio Recording, Accessibility and Calendar access.
- Dashboard: http://localhost:8377
- Notes go to ~/Documents/MeetingTranscripts
- For a summary above each transcript, install Claude Code and run: claude auth login
- Tell the people you meet that you are recording.
DONE
