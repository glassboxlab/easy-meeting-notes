"""Transcription robustness: long tracks in parts, retries, missing or broken pieces.

A small Python script stands in for whisper-cli, so these run the real subprocess path
without the 1.6 GB model.
"""

import array
import json
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import process_meeting as pm  # noqa: E402
from test_pipeline import Base, write_wav  # noqa: E402

FAKE_WHISPER = textwrap.dedent('''\
    #!/usr/bin/env python3
    """Writes one segment per input file covering all of it, like whisper-cli -oj would."""
    import json, os, sys, wave
    args = sys.argv[1:]
    source, prefix = args[args.index("-f") + 1], args[args.index("-of") + 1]
    with open(os.environ["FAKE_WHISPER_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
    flag = os.environ.get("FAKE_WHISPER_FAIL_ONCE")
    if flag and not os.path.exists(flag):
        open(flag, "w").close()
        sys.exit("whisper_init: failed to load model")
    with wave.open(source) as audio:
        ms = audio.getnframes() * 1000 // audio.getframerate()
    name = os.path.basename(source)
    with open(prefix + ".json", "w") as out:
        json.dump({"transcription": [{"offsets": {"from": 0, "to": ms}, "text": " words in " + name},
                                     {"offsets": {"from": 0, "to": 10}, "text": " Thank you."}]}, out)
''')


