#!/usr/bin/env python3
"""Local dashboard for the meeting transcripts: http://localhost:8377

Lists every meeting in the transcripts folder with search, notes, transcript and action
items, and lets you rename meetings and speakers, tick action items, add missing notes,
export a meeting or the to-do list, delete a meeting, control the recorder and change its
settings. Every edit changes the Markdown file and is committed (and pushed, if set up).
Listens on this Mac only.

    python3 dashboard.py                 the real dashboard (install_dashboard.sh runs this)
    python3 dashboard.py --demo          made-up meetings in a throwaway folder; nothing is recorded
    python3 dashboard.py --port 8400     another port
"""

import argparse
import array
import atexit
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import process_meeting as pm

CODE = Path(__file__).resolve().parent
PAGE = CODE / "dashboard.html"
DEMO = CODE / "demo"
DEFAULT_PORT = 8377
# Set by configure(); the values here are only what an import (by the tests) sees.
PORT = int(os.environ.get("MT_PORT", DEFAULT_PORT))
TRANSCRIPTS = Path(os.environ.get("MT_TRANSCRIPTS") or pm.DEFAULTS["transcriptsDir"]).expanduser()
RECORDER = Path.home() / "Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber"
CONFIG_FILE = pm.SUPPORT / "config.json"
# Other local pages allowed to read meetings and tick action items: "trustedOrigins" in
# config.json, for example ["http://localhost:7777"]. Nobody by default.
TRUSTED_ORIGINS = set()
DEMO_MODE = False
CHECKBOX = re.compile(r"^(\s*- \[)([ xX])(\]\s+)(.*)$")
TURN = re.compile(r"^\*\*(\[[\d:]+\] )?([^*]+):\*\* ")
DUE = re.compile(r"\s*\(due (\d{4}-\d{2}-\d{2})\)")
# Settings the page may change: key -> (type, check).
SETTINGS = {
    "askBeforeRecording": (bool, None),
    "showRecordingBar": (bool, None),
    "promptCountdownSeconds": (int, lambda v: 0 <= v <= 600),
    "autoDetect": (bool, None),
    "summarize": (bool, None),
    "pushToGitHub": (bool, None),
    "language": (str, lambda v: re.fullmatch(r"auto|[a-z]{2,3}", v)),
    "initialPrompt": (str, lambda v: len(v) <= 800),
    "myName": (str, lambda v: 0 < len(v) <= 40 and not re.search(r"[*:\n]", v)),
    "myAliases": (str, lambda v: len(v) <= 200),
    "keepAudioDays": (int, lambda v: 0 <= v <= 365),
}
git_lock = threading.Lock()


def load_config():
    """The settings, or the defaults while config.json is broken (health() says why)."""
    try:
        return pm.load_config()
    except pm.ConfigError:
        return {**pm.DEFAULTS, "transcriptsDir": str(Path(pm.DEFAULTS["transcriptsDir"]).expanduser())}


def front_matter(lines):
    meta = {}
    if lines and lines[0] == "---":
        for line in lines[1:]:
            if line == "---":
                break
            key, _, value = line.partition(":")
            value = value.strip()
            try:
                meta[key.strip()] = json.loads(value) if value.startswith('"') else value
            except ValueError:
                meta[key.strip()] = value.strip('"')
    return meta


def set_meta(text, key, value):
    """Set one front matter line, adding it when missing."""
    lines = text.split("\n")
    entry = f"{key}: {json.dumps(value, ensure_ascii=False)}"
    end = lines.index("---", 1)
    for index in range(1, end):
        if lines[index].startswith(f"{key}:"):
            lines[index] = entry
            break
    else:
        lines.insert(1, entry)
    return "\n".join(lines)


