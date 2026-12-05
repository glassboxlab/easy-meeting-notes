#!/bin/zsh
# Builds MeetingTranscriber.app, installs it in ~/Applications and starts it at login.
# Signed with the local identity "MeetingTranscriber Local Signing" when the keychain has it,
# so permissions survive a rebuild. Without it macOS asks for them again after every build.
set -euo pipefail
here="${0:A:h}"
app="$HOME/Applications/MeetingTranscriber.app"
agent="$HOME/Library/LaunchAgents/local.meeting-transcriber.plist"
label="gui/$(id -u)/local.meeting-transcriber"

# Tell the app where this folder is, whatever it is called and wherever it was cloned.
python3 - "$here" <<'PY'
import json, sys
from pathlib import Path
path = Path.home() / "Library/Application Support/MeetingTranscriber/config.json"
path.parent.mkdir(parents=True, exist_ok=True)
config = json.loads(path.read_text()) if path.exists() else {}
config["repoDir"] = sys.argv[1]
config.setdefault("transcriptsDir", "~/Documents/MeetingTranscripts")
path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
PY

build="$(mktemp -d)"
swiftc -O -swift-version 5 -o "$build/MeetingTranscriber" "$here/app/main.swift"

launchctl bootout "$label" 2>/dev/null || true
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
cp "$build/MeetingTranscriber" "$app/Contents/MacOS/"
cp "$here/app/Info.plist" "$app/Contents/"
# A fixed local identity keeps the macOS permissions across rebuilds; ad hoc signing does not.
identity="MeetingTranscriber Local Signing"
security find-identity -p codesigning | grep -q "$identity" || identity="-"
codesign --force --sign "$identity" "$app"

cat > "$agent" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>local.meeting-transcriber</string>
    <key>ProgramArguments</key>
    <array><string>$app/Contents/MacOS/MeetingTranscriber</string></array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
    <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
PLIST
launchctl bootstrap "gui/$(id -u)" "$agent"
echo "installed and started: $app"
