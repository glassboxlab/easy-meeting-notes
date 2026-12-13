#!/bin/zsh
# Removes the app, the dashboard service, settings, models and kept audio.
# Your notes folder (~/Documents/MeetingTranscripts by default) is not touched.
#   ./uninstall.sh       asks first if recordings are still waiting to be transcribed
#   ./uninstall.sh -y    no questions
set -u
uid="$(id -u)"
support="$HOME/Library/Application Support/MeetingTranscriber"

# Audio that has no transcript yet would be lost for good: say so before deleting it.
waiting=0
if [[ -d "$support/recordings" ]]; then
    for folder in "$support/recordings"/*(N/); do
        [[ -e "$folder/done" ]] || waiting=$((waiting + 1))
    done
fi
if (( waiting > 0 )) && [[ "${1:-}" != "-y" ]]; then
    print -r -- "$waiting recording(s) in $support/recordings have no transcript yet."
    print -r -- "Uninstalling deletes their audio. Run 'python3 process_meeting.py --pending' first to keep them."
    read -r "answer?Delete them and uninstall? [y/N] "
    [[ $answer == [yY]* ]] || { print -r -- "Nothing was removed."; exit 1; }
fi

launchctl bootout "gui/$uid/local.meeting-transcriber" 2>/dev/null
launchctl bootout "gui/$uid/local.meeting-transcriber.dashboard" 2>/dev/null
rm -f "$HOME/Library/LaunchAgents/local.meeting-transcriber.plist" \
      "$HOME/Library/LaunchAgents/local.meeting-transcriber.dashboard.plist"
rm -rf "$HOME/Applications/MeetingTranscriber.app" "$support"
print -r -- "Removed. Your notes are still in your transcripts folder."
print -r -- "whisper-cpp was left installed; remove it with: brew uninstall whisper-cpp"