def tone_with_gaps(seconds, gaps, rate=pm.RATE):
    """Loud samples, silent during each (start, end) gap in seconds."""
    samples = array.array("h", [8000, -8000]) * (seconds * rate // 2)
    for start, end in gaps:
        samples[int(start * rate):int(end * rate)] = array.array("h", [0]) * (int(end * rate) - int(start * rate))
    return samples


class Whisper(Base):
    def setUp(self):
        super().setUp()
        self.fake = self.tmp / "whisper-cli"
        self.fake.write_text(FAKE_WHISPER)
        self.fake.chmod(0o755)
        self.log = self.tmp / "calls.jsonl"
        models = self.tmp / "models"
        models.mkdir()
        (models / "model.bin").write_bytes(b"x" * 2000)
        (models / "vad.bin").write_bytes(b"x" * 2000)
        self.config = {**self.config, "whisperModel": str(models / "model.bin"), "vadModel": str(models / "vad.bin")}
        self.patches += [
            mock.patch.object(pm, "find_whisper", return_value=str(self.fake)),
            mock.patch.dict(pm.MODEL_MIN_BYTES, {"whisperModel": 1000, "vadModel": 1000}),
            mock.patch.dict(os.environ, {"FAKE_WHISPER_LOG": str(self.log)}),
        ]
        for patch in self.patches[-3:]:
            patch.start()

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_short_track_is_one_call_and_drops_invented_lines(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, [100] * 16000 * 3)
        segments = pm.transcribe(wav, self.config)
        self.assertEqual(segments, [(0.0, 3.0, "words in system.wav")])
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("--vad", self.calls()[0])
        self.assertFalse((self.tmp / "system.json").exists())   # whisper's output is cleaned up

    def test_long_track_goes_in_parts_cut_at_a_quiet_moment(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, tone_with_gaps(170, [(50.0, 50.6), (105.0, 105.6)]))
        plan = pm.chunk_plan(wav, chunk_seconds=60, search_seconds=20)
        self.assertEqual(len(plan), 3)
        self.assertTrue(50.0 <= plan[0][1] / pm.RATE <= 50.6, plan)
        self.assertTrue(105.0 <= plan[1][1] / pm.RATE <= 105.6, plan)
        self.assertEqual(plan[-1][1], 170 * pm.RATE)
        segments = pm.transcribe(wav, self.config, chunk_seconds=60)
        self.assertEqual([text for _, _, text in segments], [f"words in system-part00{n}.wav" for n in (1, 2, 3)])
        starts = [start for start, _, _ in segments]
        self.assertEqual(starts, [0.0, round(plan[1][0] / pm.RATE, 2), round(plan[2][0] / pm.RATE, 2)])
        self.assertAlmostEqual(segments[-1][1], 170, places=1)
        self.assertEqual(sorted(p.name for p in self.tmp.glob("system*")), ["system.wav"])   # parts cleaned up

    def test_a_part_done_before_a_failure_is_not_done_again(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, tone_with_gaps(130, []))
        (self.tmp / "system-part001.json").write_text(json.dumps(
            {"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "kept from last time"}]}))
        segments = pm.transcribe(wav, self.config, chunk_seconds=60)
        self.assertEqual(segments[0][2], "kept from last time")
        self.assertEqual(len(self.calls()), 1)    # only the second part ran

    def test_a_half_written_part_is_done_again(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, tone_with_gaps(130, []))
        (self.tmp / "system-part001.json").write_text('{"transcription": [{"offs')
        segments = pm.transcribe(wav, self.config, chunk_seconds=60)
        self.assertEqual([text for _, _, text in segments], ["words in system-part001.wav", "words in system-part002.wav"])

    def test_a_failed_run_is_tried_again_without_the_voice_detector(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, [100] * 16000)
        with mock.patch.dict(os.environ, {"FAKE_WHISPER_FAIL_ONCE": str(self.tmp / "failed-once")}):
            segments = pm.transcribe(wav, self.config)
        self.assertEqual(len(segments), 1)
        first, second = self.calls()
        self.assertIn("--vad", first)
        self.assertNotIn("--vad", second)

    def test_whisper_failing_twice_names_its_error(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, [100] * 16000)
        self.fake.write_text("#!/bin/sh\necho 'ggml_metal_init: out of memory' >&2\nexit 1\n")
        with self.assertRaisesRegex(RuntimeError, "out of memory"):
            pm.transcribe(wav, self.config)

    def test_a_hung_whisper_is_stopped(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, [100] * 16000)
        with mock.patch.object(pm.subprocess, "run", side_effect=subprocess.TimeoutExpired("whisper-cli", 600)):
            with self.assertRaisesRegex(RuntimeError, "no answer after 10 minutes"):
                pm.transcribe(wav, self.config)

    def test_a_cut_off_model_download_is_named(self):
        Path(self.config["whisperModel"]).write_bytes(b"x" * 10)
        with self.assertRaisesRegex(RuntimeError, "download was cut off"):
            pm.transcribe(self.tmp / "a.wav", self.config)

    def test_missing_voice_detector_is_not_fatal(self):
        wav = self.tmp / "system.wav"
        write_wav(wav, [100] * 16000)
        os.remove(self.config["vadModel"])
        self.assertEqual(len(pm.transcribe(wav, self.config)), 1)
        self.assertNotIn("--vad", self.calls()[0])


class Process(Base):
    def test_a_failed_track_with_a_silent_other_track_keeps_the_audio(self):
        # The microphone was silent, and the other side failed: that is a fault, not a
        # quiet meeting, so no transcript is claimed and the audio stays for another try.
        folder = self.session(peak_mic=0.0)
        with mock.patch.object(pm, "transcribe", side_effect=RuntimeError("whisper-cli is not installed")):
            with self.assertRaisesRegex(RuntimeError, "audio kept"):
                pm.process(folder, self.config)
        self.assertFalse((folder / "done").exists())
        pm.purge_audio(self.config)
        self.assertTrue((folder / "system.wav").exists())

    def test_two_meetings_in_the_same_minute_keep_both_files(self):
        first = self.session("2026-12-03_090000")
        second = self.recordings / "2026-12-03_090030"
        second.mkdir()
        (second / "meta.json").write_text((first / "meta.json").read_text())
        write_wav(second / "system.wav", [0] * 1600)
        config = {**self.config, "summarize": False}
        with mock.patch.object(pm, "transcribe", return_value=[(0, 1, "first meeting")]):
            pm.process(first, config)
        with mock.patch.object(pm, "transcribe", return_value=[(0, 1, "second meeting")]):
            pm.process(second, config)
        files = sorted((self.repo / "transcripts/2026").glob("*.md"))
        self.assertEqual([f.name for f in files], ["2026-12-03_0900_zoom-2.md", "2026-12-03_0900_zoom.md"])
        with mock.patch.object(pm, "transcribe", return_value=[(0, 1, "first meeting, again")]):
            pm.process(first, config)    # the same recording again replaces its own file
        self.assertEqual(len(list((self.repo / "transcripts/2026").glob("*.md"))), 2)
        self.assertIn("first meeting, again", files[1].read_text())


class Summary(Base):
    def run_claude(self, *answers):
        results = [a if isinstance(a, Exception) else subprocess.CompletedProcess([], a[0], a[1], a[2])
                   for a in answers]
        with mock.patch.object(pm, "find_claude", return_value="/bin/claude"), \
                mock.patch.object(pm.subprocess, "run", side_effect=results) as run:
            return pm.summarise("**[00:00:01] Me:** hi", self.config, wait=0), run.call_count

    def test_a_passing_failure_is_tried_again(self):
        result, calls = self.run_claude(subprocess.TimeoutExpired("claude", 600),
                                        (0, "TITLE: Sync\n### Summary\n- fine", ""))
        self.assertEqual(result, ("Sync", "### Summary\n- fine"))
        self.assertEqual(calls, 2)
        self.assertTrue(json.loads(pm.HEALTH.read_text())["summary"]["ok"])

    def test_signed_out_is_not_tried_again(self):
        result, calls = self.run_claude((1, "", "Invalid API key · Please run /login"))
        self.assertIsNone(result)
        self.assertEqual(calls, 1)
        self.assertIn("/login", json.loads(pm.HEALTH.read_text())["summary"]["detail"])

    def test_an_answer_that_is_not_notes_is_refused(self):
        self.assertIsNone(pm.parse_summary("I can't help with that."))
        self.assertEqual(pm.parse_summary('TITLE: "Plan"\n\n### Summary'), ("Plan", "### Summary"))


class Config(Base):
    def test_broken_settings_file_is_named(self):
        (self.tmp / "config.json").write_text('{"summarize": false,}')
        with mock.patch.object(pm, "SUPPORT", self.tmp):
            with self.assertRaisesRegex(pm.ConfigError, "not valid JSON"):
                pm.load_config()
            (self.tmp / "config.json").write_text("[]")
            with self.assertRaisesRegex(pm.ConfigError, "JSON object"):
                pm.load_config()

    def test_pending_on_a_new_mac_says_so(self):
        with mock.patch.object(pm, "SUPPORT", self.tmp), mock.patch.object(pm, "RECORDINGS", self.tmp / "none"), \
                mock.patch("builtins.print") as said, self.assertRaises(SystemExit) as end:
            pm.main(["--pending"])
        self.assertEqual(end.exception.code, 0)
        said.assert_any_call("nothing to transcribe", flush=True)

    def test_not_a_recording_is_refused(self):
        with mock.patch.object(pm, "SUPPORT", self.tmp), self.assertRaises(SystemExit) as end:
            pm.main([str(self.tmp)])
        self.assertIn("no meta.json", str(end.exception.code))

    def test_check_lists_what_is_missing(self):
        config = {**self.config, "whisperModel": str(self.tmp / "none.bin"), "summarize": False}
        with mock.patch.object(pm, "find_whisper", return_value=None):
            results = pm.check(config)
        missing = [what for ok, what, _ in results if not ok]
        self.assertTrue(any("whisper-cli" in what for what in missing))
        self.assertTrue(any("none.bin (not downloaded)" in what for what in missing))
        self.assertFalse(any("Claude" in what for _, what, _ in results))

    def test_written_files_are_whole_or_absent(self):
        target = self.tmp / "a.md"
        pm.write_atomic(target, "one")
        pm.write_atomic(target, "two")
        self.assertEqual(target.read_text(), "two")
        self.assertEqual([p.name for p in self.tmp.glob(".a.md.*")], [])


if __name__ == "__main__":
    unittest.main()
