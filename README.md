# Easy Meeting Notes

[中文说明](./README_CN.md)

[![checks](https://github.com/rzhao999/easy-meeting-notes/actions/workflows/ci.yml/badge.svg)](https://github.com/rzhao999/easy-meeting-notes/actions/workflows/ci.yml)

Meeting notes written on your Mac, with no bot in the call.

![A meeting being recorded, written up, and appearing in the dashboard with notes, a to-do list and search](docs/demo.gif)

*The dashboard, shown with made-up meetings: recording, writing up, the finished notes, the to-do list, search.*

A menu bar app for macOS that notices when a meeting starts, records it, transcribes it
on your Mac with [whisper.cpp](https://github.com/ggerganov/whisper.cpp), and saves a
Markdown file with a summary, decisions, action items and the full transcript. It works
with Zoom, Teams, Google Meet, FaceTime, Slack huddles, WeChat and anything else that
uses the microphone.

**Beta.** It is used daily by its author on one Mac. See [Limits](#limits) for what has
not been tried yet, and please open an issue when something breaks.

- **No bot joins the meeting.** It records your Mac's own audio: the system sound (the
  other participants) and your microphone (you).
- **Audio never leaves the Mac.** Transcription is local, and the audio is deleted as soon
  as the transcript is saved.
- **Plain Markdown files** in a folder you choose, with an optional git history and an
  optional push to a private repository of your own.
- **A local dashboard** with search, a to-do list across meetings, speaker renaming and
  playback from any line.
- **Speaker names** in Zoom, read from the meeting window, and meeting titles from your
  calendar.

## Before you record: consent and privacy

**Recording a conversation without the other participants' consent is illegal in many
places.** No bot joins and nothing in the meeting shows that you are recording, so the
others only know if you tell them. You are responsible for how you use this tool. This is
not legal advice; check the rules where you and the other participants are.

- **All-party consent.** Some places require *everyone* on the call to agree, for example
  California, Florida, Illinois, Maryland, Massachusetts, Montana, New Hampshire,
  Pennsylvania and Washington in the US. When people join from several places, follow the
  strictest rule that applies.
- **EU and UK.** A recording of people is personal data under the GDPR: you need a lawful
  reason, must tell people, and must handle the transcripts with care.
- **One-party consent.** Elsewhere (for example US federal law and most other US states) your
  own consent can be enough, but telling people is still the respectful thing to do.
- **Workplaces and schools** often have their own policies on recording, even where the
  law allows it.

How the app helps you get consent:

1. When a meeting starts, the panel asks you to **tell everyone and get their OK** before
   recording. It never records a detected meeting until you click **All agreed: record**.
   If you do nothing for 30 seconds, the card closes and that meeting is **not** recorded
   (unless you turn off `askBeforeRecording`).
2. **Copy notice** puts a short message on the clipboard to paste into the meeting chat
   (change it with `consentNotice`). Saying it out loud at the start also works, and is
   then part of the transcript.
3. If someone says no, click **Don't record**. Once recording, use **Pause** or **Stop** on
   the red bar at the top of the screen at any time.
4. Each transcript records how consent was given in its header (`consent: confirmed: you
   clicked All agreed`, `started by hand from the menu`, or a warning when it was not
   confirmed), so you can show later that you asked.
5. The panel is hidden from screen sharing, so it does not appear in a shared screen.

What leaves your Mac:

- **Audio: never.**
- **Transcript text, for the notes:** with `summarize` on (the default), the text of each
  transcript is sent to Anthropic through the `claude` command line tool. Set `summarize`
  to `false` to keep everything on the Mac; you still get the transcript.
- **Transcripts to GitHub:** only if you turn on `pushToGitHub` and give the transcripts
  folder a remote. Use a **private** repository.

## Requirements

- macOS 14.4 or later (Apple silicon recommended for transcription speed)
- Xcode Command Line Tools (`xcode-select --install`), for `swiftc` and `git`
- [Homebrew](https://brew.sh), for `whisper-cpp`
- Python 3 (standard library only)
- Optional: [Claude Code](https://claude.com/claude-code) signed in (`claude auth login`),
  for the notes above each transcript

## Install

```sh
git clone https://github.com/rzhao999/easy-meeting-notes.git && cd easy-meeting-notes && ./setup.sh
```

It installs from source: there is no app to download yet. `setup.sh` installs
`whisper-cpp` with Homebrew, downloads the two speech models (about 1.6 GB), builds the
menu bar app and starts the dashboard at <http://localhost:8377>. It can be run again at
any time and only does what is missing. To do the steps yourself, read the script; it is
short.

`install.sh` builds `MeetingTranscriber.app` into
`~/Applications` and starts it at login. On first launch macOS asks for Microphone,
System Audio Recording, Accessibility (to read speaker names from the meeting window)
and Calendar (to title meetings). Keep the cloned folder where it is: the app runs
`process_meeting.py` from it. If you move it, run `./install.sh` again.

**Keeping permissions across updates.** macOS forgets the permissions of an app whose
signature changes, which happens on every rebuild unless the app is signed with a fixed
identity. To avoid that, open Keychain Access, choose Keychain Access > Certificate
Assistant > Create a Certificate, name it exactly `MeetingTranscriber Local Signing`,
set Certificate Type to Code Signing, and create it. `install.sh` uses it when it is
there.

## How it works

1. The app watches for another app opening the microphone. Within about two seconds a
   small panel in the top right corner announces the meeting and asks you to get
   everyone's consent. "Copy notice" copies a message for the meeting chat, "All agreed:
   record" starts recording and "Don't record" leaves that meeting alone. With no answer
   for 30 seconds the panel closes and that meeting is not recorded.
2. Recording stops 45 seconds after the call's audio is gone. In Zoom, Teams, Webex and
   Tencent Meeting a call counts as running while the app plays audio, so muting
   yourself does not end the recording; while you are muted your microphone is not
   recorded.
3. `process_meeting.py` transcribes both tracks with `whisper-cli` (large-v3-turbo),
   merges them by time into `YYYY/YYYY-MM-DD_HHMM_title.md` in your transcripts folder,
   and asks `claude -p` for notes to put on top.

While recording, a red bar at the top of the screen shows the time recorded with **Pause**
and **Stop** (macOS is asked to keep it out of screen sharing). The **×** hides it for that
meeting; "Show the recording bar" in Settings turns it off for good, leaving only the menu bar
icon. Paused time is left out of the recording.
When the notes are written, the bar turns green with **Open notes**. The menu bar icon also
turns red (orange while paused). Its menu has a manual Start/Stop and Pause/Resume (for a
webinar or anything where your microphone stays closed), a switch for auto-detection,
and shortcuts to the dashboard, transcripts, settings and log.

## Where the notes go

`~/Documents/MeetingTranscripts` by default (`transcriptsDir`). The folder is separate
from this code on purpose, so that a fork of this repository never carries your meetings.

To keep a history, make the folder a git repository; every new meeting and every edit in
the dashboard is then committed:

```sh
cd ~/Documents/MeetingTranscripts && git init
```

To back it up and read it on your phone, add a **private** remote and set
`pushToGitHub` to `true` in the settings:

```sh
gh repo create my-meeting-notes --private --source . --push
```

## Dashboard

<http://localhost:8377>, on this Mac only.

- **Status card**: Ready, Recording (with a timer) or Writing up, with a Record/Stop
  button.
- **Meetings**: by month, with full-text search (`/` focuses search, arrow keys move
  through the list).
- **In a meeting**: rename it, rename a speaker on every line, copy the notes or the
  transcript, write notes for a meeting that has none, show the file in Finder, or
  delete it.
- **Play from here**: click a time in a transcript to hear 30 seconds from that point,
  while the audio is kept (only if `keepAudioDays` is above 0).
- **To do**: every open action item across meetings, with due dates first; ticking one
  edits the file. "Only mine" shows yours, then items with no owner.
- **Warnings**: when the Claude sign-in is about to end or has ended, when the last
  notes could not be written, or when changes are waiting to be pushed.
- **Settings**: everything in the table below that people usually change.

## Speaker names

**Zoom.** During a recording the app reads the meeting window twice a second through the
Accessibility API and logs each participant tile with its mute state and size. A line
from the other side is named when exactly one other participant is unmuted, or when one
unmuted participant's tile is clearly the largest (speaker view). Otherwise it stays
"Others". Gallery view with several people unmuted gives no clue, so use speaker view.

**Google Meet, Teams and others.** Turn on live captions; the recorder reads the speaker
names shown beside them. Only names on the calendar invitation are trusted, so the
meeting has to be on your calendar.

You can always rename a speaker afterwards in the dashboard.

## Calendar

With Calendar access, each recording is matched to the event happening at the time, from
any account in the macOS Calendar app. The event title becomes the meeting title and
file name, and the attendees' names are given to whisper and to the note writer so they
are spelled right. Without a matching event the summary writes a title.

## Settings

`~/Library/Application Support/MeetingTranscriber/config.json`, or the Settings page of
the dashboard.

| Key | Default | Meaning |
| --- | --- | --- |
| `autoDetect` | `true` | Notice when another app uses the microphone |
| `askBeforeRecording` | `true` | Show a prompt before recording a detected meeting |
| `showRecordingBar` | `true` | The bar at the top of the screen while recording and when notes are ready. `false` keeps only the menu bar icon (its menu has Pause and Open Latest Notes) |
| `promptCountdownSeconds` | `30` | How long the prompt waits for an answer. With no answer the meeting is not recorded (with `consentPrompt` off, it is recorded). `0` keeps the prompt up until you click |
| `consentPrompt` | `true` | The prompt asks you to get everyone's OK and offers Copy notice; `false` shows a plain Record now / Don't record prompt |
| `consentNotice` | a short message | The text "Copy notice" puts on the clipboard, to paste into the meeting chat |
| `startDelaySeconds` | `1` | Microphone must be busy this long before a meeting is noticed |
| `stopGraceSeconds` | `45` | Call audio must be gone this long before stopping |
| `minMeetingSeconds` | `60` | Shorter recordings are discarded (only when `askBeforeRecording` is `false`) |
| `ignoreBundleIDs` | `[]` | Apps that use the microphone but are not meetings, e.g. a dictation tool. The log shows the bundle id of whatever triggered a recording |
| `language` | `"auto"` | `"en"`, `"zh"`, ... to force a language |
| `initialPrompt` | `""` | Names and jargon to spell correctly |
| `myName`, `othersName` | `"Me"`, `"Others"` | Speaker labels |
| `myAliases` | `""` | Other names for you in action items, used by "Only mine" |
| `keepAudioDays` | `0` | Days the audio is kept locally; `0` deletes it as soon as the transcript is saved. Never uploaded |
| `transcriptsDir` | `~/Documents/MeetingTranscripts` | Where the Markdown files go |
| `pushToGitHub` | `false` | Push the transcripts folder's git repository to its remote after every meeting or edit |
| `summarize` | `true` | Put notes above the transcript, written by the `claude` CLI. This sends the transcript text to Anthropic |
| `summaryModel` | `"sonnet"` | Model passed to `claude --model` |
| `trustedOrigins` | `[]` | Other local pages that may read meetings and tick action items through the dashboard |

## Commands

```sh
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --start   # record now
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --stop
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --pause   # or --resume
python3 process_meeting.py --pending          # transcribe anything left over
python3 -m unittest discover -s tests         # tests; they use no audio, network or Claude
```

Recordings and `app.log` are in `~/Library/Application Support/MeetingTranscriber/`.

## Uninstall

```sh
./uninstall.sh
```

It removes the app, the dashboard service, settings, models and kept audio. Your notes
folder is not touched.

## Updating

```sh
cd easy-meeting-notes && git pull && ./install.sh
```

## When something fails

Each step is optional except the transcript itself:

- `whisper-cli` or the speech model is missing: the dashboard says so, the audio is kept,
  and it is transcribed once `./setup.sh` has been run.
- Speaker names unavailable: lines stay "Others".
- One audio track unreadable: the other is transcribed and the file says what is missing.
- Notes unavailable (no `claude`, or the sign-in expired): the transcript is saved
  without notes, and notes are added after a later meeting once it works.
- Git or the network fails: the file stays in the folder and goes out with the next one.
- The app crashes or the Mac loses power mid-meeting: audio is flushed to disk every few
  seconds, and the part before the interruption is transcribed at the next app start.

## Limits

- Speaker naming in Zoom has been checked on a one-person call and on synthetic data,
  not yet on a real meeting with several people. Naming from Meet and Teams captions has
  not been tried on a real call.
- Outside those cases, speakers are separated only into you and everyone else.
- With loudspeakers instead of headphones the microphone also hears the other side;
  those repeated lines are removed by text matching, which is not perfect.
- A meeting where your microphone is never opened is not detected; use Start Recording.
- Tested on one Mac (macOS 15, Apple silicon).

If it works for you, or does not, please
[open an issue](https://github.com/rzhao999/easy-meeting-notes/issues/new/choose); there
is a short form for each.

## Security

The dashboard listens on this Mac only and refuses requests from other websites. If you
find a way around that, or any other security problem, please report it privately through
[Security > Report a vulnerability](https://github.com/rzhao999/easy-meeting-notes/security/advisories/new)
and not in a public issue.

## Licence

MIT. See [LICENSE](LICENSE).
