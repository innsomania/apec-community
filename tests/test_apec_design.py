"""The design library sync tool, against local bare remotes (no network)."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controls"))
import apec_design


def git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class DesignLibraryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.home = root / "Apec Design"
        self.work = root / "work"
        bare = root / "remote.git"
        git(root, "init", "--bare", "-b", "main", str(bare))
        git(root, "init", "-b", "main", str(self.work))
        git(self.work, "remote", "add", "origin", bare.as_uri())
        self.push("one")
        self.repos = {"lib": bare.as_uri()}
        self.gone = {"lib": (root / "gone.git").as_uri()}

    def push(self, text: str) -> str:
        (self.work / "file.txt").write_text(text, encoding="utf-8")
        git(self.work, "add", "file.txt")
        git(self.work, "commit", "-m", text)
        git(self.work, "push", "origin", "main")
        return git(self.work, "rev-parse", "HEAD")

    def run_command(self, command: Callable[[Path, dict[str, str]], int],
                    repos: dict[str, str]) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = command(self.home, repos)
        return code, out.getvalue()

    def test_sync_clones_then_updates_then_is_current(self) -> None:
        code, out = self.run_command(apec_design.sync, self.repos)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^lib: cloned \(\d{4}-\d{2}-\d{2}\)")
        code, out = self.run_command(apec_design.status, self.repos)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^lib: \d{4}-\d{2}-\d{2} \(\d+ days old\)")

        head = self.push("two")
        code, out = self.run_command(apec_design.sync, self.repos)
        self.assertEqual(code, 0)
        self.assertIn("lib: updated", out)
        self.assertEqual(git(self.home / "lib", "rev-parse", "HEAD"), head)

        code, out = self.run_command(apec_design.sync, self.repos)
        self.assertEqual(code, 0)
        self.assertIn("lib: current", out)

    def test_unreachable_remote_keeps_the_local_copy(self) -> None:
        self.run_command(apec_design.sync, self.repos)
        git(self.home / "lib", "remote", "set-url", "origin", self.gone["lib"])
        code, out = self.run_command(apec_design.sync, self.gone)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^lib: offline, local copy from \d{4}-\d{2}-\d{2} \(\d+ days old\)")
        self.assertEqual((self.home / "lib" / "file.txt").read_text(encoding="utf-8"), "one")

    def test_unreachable_remote_without_a_copy_is_missing(self) -> None:
        code, out = self.run_command(apec_design.sync, self.gone)
        self.assertEqual((code, out.strip()), (1, "lib: missing (offline)"))
        code, out = self.run_command(apec_design.status, self.gone)
        self.assertEqual((code, out.strip()), (1, "lib: missing"))


if __name__ == "__main__":
    unittest.main()
