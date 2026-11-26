"""MVP readiness checks. All mutations are confined to temporary directories."""

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("apec_readiness_install", ROOT / "install.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def exact_case(path):
    """True when every component matches the name on disk; macOS resolves a wrong case, Linux does not."""
    current = ROOT
    for part in path.relative_to(ROOT).parts:
        if part not in os.listdir(current):
            return False
        current = current / part
    return True


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="apec readiness ")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "Claude Home"
        # Installs go through <apec-home>/current; a stand-in release, never the real ~/.apec.
        apec = self.base / "APEC Home"
        (apec / "releases").mkdir(parents=True)
        (apec / "releases" / "fake").symlink_to(ROOT, target_is_directory=True)
        (apec / "current").symlink_to("releases/fake", target_is_directory=True)
        environment = patch.dict(os.environ, {"APEC_HOME": str(apec)})
        environment.start()
        self.addCleanup(environment.stop)

    def cli(self, action, *args, home=None):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home or self.home),
                   PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, str(ROOT / "install.py"), action, *args],
                              env=env, capture_output=True, text=True, timeout=10)

    def check_cli_round_trip_with_spaces_and_custom_home(self):
        for action in ("install", "status", "uninstall", "uninstall"):
            result = self.cli(action)
            self.assertEqual(result.returncode, 0, result.stderr)
            if action == "status":
                self.assertIn("skill=linked, instructions=present", result.stdout)
        self.assertFalse((self.home / "skills/apec").exists())

    def check_explicit_home_takes_precedence_over_environment(self):
        explicit = self.base / "Explicit Home"
        result = self.cli("install", "--claude-home", str(explicit))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((explicit / "skills/apec/SKILL.md").is_file())
        self.assertFalse(self.home.exists())

    def check_status_does_not_create_files(self):
        result = self.cli("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skill=missing, instructions=missing", result.stdout)
        self.assertFalse(self.home.exists())

    def check_cli_conflict_returns_failure_without_mutation(self):
        conflict = self.home / "skills/apec"
        conflict.mkdir(parents=True)
        result = self.cli("install")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not owned", result.stderr)
        self.assertFalse((self.home / "CLAUDE.md").exists())

    def check_agents_symlink_preserves_external_file(self):
        self.home.mkdir()
        external = self.base / "shared-policy.md"
        external.write_bytes(b"user-owned rules")
        (self.home / "CLAUDE.md").symlink_to(external)
        with self.assertRaises(ValueError):
            installer.configure(self.home, "install")
        self.assertEqual(external.read_bytes(), b"user-owned rules")
        self.assertFalse((self.home / "skills").exists())

    def check_broken_foreign_skill_link_is_preserved(self):
        link = self.home / "skills/apec"
        link.parent.mkdir(parents=True)
        target = self.base / "missing-other-checkout"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            installer.configure(self.home, "install")
        self.assertEqual(link.readlink(), target)
        self.assertFalse((self.home / "CLAUDE.md").exists())

    def check_duplicate_or_incomplete_marker_is_preserved(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        for data in (installer.block() * 2, installer.START, installer.END):
            with self.subTest(data=data):
                agents.write_bytes(data)
                with self.assertRaises(ValueError):
                    installer.configure(self.home, "install")
                self.assertEqual(agents.read_bytes(), data)
                self.assertFalse((self.home / "skills").exists())

    def check_missing_owned_link_can_be_recreated_without_duplicate_rules(self):
        installer.configure(self.home, "install")
        agents = self.home / "CLAUDE.md"
        original = agents.read_bytes()
        (self.home / "skills/apec").unlink()
        installer.configure(self.home, "install")
        self.assertEqual(agents.read_bytes(), original)
        self.assertTrue((self.home / "skills/apec/SKILL.md").is_file())

    def check_all_local_markdown_references_resolve_within_package(self):
        """APEC's own documentation only.

        `.claude/` is tooling state rather than package content, and it holds this checkout's
        worktrees, each a full copy of the package. Virtual environments and caches are not ours.
        """
        checked = 0
        for document in ROOT.rglob("*.md"):
            parts = document.relative_to(ROOT).parts
            if {".claude", ".venv", ".pytest_cache", ".mypy_cache", ".ruff_cache", "artifacts"} & set(parts):
                continue
            for target in re.findall(r"\]\(([^)]+)\)", document.read_text()):
                if "://" in target or target.startswith("#"):
                    continue
                resolved = (document.parent / target.split("#")[0]).resolve()
                self.assertTrue(resolved.is_relative_to(ROOT), str(resolved))
                self.assertTrue(resolved.is_file() and exact_case(resolved), f"{document}: {target}")
                checked += 1
        self.assertGreater(checked, 0)

    def partial_write(self, path, mode):
        """Inject a write failure after real partial output in the temp home."""
        original_open = Path.open
        original_fdopen = os.fdopen

        class InterruptedWriter:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def fileno(self):
                return self.stream.fileno()

            def write(self, data):
                self.stream.write(data[:len(data) // 2])
                self.stream.flush()
                raise OSError("simulated interrupted write")

            def __exit__(self, *exc):
                self.stream.close()

        def replacement(candidate, *args, **kwargs):
            requested_mode = args[0] if args else kwargs.get("mode", "r")
            if candidate == path and requested_mode == mode:
                return InterruptedWriter(original_open(candidate, *args, **kwargs))
            return original_open(candidate, *args, **kwargs)

        def fd_replacement(descriptor, *args, **kwargs):
            return InterruptedWriter(original_fdopen(descriptor, *args, **kwargs))

        stack = ExitStack()
        stack.enter_context(patch.object(Path, "open", replacement))
        stack.enter_context(patch.object(os, "fdopen", fd_replacement))
        return stack

    def check_interrupted_install_preserves_original_policy(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        original = b"# User policy\nPreserve all of this.\n"
        agents.write_bytes(original)
        with self.partial_write(agents, "ab"):
            with self.assertRaises(OSError):
                installer.configure(self.home, "install")
        self.assertEqual(agents.read_bytes(), original,
                         "A failed install must not leave a partial managed block")
        self.assertFalse((self.home / "skills/apec").exists())
        self.assertEqual(list(self.home.glob(".apec-*")), [])

    def check_interrupted_uninstall_preserves_original_policy(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        original = b"# User policy\nRule one.\nRule two must survive.\n"
        agents.write_bytes(original)
        installer.configure(self.home, "install")
        installed = agents.read_bytes()
        with self.partial_write(agents, "wb"):
            with self.assertRaises(OSError):
                installer.configure(self.home, "uninstall")
        self.assertEqual(agents.read_bytes(), installed,
                         "A failed uninstall must not truncate user instructions")
        self.assertTrue((self.home / "skills/apec").is_symlink())
        self.assertEqual(list(self.home.glob(".apec-*")), [])

    def check_publish_failure_preserves_policy_and_cleans_temporary_file(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        agents.write_bytes(b"original policy")
        with patch.object(installer.os, "replace", side_effect=OSError("simulated publish failure")):
            with self.assertRaises(OSError):
                installer.configure(self.home, "install")
        self.assertEqual(agents.read_bytes(), b"original policy")
        self.assertEqual(list(self.home.glob(".apec-*")), [])
        self.assertFalse((self.home / "skills/apec").exists())

    def check_sync_failure_preserves_policy(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        agents.write_bytes(b"original policy")
        with patch.object(installer.os, "fsync", side_effect=OSError("simulated sync failure")):
            with self.assertRaises(OSError):
                installer.configure(self.home, "install")
        self.assertEqual(agents.read_bytes(), b"original policy")
        self.assertEqual(list(self.home.glob(".apec-*")), [])

    def check_original_permissions_survive_install_and_uninstall(self):
        self.home.mkdir()
        agents = self.home / "CLAUDE.md"
        agents.write_bytes(b"original policy")
        agents.chmod(0o640)
        for action in ("install", "uninstall"):
            installer.configure(self.home, action)
            self.assertEqual(agents.stat().st_mode & 0o777, 0o640)

    def run_each(self, *checks):
        """Run each check as its own subtest, on a fresh setUp."""
        for index, check in enumerate(checks):
            if index:
                self.setUp()
            with self.subTest(check=check.__name__):
                check()

    def test_cli_round_trip_and_explicit_home(self):
        self.run_each(
            self.check_cli_round_trip_with_spaces_and_custom_home,
            self.check_explicit_home_takes_precedence_over_environment,
        )

    def test_cli_status_and_conflict_do_not_mutate(self):
        self.run_each(
            self.check_status_does_not_create_files,
            self.check_cli_conflict_returns_failure_without_mutation,
        )

    def test_foreign_files_and_markers_are_preserved(self):
        self.run_each(
            self.check_agents_symlink_preserves_external_file,
            self.check_broken_foreign_skill_link_is_preserved,
            self.check_duplicate_or_incomplete_marker_is_preserved,
        )

    def test_all_local_markdown_references_resolve_within_package(self):
        self.run_each(
            self.check_all_local_markdown_references_resolve_within_package,
        )

    def test_interrupted_install_and_uninstall_preserve_original_policy(self):
        self.run_each(
            self.check_interrupted_install_preserves_original_policy,
            self.check_interrupted_uninstall_preserves_original_policy,
        )

    def test_publish_and_sync_failures_preserve_policy(self):
        self.run_each(
            self.check_publish_failure_preserves_policy_and_cleans_temporary_file,
            self.check_sync_failure_preserves_policy,
        )

    def test_reinstall_and_permissions_keep_user_state(self):
        self.run_each(
            self.check_missing_owned_link_can_be_recreated_without_duplicate_rules,
            self.check_original_permissions_survive_install_and_uninstall,
        )


if __name__ == "__main__":
    unittest.main()
