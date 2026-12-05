#!/bin/zsh
# Runs the dashboard (http://localhost:8377) in the background and at every login.
# Separate from install.sh so that the recorder app is not rebuilt.
set -euo pipefail
here="${0:A:h}"
agent="$HOME/Library/LaunchAgents/local.meeting-transcriber.dashboard.plist"
label="gui/$(id -u)/local.meeting-transcriber.dashboard"
python="$(command -v python3)"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Application Support/MeetingTranscriber"   # absent on a new account

cat > "$agent" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>local.meeting-transcriber.dashboard</string>
    <key>ProgramArguments</key>
    <array><string>$python</string><string>$here/dashboard.py</string></array>
    <key>EnvironmentVariables</key>
    <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>StandardErrorPath</key><string>$HOME/Library/Application Support/MeetingTranscriber/dashboard.log</string>
</dict>
</plist>
PLIST
launchctl bootout "$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$agent"
echo "dashboard running at http://localhost:8377"
