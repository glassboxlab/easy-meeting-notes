#!/bin/zsh
# Builds MeetingTranscriber.app, installs it in ~/Applications and starts it at login.
# ./setup.sh runs this; run it alone to rebuild only the app.
# Signed with the local identity "MeetingTranscriber Local Signing" when the keychain has it,
# so permissions survive a rebuild. Without it macOS asks for them again after every build.
# With DRY_RUN=1 it builds into a temporary folder and only says what it would install.
set -euo pipefail
here="${0:A:h}"
app="$HOME/Applications/MeetingTranscriber.app"
agent="$HOME/Library/LaunchAgents/local.meeting-transcriber.plist"
label="gui/$(id -u)/local.meeting-transcriber"
support="$HOME/Library/Application Support/MeetingTranscriber"
fail() { print -r -- "error: $*" >&2; exit 1; }

xcode-select -p >/dev/null 2>&1 && xcrun --find swiftc >/dev/null 2>&1 \
    || fail "swiftc not found. Install the Xcode Command Line Tools: xcode-select --install"
[[ -f "$here/app/main.swift" && -f "$here/process_meeting.py" ]] \
    || fail "app/main.swift is missing; run this from the easy-meeting-notes folder"
if [[ -f "$support/config.json" ]] \
        && ! python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "$support/config.json" 2>/dev/null; then
    fail "$support/config.json is not valid JSON. Fix it, or delete it to start from the defaults."
fi
command -v whisper-cli >/dev/null || [[ -x /opt/homebrew/bin/whisper-cli || -x /usr/local/bin/whisper-cli ]] \
    || print -r -- "note: whisper-cli not found; transcription needs it. Run ./setup.sh"
for model in ggml-large-v3-turbo.bin ggml-silero-v5.1.2.bin; do
    [[ -e "$support/models/$model" ]] || print -r -- "note: $model is not downloaded yet; run ./setup.sh"
done

build="$(mktemp -d)"
trap 'rm -rf "$build"' EXIT
print -r -- "  compiling app/main.swift..."
swiftc -O -swift-version 5 -o "$build/MeetingTranscriber" "$here/app/main.swift" \
    || fail "the build failed (see above). Updating the Command Line Tools may help: softwareupdate --list"

if [[ -n ${DRY_RUN:-} ]]; then
    print -r -- "  the app builds; would install it as $app"
    print -r -- "  would set repoDir to $here in $support/config.json"
    print -r -- "  would write $agent and start it with launchctl"
    exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$support/models"   # absent on a new account
# Tell the app where this folder is, whatever it is called and wherever it was cloned.
python3 - "$here" "$support/config.json" <<'PY'
import json, os, sys, tempfile
from pathlib import Path
path = Path(sys.argv[2])
config = json.loads(path.read_text()) if path.exists() else {}
config["repoDir"] = sys.argv[1]
config.setdefault("transcriptsDir", "~/Documents/MeetingTranscripts")
handle, temporary = tempfile.mkstemp(dir=path.parent)
with os.fdopen(handle, "w") as out:
    out.write(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
os.replace(temporary, path)
PY

launchctl bootout "$label" 2>/dev/null || true
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
cp "$build/MeetingTranscriber" "$app/Contents/MacOS/"
cp "$here/app/Info.plist" "$app/Contents/"
# A fixed local identity keeps the macOS permissions across rebuilds; ad hoc signing does not.
identity="MeetingTranscriber Local Signing"
security find-identity -p codesigning 2>/dev/null | grep -q "$identity" || identity="-"
codesign --force --sign "$identity" "$app" || fail "codesign failed for $app"
if [[ $identity == "-" ]]; then
    print -r -- "  note: signed ad hoc, so macOS asks for the permissions again after each rebuild (see the README)"
fi

# plistlib escapes the paths, so a folder name with & or < in it cannot break the file.
python3 - "$agent" "$app/Contents/MacOS/MeetingTranscriber" <<'PY'
import plistlib, sys
with open(sys.argv[1], "wb") as out:
    plistlib.dump({
        "Label": "local.meeting-transcriber",
        "ProgramArguments": [sys.argv[2]],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
    }, out)
PY
launchctl bootstrap "gui/$(id -u)" "$agent" \
    || fail "launchctl could not start the app. Try: launchctl bootout $label, then run this again"
print -r -- "  installed and started: $app"
