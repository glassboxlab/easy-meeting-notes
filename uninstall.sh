#!/bin/zsh
# Removes the app, the dashboard service, settings, models and kept audio.
# Your notes folder (~/Documents/MeetingTranscripts by default) is not touched.
set -u
uid="$(id -u)"
launchctl bootout "gui/$uid/local.meeting-transcriber" 2>/dev/null
launchctl bootout "gui/$uid/local.meeting-transcriber.dashboard" 2>/dev/null
rm -f "$HOME/Library/LaunchAgents/local.meeting-transcriber.plist" \
      "$HOME/Library/LaunchAgents/local.meeting-transcriber.dashboard.plist"
rm -rf "$HOME/Applications/MeetingTranscriber.app" "$HOME/Library/Application Support/MeetingTranscriber"
echo "Removed. Your notes are still in your transcripts folder."
echo "whisper-cpp was left installed; remove it with: brew uninstall whisper-cpp"
