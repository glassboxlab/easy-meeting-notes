"""Tests for the parts that must keep working when something else fails.

Run with:  python3 -m unittest discover -s tests
Nothing here calls whisper, Claude, GitHub or the real recordings folder.
"""

import array
import io
import json
import time
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dashboard  # noqa: E402
import process_meeting as pm  # noqa: E402

REAL_MODEL_PROBLEM = pm.model_problem


def write_wav(path, samples, broken_header=False):
    data = array.array("h", samples).tobytes()
    size = 0 if broken_header else len(data)
    header = b"RIFF" + struct.pack("<I", size + 36) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) + b"data" + struct.pack("<I", size)
    path.write_bytes(header + data)


def ui_rows(path, rows):
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        (self.repo / "transcripts").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.recordings = self.tmp / "recordings"
        self.recordings.mkdir()
        self.patches = [
            mock.patch.object(pm, "HEALTH", self.tmp / "health.json"),
            mock.patch.object(pm, "RECORDINGS", self.recordings),
            mock.patch("sys.stdout", new_callable=io.StringIO),   # progress lines, not test output
        ]
        for patch in self.patches:
            patch.start()
        self.config = {**pm.DEFAULTS, "transcriptsDir": str(self.repo / "transcripts"), "pushToGitHub": False}

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def session(self, name="2026-12-03_090000", **meta):
        folder = self.recordings / name
        folder.mkdir()
        base = {"start": "2026-12-03T09:00:00-08:00", "end": "2026-12-03T09:10:00-08:00", "app": "Zoom",
                "peak_system": 0.5, "peak_mic": 0.5}
        (folder / "meta.json").write_text(json.dumps({**base, **meta}))
        write_wav(folder / "system.wav", [0] * 1600)
        write_wav(folder / "mic.wav", [0] * 1600)
        return folder


class SpeakerNames(Base):
    def test_one_unmuted_participant_is_named(self):
        folder = self.session()
        ui_rows(folder / "ui.jsonl", [
            {"t": 0, "add": [], "remove": [], "tiles": ["300x200 Dana Lee, Computer audio unmuted",
                                                         "300x200 Sam Park, Computer audio muted"]},
        ])
        timeline = pm.speaker_timeline(folder)
        self.assertEqual(pm.name_speaker(timeline, 1, 5, "Others"), "Dana Lee")

    def test_unknown_speaker_falls_back(self):
        self.assertEqual(pm.name_speaker([], 0, 5, "Others"), "Others")
        self.assertEqual(pm.name_speaker([(0, None)], 0, 5, "Others"), "Others")

    def test_captions_name_known_people_only(self):
        folder = self.session()
        ui_rows(folder / "ui.jsonl", [
            {"t": 1, "add": ["AXStaticText Value: Dana Lee", "AXStaticText Value: so the loader is done now"], "remove": []},
            {"t": 6, "add": ["AXStaticText Value: Sam Park", "AXStaticText Value: great, I will check it today"],
             "remove": ["AXStaticText Value: Dana Lee"]},
            {"t": 9, "add": ["AXStaticText Value: Inbox", "AXStaticText Value: three unread messages here"], "remove": []},
        ])
        timeline = pm.caption_timeline(folder, ["Dana Lee", "Sam Park"])
        self.assertEqual(timeline, [(1, "Dana Lee"), (6, "Sam Park")])
        self.assertEqual(pm.caption_timeline(folder, []), [])