def read_meeting(path):
    """Parse one transcript file into what the page shows."""
    text = path.read_text(errors="replace")
    lines = text.split("\n")
    meta = front_matter(lines)
    summary, bullets, actions, speakers, section, transcript, words = [], [], [], [], "", False, 0
    for number, line in enumerate(lines):
        if line.startswith("#"):
            section = line.lstrip("# ").lower()
            transcript = transcript or section == "transcript"
        box = CHECKBOX.match(line)
        turn = TURN.match(line)
        if box:
            actions.append({"line": number, "text": box.group(4), "done": box.group(2) != " "})
        elif turn and (turn.group(1) or transcript):
            words += len(line[turn.end():].split())
            if turn.group(2) not in speakers:
                speakers.append(turn.group(2))
        elif section == "summary" and line.startswith("- "):
            summary.append(line[2:])
        elif line.startswith("- ") and not transcript:
            bullets.append(line[2:])
    return {
        "id": path.resolve().relative_to(TRANSCRIPTS.resolve()).as_posix(),  # the folder may be reached through a link
        "name": str(meta.get("title") or meta.get("app") or path.stem),
        "source": meta.get("source", "recorder"),
        "date": str(meta.get("date", path.stem[:10])),
        "start": str(meta.get("start", "")),
        "end": str(meta.get("end", "")),
        "minutes": int(meta.get("duration_minutes", 0) or 0),
        "app": str(meta.get("app", "")),
        "summary": (summary or bullets)[:3],
        "actions": actions,
        "speakers": speakers,
        "words": words,
        "has_notes": "\n## Notes\n" in text,
        "audio": bool(meta.get("recording") or meta.get("app")) and recording_for(path, meta) is not None,
        "text": text,
    }


def search_terms(query):
    """Lower-case terms of a search: "quoted phrases" stay whole, other words are separate."""
    return [phrase or word for phrase, word in re.findall(r'"([^"]+)"|(\S+)', query.lower())]


def snippet(text, position, before=60, after=120):
    """About a line of `text` around `position`, cut at word boundaries, without Markdown marks."""
    start, end = max(0, position - before), min(len(text), position + after)
    if start > 0:
        space = text.find(" ", start, position)
        start = space + 1 if space >= 0 else start
    if end < len(text):
        space = text.rfind(" ", position, end)
        end = space if space > position else end
    part = re.sub(r"\*\*\[[\d:]+\] ", "", text[start:end])
    part = re.sub(r"(^|\n)\s*(- \[[ xX]\]|-|#+|>)\s+", " ", part)
    return re.sub(r"\s+", " ", re.sub(r"[*#>]+", " ", part)).strip()


def all_meetings(query=""):
    """Every meeting, newest first. With a query, only meetings that contain every term
    (in the title or the text), each with a snippet around the first match."""
    terms = search_terms(query)
    meetings = []
    for path in sorted(TRANSCRIPTS.rglob("*.md"), reverse=True):
        if any(part.startswith(".") for part in path.relative_to(TRANSCRIPTS).parts):
            continue   # .git, editor and temporary files
        try:
            meeting = read_meeting(path)
        except (OSError, ValueError):
            continue   # unreadable, or a link that leads out of the folder
        text = meeting.pop("text")
        if terms:
            haystack = (meeting["name"] + "\n" + text).lower()
            if not all(term in haystack for term in terms):
                continue
            lower = text.lower()
            position = min((lower.find(t) for t in terms if t in lower), default=-1)
            if position >= 0:
                meeting["snippet"] = snippet(text, position)
        meetings.append(meeting)
    return meetings


def resolve(meeting_id):
    """Map an id from the browser to a file inside transcripts/, or None."""
    path = (TRANSCRIPTS / str(meeting_id)).resolve()
    inside = TRANSCRIPTS.resolve() in path.parents
    return path if inside and path.suffix == ".md" and path.is_file() else None


