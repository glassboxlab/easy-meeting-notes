#!/bin/zsh
# Runs the dashboard (http://localhost:8377) in the background and at every login.
# ./setup.sh runs this; it is separate from install.sh so that the app is not rebuilt.
# With DRY_RUN=1 it only says what it would do.
set -euo pipefail
here="${0:A:h}"
agent="$HOME/Library/LaunchAgents/local.meeting-transcriber.dashboard.plist"
label="gui/$(id -u)/local.meeting-transcriber.dashboard"
support="$HOME/Library/Application Support/MeetingTranscriber"
fail() { print -r -- "error: $*" >&2; exit 1; }

# The interpreter itself, not a shim (pyenv, asdf) that a login item may not be able to run.
python="$(python3 -c 'import sys; print(sys.executable)' 2>/dev/null)" \
    || fail "python3 not found. Install the Xcode Command Line Tools: xcode-select --install"
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
    || fail "python3 3.9 or later is needed ($python is older)"
"$python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import dashboard' "$here" \
    || fail "dashboard.py does not load with $python (see above)"

if [[ -n ${DRY_RUN:-} ]]; then
    print -r -- "  would write $agent to run: $python $here/dashboard.py"
    print -r -- "  would start it with launchctl (log: $support/dashboard.log)"
    exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$support"   # absent on a new account
"$python" - "$agent" "$python" "$here/dashboard.py" "$support/dashboard.log" <<'PY'
import plistlib, sys
agent, python, script, log = sys.argv[1:]
with open(agent, "wb") as out:
    plistlib.dump({
        "Label": "local.meeting-transcriber.dashboard",
        "ProgramArguments": [python, script],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardErrorPath": log,
    }, out)
PY
launchctl bootout "$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$agent" \
    || fail "launchctl could not start the dashboard. Try: launchctl bootout $label, then run this again"
print -r -- "  dashboard running at http://localhost:8377"
