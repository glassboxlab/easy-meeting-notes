#!/usr/bin/env python3
"""Local dashboard for the meeting transcripts: http://localhost:8377

Lists every meeting in transcripts/ with search, notes, transcript and action items, and
lets you rename meetings and speakers, tick action items, add missing notes, delete a
meeting, control the recorder and change its settings. Every edit changes the Markdown
file and is committed and pushed. Listens on this Mac only.
"""

import array
import datetime as dt
import io
import shutil
import struct
import wave
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import process_meeting as pm

PORT = int(os.environ.get("MT_PORT", "8377"))
TRANSCRIPTS = Path(os.environ.get("MT_TRANSCRIPTS", pm.load_config()["transcriptsDir"]))
RECORDER = Path.home() / "Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber"
CONFIG_FILE = pm.SUPPORT / "config.json"
PAGE = Path(__file__).with_name("dashboard.html")
CHECKBOX = re.compile(r"^(\s*- \[)([ xX])(\]\s+)(.*)$")
TURN = re.compile(r"^\*\*(\[[\d:]+\] )?([^*]+):\*\* ")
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
# Other local pages allowed to read meetings and tick action items: "trustedOrigins" in
# config.json, for example ["http://localhost:7777"]. Nobody by default.
TRUSTED_ORIGINS = set(pm.load_config().get("trustedOrigins", []))
git_lock = threading.Lock()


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
        "audio": bool(meta.get("recording") or meta.get("app")) and recording_for(path) is not None,
        "text": text,
    }


def all_meetings(query=""):
    meetings = []
    for path in sorted(TRANSCRIPTS.rglob("*.md"), reverse=True):
        meeting = read_meeting(path)
        text = meeting.pop("text")
        if query:
            position = text.lower().find(query.lower())
            if position < 0 and query.lower() not in meeting["name"].lower():
                continue
            if position >= 0:
                start = max(0, position - 60)
                meeting["snippet"] = re.sub(r"[*#>\n]+", " ", text[start:position + 120]).strip()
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
        claude = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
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
    config, warnings = pm.load_config(), []
    login = "Open Terminal and run: claude auth login"
    if config["summarize"]:
        auth = claude_sign_in()
        if auth is not None and not auth.get("loggedIn"):
            warnings.append({"level": "error", "title": "Notes are paused: Claude is signed out", "detail": login})
        elif auth and auth.get("loginExpiresAt"):
            expires = dt.datetime.fromisoformat(auth["loginExpiresAt"].replace("Z", "+00:00"))
            left = expires - dt.datetime.now(dt.timezone.utc)
            if left.total_seconds() < 0:
                warnings.append({"level": "error", "title": "Notes are paused: the Claude sign-in expired", "detail": login})
            elif left.days < 4:
                local = expires.astimezone().strftime("%a %b %-d, %-I:%M %p")
                warnings.append({"level": "warn", "title": f"Claude sign-in ends {local}",
                                 "detail": "Sign in again before then so meetings keep getting notes. " + login})
    try:
        state = json.loads(pm.HEALTH.read_text()) if pm.HEALTH.exists() else {}
    except ValueError:
        state = {}
    failed = state.get("transcribe", {})
    if failed and not failed.get("ok"):
        warnings.insert(0, {"level": "error", "title": "A meeting could not be transcribed",
                            "detail": f"{failed.get('detail', '')[:200]} The audio is kept and tried again "
                                      "when the recorder starts or after the next meeting."})
    summary = state.get("summary", {})
    if config["summarize"] and summary and not summary.get("ok") and "not installed" in summary.get("detail", ""):
        warnings.append({"level": "warn", "title": "Notes are off: the Claude CLI is not installed",
                         "detail": "Transcripts are saved either way. For a summary and action items, install "
                                   "Claude Code and run: claude auth login. Or turn Notes off in Settings."})
    elif config["summarize"] and summary and not summary.get("ok"):
        warnings.append({"level": "error", "title": "The last meeting notes could not be written",
                         "detail": f"{summary.get('detail', '')[:160]} The transcript is saved; notes are "
                                   "added after the next meeting once this works, or use Write notes with Claude."})
    if config["pushToGitHub"] and pm.transcripts_repo(TRANSCRIPTS):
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
        pm.publish(TRANSCRIPTS, message, pm.load_config()["pushToGitHub"])