def github_url():
    """Address of the transcripts folder on GitHub, or "" when it is not kept there."""
    if not pm.transcripts_repo(TRANSCRIPTS):
        return ""
    repo = str(TRANSCRIPTS)
    remote = pm.git(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    match = re.search(r"github\.com[:/](.+?)(?:\.git)?$", remote)
    if not match:
        return ""
    branch = pm.git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip() or "main"
    prefix = pm.git(repo, "rev-parse", "--show-prefix", check=False).stdout.strip().strip("/")
    return f"https://github.com/{match.group(1)}/blob/{branch}" + (f"/{prefix}" if prefix else "")


def recorder_status():
    status = {"recording": False, "transcribing": False, "app": "", "seconds": 0}
    if pm.RECORDINGS.exists():
        for directory in pm.RECORDINGS.iterdir():
            if not directory.is_dir() or (directory / "done").exists() or (directory / "failed").exists():
                continue
            if (directory / "meta.json").exists():
                status["transcribing"] = True
                continue
            wavs = list(directory.glob("*.wav"))
            if wavs and time.time() - max(w.stat().st_mtime for w in wavs) < 20:
                status["recording"] = True
                try:
                    begun = json.loads((directory / "start.json").read_text())
                    started = dt.datetime.fromisoformat(begun["start"])
                    status["app"] = begun.get("app", "")
                    status["seconds"] = int((dt.datetime.now(started.tzinfo) - started).total_seconds())
                except (OSError, ValueError, KeyError):
                    pass
    # The app's own account of the moment, which also knows about a pause.
    try:
        live = json.loads((pm.SUPPORT / "live.json").read_text())
        if live.get("recording") and time.time() - live.get("at", 0) < 10:
            status.update(recording=True, paused=bool(live.get("paused")), app=live.get("app", ""),
                          seconds=int(live.get("seconds", 0)))
    except (OSError, ValueError, TypeError):
        pass
    running = subprocess.run(["pgrep", "-f", str(RECORDER)], capture_output=True)
    status["app_running"] = running.returncode == 0
    return status


_auth = {"at": 0.0, "value": None}


def claude_sign_in():
    """The Claude CLI's sign-in state, checked at most every ten minutes."""
    if time.time() - _auth["at"] > 600:
        _auth["at"] = time.time()
        claude = pm.find_claude()
        if not claude:
            _auth["value"] = None
            return None
        try:
            result = subprocess.run(
                [claude, "auth", "status"], capture_output=True, text=True, timeout=20,
                env={**os.environ, "HOME": str(Path.home())},
            )
            _auth["value"] = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            _auth["value"] = None
    return _auth["value"]


def health():
    """Problems worth showing at the top of the dashboard, most serious first."""
    warnings = []
    try:
        config = pm.load_config()
    except pm.ConfigError as error:
        config = load_config()
        warnings.append({"level": "error", "title": "The settings file cannot be read", "detail": str(error)})
    if DEMO_MODE:
        return warnings
    # Before any meeting fails: say what transcription is missing.
    missing = [] if pm.find_whisper() else ["whisper-cli is not installed (brew install whisper-cpp)"]
    missing += list(filter(None, [pm.model_problem(config, "whisperModel")]))
    if missing:
        detail = "; ".join(missing)
        warnings.append({"level": "error", "title": "Meetings cannot be transcribed yet",
                         "detail": detail[:1].upper() + detail[1:] + ". Recordings are kept until this is fixed."})
    login = "Open Terminal and run: claude auth login"
    if config.get("summarize"):
        auth = claude_sign_in()
        if auth is not None and not auth.get("loggedIn"):
            warnings.append({"level": "error", "title": "Notes are paused: Claude is signed out", "detail": login})
        elif auth and isinstance(auth.get("loginExpiresAt"), str):
            expires = dt.datetime.fromisoformat(auth["loginExpiresAt"].replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=dt.timezone.utc)
            left = expires - dt.datetime.now(dt.timezone.utc)
            if left.total_seconds() < 0:
                warnings.append({"level": "error", "title": "Notes are paused: the Claude sign-in expired", "detail": login})
            elif left.days < 4:
                local = expires.astimezone().strftime("%a %b %-d, %-I:%M %p")
                warnings.append({"level": "warn", "title": f"Claude sign-in ends {local}",
                                 "detail": "Sign in again before then so meetings keep getting notes. " + login})
    try:
        state = json.loads(pm.HEALTH.read_text()) if pm.HEALTH.exists() else {}
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}
    failed = state.get("transcribe", {})
    if failed and not failed.get("ok"):
        warnings.insert(0, {"level": "error", "title": "A meeting could not be transcribed",
                            "detail": f"{failed.get('detail', '')[:200]} The audio is kept and tried again "
                                      "when the recorder starts or after the next meeting."})
    summary = state.get("summary", {})
    if config.get("summarize") and summary and not summary.get("ok") and "not installed" in summary.get("detail", ""):
        warnings.append({"level": "warn", "title": "Notes are off: the Claude CLI is not installed",
                         "detail": "Transcripts are saved either way. For a summary and action items, install "
                                   "Claude Code and run: claude auth login. Or turn Notes off in Settings."})
    elif config.get("summarize") and summary and not summary.get("ok"):
        warnings.append({"level": "error", "title": "The last meeting notes could not be written",
                         "detail": f"{summary.get('detail', '')[:160]} The transcript is saved; notes are "
                                   "added after the next meeting once this works, or use Write notes with Claude."})
    if config.get("pushToGitHub") and pm.transcripts_repo(TRANSCRIPTS):
        ahead = pm.git(str(TRANSCRIPTS), "rev-list", "--count", "@{u}..HEAD", check=False).stdout.strip()
        if ahead.isdigit() and int(ahead):
            push = state.get("push", {})
            warnings.append({"level": "warn", "title": f"{ahead} change{'s' if int(ahead) > 1 else ''} not on GitHub yet",
                             "detail": ((push.get("detail", "")[:160] + " ") if not push.get("ok", True) else "")
                             + "They go up with the next meeting or edit. Saved on this Mac."})
    return warnings