class Process(Base):
    def run_process(self, folder, system=None, mic=None, summary=("A title", "### Summary\n- point")):
        def fake_transcribe(wav, config):
            result = {"system.wav": system, "mic.wav": mic}[wav.name]
            if isinstance(result, Exception):
                raise result
            return result or []
        with mock.patch.object(pm, "transcribe", fake_transcribe), \
                mock.patch.object(pm, "summarise", return_value=summary) as summarise:
            status = pm.process(folder, self.config)
        files = list((self.repo / "transcripts").rglob("*.md"))
        return status, (files[0].read_text() if files else ""), summarise

    def test_bad_track_and_bad_name_log_still_give_a_transcript(self):
        folder = self.session()
        (folder / "ui.jsonl").write_text("not json\n{broken")
        status, text, _ = self.run_process(folder, system=[(0, 3, "hello from the other side")], mic=RuntimeError("bad"))
        self.assertIn("Others:** hello from the other side", text)
        self.assertIn("Part of this recording is missing", text)
        self.assertIn("speaker names not available", status)

    def test_both_tracks_failing_keeps_the_audio(self):
        folder = self.session()
        with self.assertRaises(RuntimeError):
            self.run_process(folder, system=RuntimeError("x"), mic=RuntimeError("y"))
        self.assertTrue((folder / "system.wav").exists())

    def test_no_summary_still_saves(self):
        folder = self.session()
        status, text, _ = self.run_process(folder, mic=[(0, 2, "just me talking")], summary=None)
        self.assertIn("Me:** just me talking", text)
        self.assertNotIn("## Notes", text)
        self.assertIn("no summary", status)

    def test_calendar_title_attendees_and_recording_link(self):
        folder = self.session(calendar={"title": "Design review", "attendees": ["Dana Lee"]})
        status, text, summarise = self.run_process(folder, system=[(0, 2, "hi all")])
        self.assertIn('title: "Design review"', text)
        self.assertIn('attendees: ["Dana Lee"]', text)
        self.assertIn(f"recording: {folder.name}", text)
        self.assertIn("design-review", status)
        self.assertIn("Dana Lee", summarise.call_args.args[2])


class Recovery(Base):
    def test_cut_off_recording_is_repaired(self):
        folder = self.recordings / "2026-12-03_100000"
        folder.mkdir()
        (folder / "start.json").write_text(json.dumps({"start": "2026-12-03T10:00:00-08:00", "app": "Zoom"}))
        write_wav(folder / "system.wav", [1000] * 32000, broken_header=True)
        self.assertTrue(pm.recover(folder))
        meta = json.loads((folder / "meta.json").read_text())
        self.assertTrue(meta["interrupted"])
        self.assertEqual(meta["duration_seconds"], 2)
        with wave.open(str(folder / "system.wav")) as clip:
            self.assertEqual(clip.getnframes(), 32000)


class MissingTools(Base):
    def test_missing_whisper_is_named(self):
        with mock.patch.object(pm, "find_whisper", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "brew install whisper-cpp"):
                pm.transcribe(self.tmp / "a.wav", self.config)

    def test_missing_model_is_named(self):
        with mock.patch.object(pm, "find_whisper", return_value="/x/whisper-cli"):
            with self.assertRaisesRegex(RuntimeError, "speech model is missing"):
                pm.transcribe(self.tmp / "a.wav", {**self.config, "whisperModel": str(self.tmp / "none.bin")})