def save(path, text, message):
    path.write_text(text)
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
        number = next((i for i, l in enumerate(lines) if (m := CHECKBOX.match(l)) and m.group(4) == text), -1)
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
    result = pm.summarise("\n\n".join(turns), pm.load_config())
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


def recording_for(path):
    """The recordings folder that a transcript was made from, while its audio is kept."""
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
            samples = array.array("h", handle.read(int(seconds * rate) * 2 // 2 * 2))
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
    config = pm.load_config()
    if body is not None:
        stored = json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.exists() else {}
        for key, value in body.items():
            kind, check = SETTINGS.get(key, (None, None))
            if kind is None or type(value) is not kind or (check and not check(value)):
                return {"error": f"That value for {key} is not allowed."}
            stored[key] = value
        CONFIG_FILE.write_text(json.dumps(stored, indent=2, ensure_ascii=False))
        config = pm.load_config()
    return {key: config.get(key) for key in SETTINGS} | {
        "askBeforeRecording": config.get("askBeforeRecording", True),
        "promptCountdownSeconds": config.get("promptCountdownSeconds", 30),
        "consentPrompt": config.get("consentPrompt", True),
        "autoDetect": config.get("autoDetect", True),
        "showRecordingBar": config.get("showRecordingBar", True),
        "myAliases": config.get("myAliases", ""),
    }


POSTS = {
    "/api/toggle": toggle, "/api/rename": rename, "/api/speaker": rename_speaker,
    "/api/delete": delete, "/api/notes": add_notes, "/api/settings": settings,
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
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
        if url.path == "/":
            return self.reply(PAGE.read_bytes(), kind="text/html")
        if url.path == "/api/meetings":
            return self.reply(all_meetings(query.get("q", [""])[0].strip()))
        if url.path == "/api/meeting":
            path = resolve(query.get("id", [""])[0])
            if path:
                return self.reply(read_meeting(path))
        if url.path == "/api/status":
            return self.reply(recorder_status())
        if url.path == "/api/settings":
            return self.reply(settings() | {"github": github_url()})
        if url.path == "/api/health":
            return self.reply(health())
        if url.path == "/api/audio":
            path = resolve(query.get("id", [""])[0])
            try:
                start = float(query.get("t", ["0"])[0])
            except ValueError:
                start = -1
            clip = audio_clip(path, start) if path and 0 <= start < 6 * 3600 else None
            if clip:
                return self.reply(clip, kind="audio/wav")
            return self.reply({"error": "no audio"}, 404)
        self.reply({"error": "not found"}, 404)

    def do_POST(self):
        if not self.local() or self.headers.get("Content-Type") != "application/json":
            return self.reply({"error": "forbidden"}, 403)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply({"error": "bad request"}, 400)
        if self.path == "/api/record" and body.get("action") in ("start", "stop", "pause", "resume"):
            subprocess.run([str(RECORDER), f"--{body['action']}"], timeout=10)
            return self.reply({"ok": True})
        if self.path == "/api/reveal" and resolve(body.get("id")):
            subprocess.run(["open", "-R", str(resolve(body.get("id")))], timeout=10)
            return self.reply({"ok": True})
        if self.path in POSTS:
            try:
                result = POSTS[self.path](body)
            except (OSError, ValueError, TypeError) as error:
                return self.reply({"error": str(error)}, 400)
            return self.reply(result or {"error": "not found"}, 200 if result else 404)
        self.reply({"error": "not found"}, 404)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"dashboard on http://localhost:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