def commit(message):
    """Commit every change in the transcripts folder and push; a failed push goes out next time."""
    with git_lock:
        pm.publish(TRANSCRIPTS, message, load_config()["pushToGitHub"])


def save(path, text, message):
    pm.write_atomic(path, text)
    threading.Thread(target=commit, args=(message,), daemon=True).start()
    return {"ok": True}


def toggle(body):
    """Tick or untick an action item. "done" sets the state instead of flipping it, and
    "text" makes sure the line still holds that item (another page may hold an old copy);
    if it moved, it is found by its text."""
    path, number = resolve(body.get("id")), int(body.get("line", -1))
    lines = path.read_text().split("\n") if path else []
    box = CHECKBOX.match(lines[number]) if 0 <= number < len(lines) else None
    text = body.get("text")
    if text is not None and (not box or box.group(4) != text):
        number = next((i for i, line in enumerate(lines) if (m := CHECKBOX.match(line)) and m.group(4) == text), -1)
        box = CHECKBOX.match(lines[number]) if number >= 0 else None
    if not box:
        return None
    done = box.group(2) == " " if body.get("done") is None else bool(body.get("done"))
    if done == (box.group(2) != " "):
        return {"done": done, "line": number}
    lines[number] = f"{box.group(1)}{'x' if done else ' '}{box.group(3)}{box.group(4)}"
    save(path, "\n".join(lines), f"{'Done' if done else 'Reopen'}: {box.group(4)[:60]}")
    return {"done": done, "line": number}


def rename(body):
    path, title = resolve(body.get("id")), " ".join(str(body.get("title", "")).split())[:120]
    if not path or not title:
        return None
    return save(path, set_meta(path.read_text(), "title", title), f"Rename meeting: {title}")


def rename_speaker(body):
    path = resolve(body.get("id"))
    old, new = str(body.get("from", "")), " ".join(str(body.get("to", "")).split())[:40]
    if not path or not new or re.search(r"[*:]", new):
        return None
    lines = path.read_text().split("\n")
    for index, line in enumerate(lines):
        turn = TURN.match(line)
        if turn and turn.group(2) == old:
            lines[index] = f"**{turn.group(1) or ''}{new}:** {line[turn.end():]}"
    return save(path, "\n".join(lines), f"Rename speaker {old} to {new}")


def delete(body):
    path = resolve(body.get("id"))
    if not path:
        return None
    path.unlink()
    threading.Thread(target=commit, args=(f"Delete {path.name}",), daemon=True).start()
    return {"ok": True}


def add_notes(body):
    """Write the summary for a meeting that has a transcript but no notes."""
    path = resolve(body.get("id"))
    if not path:
        return None
    text = path.read_text()
    lines = text.split("\n")
    turns = [line for line in lines if TURN.match(line)]
    if "\n## Notes\n" in text or not turns:
        return {"error": "This meeting already has notes or has no transcript."}
    if DEMO_MODE:
        return {"error": "Writing notes needs Claude, which the demo does not use."}
    result = pm.summarise("\n\n".join(turns), load_config())
    if not result:
        return {"error": "The summary could not be made. Check that the Claude CLI is signed in."}
    title, notes = result
    first = text.index(turns[0])
    heading = "" if text[:first].rstrip().endswith("## Transcript") else "## Transcript\n\n"
    marker = text[:first].rfind("## Transcript") if not heading else first
    text = f"{text[:marker]}## Notes\n\n{notes}\n\n{heading}{text[marker:]}"
    if title and "title" not in front_matter(lines):
        text = set_meta(text, "title", title)
    return save(path, text, f"Add notes to {path.name}")


