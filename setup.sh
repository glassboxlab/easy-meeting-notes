#!/bin/zsh
# Sets up Easy Meeting Notes on this Mac, or updates it after a `git pull`:
# installs whisper.cpp with Homebrew, downloads the two speech models (about 1.6 GB,
# checked against their SHA-256), builds and starts the menu bar app (install.sh) and
# starts the dashboard (install_dashboard.sh). Safe to run again: it only downloads what
# is missing, and it rebuilds and restarts the app and the dashboard.
#
#   ./setup.sh             set up, or update
#   ./setup.sh --check     report what is installed and what is missing; change nothing
#   ./setup.sh --dry-run   show every change it would make; change nothing
set -euo pipefail
here="${0:A:h}"
support="$HOME/Library/Application Support/MeetingTranscriber"
models="$support/models"
port=8377

mode="${1:-}"
case "$mode" in
    ""|--check|--dry-run) ;;
    -h|--help) sed -n '2,10p' "$0" | cut -c3-; exit 0 ;;
    *) print -r -- "unknown option: $mode (see ./setup.sh --help)" >&2; exit 2 ;;
esac
[[ $mode == --dry-run ]] && export DRY_RUN=1

# name, address, SHA-256, size in bytes
model_list=(
    ggml-silero-v5.1.2.bin
    https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin
    29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf
    885098
    ggml-large-v3-turbo.bin
    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
    1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69
    1624555275
)

problems=0
ok()   { print -r -- "  ok       $*"; }
miss() { print -r -- "  missing  $1"; print -r -- "           fix: $2"; problems=$((problems + 1)); }
fail() { print -r -- "" >&2; print -r -- "error: $*" >&2; exit 1; }
step() { print -r -- ""; print -r -- "$*"; }
run()  { if [[ -n ${DRY_RUN:-} ]]; then print -r -- "  would run: $*"; else "$@"; fi; }
size_of() { stat -f %z "$1" 2>/dev/null || echo 0; }

find_whisper() {
    command -v whisper-cli 2>/dev/null && return 0
    local place
    for place in /opt/homebrew/bin/whisper-cli /usr/local/bin/whisper-cli; do
        [[ -x $place ]] && { print -r -- "$place"; return 0; }
    done
    return 1
}

# --- What is needed to build and run (the same checks in every mode) --------------------

step "Checking this Mac"
[[ "$(uname)" == Darwin ]] || fail "Easy Meeting Notes runs on macOS only."
version="$(sw_vers -productVersion)"
parts=(${(s:.:)version})
new_enough() { (( parts[1] > 14 || (parts[1] == 14 && ${parts[2]:-0} >= 4) )); }
if new_enough; then
    ok "macOS $version"
else
    miss "macOS 14.4 or later (this Mac has $version): system audio capture needs it" \
        "update macOS in System Settings > General > Software Update"
fi
if [[ "$(uname -m)" == arm64 ]]; then
    ok "Apple silicon"
else
    print -r -- "  note     Intel Mac: it works, but transcription is several times slower than on Apple silicon"
fi

# /usr/bin/swiftc and /usr/bin/python3 exist even without the Command Line Tools (they
# only offer to install them), so ask xcode-select instead.
have_tools() { xcode-select -p >/dev/null 2>&1 && xcrun --find swiftc >/dev/null 2>&1; }
have_python() { python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; }
if have_tools; then
    ok "Xcode Command Line Tools ($(xcode-select -p))"
else
    miss "Xcode Command Line Tools (for swiftc, git and python3)" "xcode-select --install, then run this again"
fi
if have_tools && have_python; then
    ok "python3 $(python3 -c 'import platform; print(platform.python_version())')"
else
    miss "python3 3.9 or later" "xcode-select --install"
fi
if whisper="$(find_whisper)"; then
    ok "whisper-cli ($whisper)"
elif command -v brew >/dev/null; then
    miss "whisper-cli (whisper.cpp)" "brew install whisper-cpp   (./setup.sh does this)"
else
    miss "Homebrew, to install whisper.cpp" "install it from https://brew.sh, then run this again"
fi
need_bytes=0
for name url sha bytes in $model_list; do
    have="$(size_of "$models/$name")"
    if [[ $have == "$bytes" ]]; then
        ok "model $name"
    else
        [[ $have == 0 ]] && why="not downloaded" || why="incomplete: $have of $bytes bytes"
        miss "model $name ($why)" "./setup.sh downloads it"
        need_bytes=$(( need_bytes + bytes - $(size_of "$models/$name.part") ))
    fi