class Publish(Base):
    def test_commit_without_remote(self):
        (self.repo / "transcripts" / "a.md").write_text("x")
        self.assertEqual(pm.publish(self.repo / "transcripts", "test", True), "saved")

    def test_folder_without_git_is_only_saved(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        (plain / "a.md").write_text("x")
        self.assertEqual(pm.publish(plain, "test", True), "saved")
        self.assertFalse((plain / ".git").exists())

    def test_repository_further_up_is_left_alone(self):
        deep = self.repo / "notes" / "meetings"
        deep.mkdir(parents=True)
        (deep / "a.md").write_text("x")
        self.assertEqual(pm.publish(deep, "test", True), "saved")
        log = subprocess.run(["git", "-C", str(self.repo), "log", "--oneline"], capture_output=True, text=True)
        self.assertEqual(log.stdout.strip(), "")

    def test_defaults_keep_meetings_out_of_the_code_and_off_github(self):
        code = Path(pm.__file__).resolve().parent
        folder = Path(pm.DEFAULTS["transcriptsDir"]).expanduser().resolve()
        self.assertNotIn(code, [folder, *folder.parents])
        self.assertFalse(pm.DEFAULTS["pushToGitHub"])

    def test_git_failure_keeps_the_file(self):
        (self.repo / "transcripts" / "a.md").write_text("x")
        with mock.patch.object(pm, "git", side_effect=RuntimeError("broken")):
            self.assertIn("git failed", pm.publish(self.repo / "transcripts", "test", True))
        self.assertTrue((self.repo / "transcripts" / "a.md").exists())
        self.assertFalse(json.loads(pm.HEALTH.read_text())["push"]["ok"])


class Dashboard(Base):
    def setUp(self):
        super().setUp()
        self.patches += [
            mock.patch.object(dashboard, "TRANSCRIPTS", self.repo / "transcripts"),
            mock.patch.object(dashboard, "commit", lambda message: None),
            # As if whisper and its model were installed, whatever this machine has.
            mock.patch.object(pm, "find_whisper", return_value="/x/whisper-cli"),
            mock.patch.object(pm, "model_problem", return_value=""),
        ]
        for patch in self.patches[-4:]:
            patch.start()
        self.note = self.repo / "transcripts" / "m.md"
        self.note.write_text("---\ndate: 2026-12-03\nstart: \"09:00\"\n---\n\n# M\n\n## Notes\n\n### Action items\n"
                             "- [ ] Me: send slides (due 2026-12-05)\n- [ ] Dana: book room\n\n## Transcript\n\n"
                             "**[00:00:01] Others:** hello\n\n**[00:00:04] Me:** hi\n")

    def test_tick_by_text_after_the_line_moved(self):
        result = dashboard.toggle({"id": "m.md", "line": 0, "text": "Dana: book room", "done": True})
        self.assertTrue(result["done"])
        self.assertIn("- [x] Dana: book room", self.note.read_text())
        again = dashboard.toggle({"id": "m.md", "line": result["line"], "text": "Dana: book room", "done": True})
        self.assertTrue(again["done"])
        self.assertIn("- [x] Dana: book room", self.note.read_text())

    def test_rename_speaker_and_meeting(self):
        dashboard.rename_speaker({"id": "m.md", "from": "Others", "to": "Dana Lee"})
        dashboard.rename({"id": "m.md", "title": "Planning"})
        text = self.note.read_text()
        self.assertIn("**[00:00:01] Dana Lee:** hello", text)
        self.assertIn('title: "Planning"', text)
        self.assertIsNone(dashboard.rename_speaker({"id": "m.md", "from": "Me", "to": "bad:name"}))

    def test_failed_recording_is_reported_and_not_shown_as_writing_up(self):
        folder = self.recordings / "2026-12-03_0900"
        folder.mkdir()
        (folder / "meta.json").write_text("{}")
        self.assertTrue(dashboard.recorder_status()["transcribing"])
        (folder / "failed").write_text("no model")
        self.assertFalse(dashboard.recorder_status()["transcribing"])
        pm.record_health("transcribe", False, "whisper-cli is not installed")
        with mock.patch.object(dashboard, "claude_sign_in", return_value=None):
            self.assertIn("could not be transcribed", dashboard.health()[0]["title"])

    def test_missing_claude_is_a_hint_not_an_error(self):
        pm.record_health("summary", False, "the Claude CLI is not installed")
        with mock.patch.object(dashboard, "claude_sign_in", return_value=None), \
                mock.patch.object(pm, "load_config", return_value={**pm.DEFAULTS, "transcriptsDir": str(self.repo / "transcripts")}):
            found = dashboard.health()
        self.assertEqual([w["level"] for w in found], ["warn"])
        self.assertIn("Notes are off", found[0]["title"])

    def test_missing_speech_tools_are_warned_about_before_a_meeting_fails(self):
        config = {**pm.DEFAULTS, "transcriptsDir": str(self.repo / "transcripts"), "summarize": False,
                  "whisperModel": str(self.tmp / "Models/none.bin")}
        with mock.patch.object(pm, "find_whisper", return_value=None), \
                mock.patch.object(pm, "model_problem", REAL_MODEL_PROBLEM), \
                mock.patch.object(pm, "load_config", return_value=config):
            found = dashboard.health()
        self.assertEqual(found[0]["title"], "Meetings cannot be transcribed yet")
        self.assertIn("brew install whisper-cpp", found[0]["detail"])
        self.assertIn(str(self.tmp / "Models/none.bin"), found[0]["detail"])

    def test_transcripts_folder_reached_through_a_link(self):
        link = self.tmp / "link"
        link.symlink_to(self.repo / "transcripts")
        with mock.patch.object(dashboard, "TRANSCRIPTS", link):
            found = dashboard.resolve("m.md")
            self.assertEqual(dashboard.read_meeting(found)["id"], "m.md")
            self.assertEqual(dashboard.all_meetings()[0]["id"], "m.md")

    def test_paths_outside_transcripts_are_refused(self):
        self.assertIsNone(dashboard.resolve("../../etc/passwd"))
        self.assertIsNone(dashboard.resolve("../health.json"))

    def test_audio_clip_mixes_both_tracks(self):
        folder = self.session("2026-12-03_090000", start="2026-12-03T09:00:00-08:00")
        write_wav(folder / "system.wav", [1000] * 48000)
        write_wav(folder / "mic.wav", [500] * 16000)
        text = self.note.read_text().replace("---\n\n#", "recording: 2026-12-03_090000\n---\n\n#", 1)
        self.note.write_text(text)
        clip = dashboard.audio_clip(self.note, 0, seconds=2)
        with wave.open(io.BytesIO(clip)) as audio:
            frames = array.array("h", audio.readframes(audio.getnframes()))
        self.assertEqual(len(frames), 32000)
        self.assertEqual(frames[0], 1500)
        self.assertEqual(frames[-1], 1000)

    def test_settings_reject_bad_values(self):
        with mock.patch.object(dashboard, "CONFIG_FILE", self.tmp / "config.json"), \
                mock.patch.object(pm, "SUPPORT", self.tmp):
            self.assertIn("error", dashboard.settings({"promptCountdownSeconds": -1}))
            self.assertIn("error", dashboard.settings({"repoDir": "/tmp"}))
            self.assertNotIn("error", dashboard.settings({"myAliases": "Sam"}))
            self.assertNotIn("error", dashboard.settings({"keepAudioDays": 0}))
            self.assertIn("error", dashboard.settings({"keepAudioDays": -1}))

    def test_pause_shows_from_the_live_file(self):
        with mock.patch.object(pm, "SUPPORT", self.tmp):
            live = {"recording": True, "paused": True, "app": "Zoom", "seconds": 75, "at": int(time.time())}
            (self.tmp / "live.json").write_text(json.dumps(live))
            status = dashboard.recorder_status()
            self.assertTrue(status["recording"] and status["paused"])
            self.assertEqual(status["seconds"], 75)
            (self.tmp / "live.json").write_text(json.dumps({**live, "at": int(time.time()) - 60}))
            self.assertFalse(dashboard.recorder_status()["recording"])   # stale: the app is gone


class AudioCleanup(Base):
    def test_audio_is_deleted_once_transcribed_by_default(self):
        self.assertEqual(pm.DEFAULTS["keepAudioDays"], 0)
        done, failed = self.session("2026-12-03_090000"), self.session("2026-12-03_100000")
        (done / "done").write_text("x.md\n")
        (failed / "failed").write_text("no model\n")
        pm.purge_audio(self.config)
        self.assertFalse(done.exists())
        self.assertTrue((failed / "system.wav").exists())

    def test_long_recording_with_no_words_keeps_its_audio(self):
        folder = self.session(duration_seconds=1452)
        with mock.patch.object(pm, "transcribe", return_value=[]):
            self.assertIn("audio kept", pm.process(folder, self.config))
        pm.purge_audio(self.config)
        self.assertTrue((folder / "system.wav").exists())

    def test_days_setting_keeps_recent_audio(self):
        folder = self.session()
        (folder / "done").write_text("x.md\n")
        pm.purge_audio({**self.config, "keepAudioDays": 7})
        self.assertTrue(folder.exists())


if __name__ == "__main__":
    unittest.main()