def recording_for(path, meta=None):
    """The recordings folder that a transcript was made from, while its audio is kept."""
    if meta is None:
        meta = front_matter(path.read_text(errors="replace").split("\n"))
    if meta.get("recording"):
        folder = pm.RECORDINGS / Path(str(meta["recording"])).name
        return folder if folder.is_dir() else None
    if not pm.RECORDINGS.is_dir() or not meta.get("start"):
        return None
    wanted = f"{meta.get('date')}T{meta.get('start')}"
    for folder in pm.RECORDINGS.iterdir():
        try:
            begun = json.loads((folder / "meta.json").read_text())["start"]
        except (OSError, ValueError, KeyError):
            continue
        if begun[:16] == wanted:
            return folder
    return None


def audio_clip(path, start, seconds=30):
    """Both tracks mixed into one WAV from `start` seconds on."""
    folder = recording_for(path)
    if not folder:
        return None
    rate, mixed = 16000, None
    for name in ("system.wav", "mic.wav"):
        wav = folder / name
        if not wav.exists():
            continue
        with open(wav, "rb") as handle:
            handle.seek(44 + int(max(0, start) * rate) * 2)
            data = handle.read(int(seconds * rate) * 2)
            samples = array.array("h", data[:len(data) - len(data) % 2])   # a cut-off file can end mid-sample
        if sys.byteorder == "big":
            samples.byteswap()
        if mixed is None:
            mixed = samples
        else:
            if len(samples) > len(mixed):
                mixed, samples = samples, mixed
            for i, value in enumerate(samples):
                mixed[i] = max(-32768, min(32767, mixed[i] + value))
    if not mixed:
        return None
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        if sys.byteorder == "big":
            mixed.byteswap()
        clip.writeframes(mixed.tobytes())
    return out.getvalue()


def settings(body=None):
    config = pm.load_config()   # a broken file is reported, never overwritten
    if body is not None:
        stored = json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.exists() else {}
        for key, value in body.items():
            kind, check = SETTINGS.get(key, (None, None))
            if kind is None or type(value) is not kind or (check and not check(value)):
                return {"error": f"That value for {key} is not allowed."}
            stored[key] = value
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        pm.write_atomic(CONFIG_FILE, json.dumps(stored, indent=2, ensure_ascii=False) + "\n")
        config = pm.load_config()
    return {key: config.get(key) for key in SETTINGS} | {
        "askBeforeRecording": config.get("askBeforeRecording", True),
        "promptCountdownSeconds": config.get("promptCountdownSeconds", 30),
        "consentPrompt": config.get("consentPrompt", True),
        "autoDetect": config.get("autoDetect", True),
        "showRecordingBar": config.get("showRecordingBar", True),
        "myAliases": config.get("myAliases", ""),
    }


# Export