done
free_kb="$(df -k "$HOME" | awk 'NR == 2 { print $4 }')"
if (( need_bytes > 0 && free_kb * 1024 < need_bytes + 500000000 )); then
    miss "disk space: the models need $(( need_bytes / 1000000 )) MB, $(( free_kb / 1000 )) MB is free" "free some space"
fi

if [[ $mode == --check ]]; then
    if [[ -d "$HOME/Applications/MeetingTranscriber.app" ]]; then
        ok "menu bar app installed"
    else
        miss "the menu bar app" "./setup.sh"
    fi
    if curl -s -o /dev/null --max-time 2 "http://localhost:$port/api/status"; then
        ok "dashboard answering at http://localhost:$port"
    else
        miss "the dashboard at http://localhost:$port" "./setup.sh, or read $support/dashboard.log"
    fi
    if command -v claude >/dev/null || [[ -x "$HOME/.local/bin/claude" ]]; then
        ok "Claude CLI, for notes above each transcript (sign in with: claude auth login)"
    else
        print -r -- "  optional Claude CLI not found: transcripts are saved without notes (https://claude.com/claude-code)"
    fi
    if have_python; then
        step "What the transcriber sees"
        python3 "$here/process_meeting.py" --check || true
    fi
    print -r -- ""
    if (( problems == 0 )); then print -r -- "Everything is in place."; exit 0; fi
    print -r -- "$problems thing(s) to fix; see above."
    exit 1
fi

# --- Install ------------------------------------------------------------------------------

# Only these stop the install; everything else is what this script fixes.
new_enough || fail "macOS 14.4 or later is needed (this Mac has $version)."
have_tools || fail "Install the Xcode Command Line Tools first: xcode-select --install (then run ./setup.sh again)"
have_python || fail "python3 3.9 or later is needed: xcode-select --install"

if ! find_whisper >/dev/null; then
    command -v brew >/dev/null || fail "Install Homebrew first (https://brew.sh), then run ./setup.sh again."
    step "Installing whisper.cpp with Homebrew"
    run brew install whisper-cpp
fi

(( need_bytes == 0 || free_kb * 1024 >= need_bytes + 500000000 )) \
    || fail "Not enough disk space for the speech models: $(( need_bytes / 1000000 )) MB needed, $(( free_kb / 1000 )) MB free."
run mkdir -p "$models"
for name url sha bytes in $model_list; do
    target="$models/$name"
    [[ "$(size_of "$target")" == "$bytes" ]] && continue
    (( bytes >= 1000000 )) && amount="$(( bytes / 1000000 )) MB" || amount="$(( bytes / 1000 )) kB"
    step "Downloading $name ($amount)"
    if [[ -n ${DRY_RUN:-} ]]; then
        print -r -- "  would download $url"
        print -r -- "  to $target, after checking its SHA-256"
        continue
    fi
    [[ -e $target ]] && mv -f "$target" "$target.part"   # an incomplete earlier copy: resume it
    if [[ "$(size_of "$target.part")" != "$bytes" ]]; then
        # -C - resumes an interrupted download; --retry rides out a dropped connection.
        curl -L --fail --retry 5 --retry-delay 3 --connect-timeout 20 --progress-bar -C - \
            -o "$target.part" "$url" \
            || fail "The download of $name stopped (see above). Run ./setup.sh again to resume it."
    fi
    print -r -- "  checking the SHA-256..."
    got="$(shasum -a 256 "$target.part" | cut -d' ' -f1)"
    if [[ $got != "$sha" ]]; then
        rm -f "$target.part"
        fail "$name does not match its SHA-256 (got $got). The file was removed; run ./setup.sh again."
    fi
    mv "$target.part" "$target"
done

step "Building and starting the menu bar app"
"$here/install.sh"
step "Starting the dashboard"
"$here/install_dashboard.sh"

if [[ -n ${DRY_RUN:-} ]]; then
    print -r -- ""
    print -r -- "Dry run: nothing was changed."
    exit 0
fi
for _ in {1..20}; do
    curl -s -o /dev/null --max-time 1 "http://localhost:$port/api/status" && break
    sleep 0.5
done
curl -s -o /dev/null --max-time 2 "http://localhost:$port/api/status" \
    || fail "The dashboard did not start. Its log: $support/dashboard.log"

cat <<DONE

Done. Look for the waveform icon in the menu bar.
- macOS asks for Microphone, System Audio Recording, Accessibility and Calendar access.
- Dashboard: http://localhost:$port
- Notes go to ~/Documents/MeetingTranscripts (transcriptsDir in the settings).
- For notes above each transcript, install Claude Code and run: claude auth login
- Check everything at any time with: ./setup.sh --check
- Tell the people you meet that you are recording.
DONE
