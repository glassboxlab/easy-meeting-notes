"""The install scripts and the repository itself. Nothing here installs anything."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parent.parent
SCRIPTS = ["setup.sh", "install.sh", "install_dashboard.sh", "uninstall.sh"]


def untouched(home):
    """Nothing of ours was written (Apple's python3 may still cache bytecode in Library/Caches)."""
    return not any((Path(home) / part).exists() for part in (
        "Applications", "Library/LaunchAgents", "Library/Application Support/MeetingTranscriber", "Documents"))


def run(*command, home=None, **env):
    environment = {**os.environ, **env, **({"HOME": str(home)} if home else {})}
    return subprocess.run(command, cwd=CODE, capture_output=True, text=True, env=environment, timeout=120)


@unittest.skipUnless(Path("/bin/zsh").exists(), "the scripts are zsh")
class Scripts(unittest.TestCase):
    def test_scripts_parse_and_are_executable(self):
        for name in SCRIPTS:
            self.assertEqual(run("zsh", "-n", name).returncode, 0, name)
            self.assertTrue(os.access(CODE / name, os.X_OK), f"{name} is not executable")

    def test_setup_help_and_unknown_options(self):
        result = run("./setup.sh", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--check", result.stdout)
        result = run("./setup.sh", "--frobnicate")
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown option", result.stderr)

    def test_dashboard_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            result = run("./install_dashboard.sh", home=home, DRY_RUN="1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("would write", result.stdout)
            self.assertTrue(untouched(home))

    def test_check_on_an_empty_account_lists_the_models(self):
        with tempfile.TemporaryDirectory() as home:
            result = run("./setup.sh", "--check", home=home)
            self.assertIn("model ggml-large-v3-turbo.bin (not downloaded)", result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(untouched(home))


class Repository(unittest.TestCase):
    def tracked(self):
        listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=CODE,
                                capture_output=True, text=True)
        names = listed.stdout.split() if listed.returncode == 0 else []
        # The code only: a working copy may also hold notes of its own, which are not shipped.
        shipped = ("app/", "demo/", "tests/", "docs/", ".github/")
        return [CODE / n for n in names if (CODE / n).is_file() and not n.endswith((".png", ".gif"))
                and ("/" not in n or n.startswith(shipped))]

    def test_no_home_folders_or_addresses_in_the_code(self):
        # A home folder path, or an email address (other than GitHub's no-reply ones).
        home = re.compile(r"/(?:Users|home)/[a-z]|[\w.+-]+@(?!users\.noreply)[\w-]+\.[a-z]{2,}", re.IGNORECASE)
        for path in self.tracked():
            for number, line in enumerate(path.read_text(errors="replace").split("\n"), 1):
                self.assertIsNone(home.search(line), f"{path.name}:{number}: {line.strip()}")

    def test_demo_meetings_have_notes_actions_and_transcripts(self):
        meetings = sorted((CODE / "demo").glob("*.md"))
        self.assertGreaterEqual(len(meetings), 4)
        for path in meetings:
            text = path.read_text()
            self.assertTrue(text.startswith("---\ndate: " + path.name[:10]), path.name)
            self.assertIn("**[00:00:", text)


if __name__ == "__main__":
    unittest.main()