def plain_text(path):
    """A meeting as plain text: title and date, the notes without Markdown marks, and the
    transcript as "[hh:mm:ss] Speaker: text" lines. For pasting into email or a document."""
    meeting = read_meeting(path)
    lines = meeting["text"].split("\n")
    body = lines[lines.index("---", 1) + 1:] if lines and lines[0] == "---" and "---" in lines[1:] else lines
    out = [meeting["name"], " · ".join(filter(None, [meeting["date"],
           meeting["start"] and f"{meeting['start']}–{meeting['end']}", meeting["minutes"] and f"{meeting['minutes']} min"])), ""]
    for line in body:
        if line.startswith("# "):
            continue
        turn = TURN.match(line)
        if turn:
            out.append(f"{(turn.group(1) or '').strip()} {turn.group(2)}: {line[turn.end():]}".strip())
            continue
        line = re.sub(r"^#{2,6} +", "", line)
        line = re.sub(r"^(\s*)- \[[xX]\] ", r"\1[done] ", line)
        line = re.sub(r"^(\s*)- \[ \] ", r"\1[ ] ", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
        line = re.sub(r"^> ", "", line)
        out.append(line)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"
    return text


def owner_and_task(text):
    """("Owner", "task") from an action item "Owner: task", or ("", text)."""
    match = re.match(r"^([^:]{1,40}):\s+(.*)$", text)
    return (match.group(1).strip(), match.group(2)) if match else ("", text)


def actions_csv(query="", include_done=False):
    """Every action item (of the meetings matching `query`) as CSV, due dates first."""
    rows = []
    for meeting in all_meetings(query):
        for action in meeting["actions"]:
            if action["done"] and not include_done:
                continue
            due = DUE.search(action["text"])
            owner, task = owner_and_task(DUE.sub("", action["text"]))
            rows.append({"due": due.group(1) if due else "", "owner": owner, "task": task,
                         "done": "yes" if action["done"] else "no", "meeting": meeting["name"],
                         "date": meeting["date"], "file": meeting["id"]})
    rows.sort(key=lambda r: (r["due"] == "", r["due"], r["date"]), reverse=False)
    out = io.StringIO()
    writer = csv.DictWriter(out, ["due", "owner", "task", "done", "meeting", "date", "file"], lineterminator="\n")
    writer.writeheader()
    for row in rows:
        # A cell that starts like a formula is run by spreadsheet apps; keep it text.
        writer.writerow({k: ("'" + v if v[:1] in ("=", "+", "-", "@") else v) for k, v in row.items()})
    return out.getvalue()


def download_name(path, suffix):
    """A file name for the browser: the transcript's own name with another suffix."""
    return Path(path).stem + suffix


# Demo

def make_demo(root, today=None):
    """Copy the made-up meetings in demo/ into root, moved in time so that the newest one
    was yesterday (due dates stay in the near future). Returns the transcripts folder."""
    sources = sorted(DEMO.glob("*.md"))
    if not sources:
        raise SystemExit(f"error: no demo meetings in {DEMO}")
    newest = max(dt.date.fromisoformat(p.name[:10]) for p in sources)
    shift = ((today or dt.date.today()) - dt.timedelta(days=1)) - newest

    def move(match):
        return (dt.date.fromisoformat(match.group(0)) + shift).isoformat()

    notes = Path(root) / "MeetingTranscripts"
    for source in sources:
        name = re.sub(r"^\d{4}-\d{2}-\d{2}", move, source.name)
        target = notes / name[:4] / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(re.sub(r"\b\d{4}-\d{2}-\d{2}\b", move, source.read_text()))
    return notes


def configure(port=None, transcripts=None, demo=False):
    """Point the dashboard at its folders. The demo gets a throwaway folder of its own for
    the notes, settings and recordings, so it never reads or changes the real ones."""
    global PORT, TRANSCRIPTS, CONFIG_FILE, TRUSTED_ORIGINS, DEMO_MODE, RECORDER
    PORT = port or int(os.environ.get("MT_PORT", DEFAULT_PORT))
    DEMO_MODE = demo
    if demo:
        root = Path(tempfile.mkdtemp(prefix="easy-meeting-notes-demo-"))
        atexit.register(shutil.rmtree, root, True)
        pm.SUPPORT = root / "support"
        pm.RECORDINGS = pm.SUPPORT / "recordings"
        pm.HEALTH = pm.SUPPORT / "health.json"
        pm.RECORDINGS.mkdir(parents=True)
        TRANSCRIPTS = make_demo(root)
        RECORDER = root / "no-recorder-in-the-demo"
        (pm.SUPPORT / "config.json").write_text(json.dumps({"summarize": False, "transcriptsDir": str(TRANSCRIPTS)}))
    CONFIG_FILE = pm.SUPPORT / "config.json"
    config = load_config()
    if not demo:
        TRANSCRIPTS = Path(transcripts or os.environ.get("MT_TRANSCRIPTS") or config["transcriptsDir"]).expanduser()
    TRUSTED_ORIGINS = set(config.get("trustedOrigins", [])) if isinstance(config.get("trustedOrigins"), list) else set()


POSTS = {
    "/api/toggle": toggle, "/api/rename": rename, "/api/speaker": rename_speaker,
    "/api/delete": delete, "/api/notes": add_notes, "/api/settings": settings,
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200, kind="application/json", filename=None):
        data = body if isinstance(body, bytes) else (
            body.encode() if isinstance(body, str) else json.dumps(body).encode())
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        """Refuse requests that another website or another machine could have caused."""
        allowed = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in allowed and (
            origin is None or urlparse(origin).netloc in allowed or origin in TRUSTED_ORIGINS
        )

    def end_headers(self):
        if self.headers.get("Origin") in TRUSTED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
        super().end_headers()

    def do_OPTIONS(self):
        if not self.local() or self.headers.get("Origin") not in TRUSTED_ORIGINS:
            return self.reply({"error": "forbidden"}, 403)
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        try:
            self.get()
        except Exception as error:  # answer instead of dropping the connection
            self.reply({"error": str(error)[:200]}, 500)

    def get(self):
        if not self.local():
            return self.reply({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        query = parse_qs(url.query)
        arg = lambda key, default="": query.get(key, [default])[0]  # noqa: E731
        if url.path == "/":
            return self.reply(PAGE.read_bytes(), kind="text/html")
        if url.path == "/api/meetings":
            return self.reply(all_meetings(arg("q").strip()))
        if url.path == "/api/meeting":
            path = resolve(arg("id"))
            if path:
                return self.reply(read_meeting(path))
        if url.path == "/api/status":
            return self.reply(recorder_status() | {"demo": DEMO_MODE})
        if url.path == "/api/settings":
            return self.reply(settings() | {"github": "" if DEMO_MODE else github_url(), "demo": DEMO_MODE})
        if url.path == "/api/health":
            return self.reply(health())
        if url.path == "/api/export":
            path = resolve(arg("id"))
            if path and arg("format", "md") == "md":
                return self.reply(path.read_bytes(), kind="text/markdown", filename=path.name)
            if path and arg("format") == "txt":
                return self.reply(plain_text(path), kind="text/plain", filename=download_name(path, ".txt"))
        if url.path == "/api/export/actions.csv":
            return self.reply(actions_csv(arg("q").strip(), arg("done") == "1"), kind="text/csv",
                              filename=f"action-items-{dt.date.today().isoformat()}.csv")
        if url.path == "/api/audio":
            path = resolve(arg("id"))
            try:
                start = float(arg("t", "0"))
            except ValueError:
                start = -1
            clip = audio_clip(path, start) if path and 0 <= start < 6 * 3600 else None
            if clip:
                return self.reply(clip, kind="audio/wav")
            return self.reply({"error": "no audio"}, 404)
        self.reply({"error": "not found"}, 404)

    def do_POST(self):
        try:
            self.post()
        except Exception as error:  # answer instead of dropping the connection
            self.reply({"error": str(error)[:200]}, 500)

    def post(self):
        if not self.local() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.reply({"error": "forbidden"}, 403)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply({"error": "bad request"}, 400)
        if self.path in ("/api/record", "/api/reveal") and DEMO_MODE:
            return self.reply({"error": "Not available in the demo: nothing is recorded and the files are temporary."}, 400)
        if self.path == "/api/record" and body.get("action") in ("start", "stop", "pause", "resume"):
            if not RECORDER.exists():
                return self.reply({"error": "The recorder app is not installed. Run ./setup.sh."}, 400)
            subprocess.run([str(RECORDER), f"--{body['action']}"], timeout=10)
            return self.reply({"ok": True})
        if self.path == "/api/reveal" and resolve(body.get("id")):
            subprocess.run(["open", "-R", str(resolve(body.get("id")))], timeout=10)
            return self.reply({"ok": True})
        if self.path in POSTS:
            try:
                result = POSTS[self.path](body)
            except (OSError, ValueError, TypeError, pm.ConfigError) as error:
                return self.reply({"error": str(error)}, 400)
            return self.reply(result or {"error": "not found"}, 200 if result else 404)
        self.reply({"error": "not found"}, 404)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local dashboard for Easy Meeting Notes.")
    parser.add_argument("--port", type=int, help=f"port to listen on (default {DEFAULT_PORT}, or $MT_PORT)")
    parser.add_argument("--transcripts", help="folder of transcripts (default: transcriptsDir in the settings)")
    parser.add_argument("--demo", action="store_true",
                        help="show made-up meetings from a throwaway folder; the real notes and settings are not touched")
    args = parser.parse_args(argv)
    configure(args.port, args.transcripts, args.demo)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as error:
        sys.exit(f"error: cannot listen on port {PORT} ({error.strerror}). Another program, perhaps the "
                 f"installed dashboard, is using it. Try: python3 {Path(__file__).name} --port {PORT + 1}"
                 + (" --demo" if args.demo else ""))
    print(f"{'demo ' if args.demo else ''}dashboard on http://localhost:{PORT}"
          + (f" (made-up meetings in {TRANSCRIPTS}; removed when you press Ctrl-C)" if args.demo else ""), flush=True)
    # Stop cleanly on Ctrl-C and on kill/launchctl, so the demo folder is removed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
