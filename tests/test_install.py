"""Installer integration checks use disposable host homes only."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

os.environ["APEC_NO_NOTIFY"] = "1"  # never show Mac notifications

SPEC = importlib.util.spec_from_file_location("apec_install", Path(__file__).resolve().parents[1] / "install.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def run_each(case, *checks):
    """Run each check as its own subTest, rebuilding the fixture before every check after the first."""
    for index, check in enumerate(checks):
        with case.subTest(check=check.__name__):
            if index:
                case.setUp()
            check()


class InstallationTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "host home"
        self.home.mkdir()
        # Installs go through <apec-home>/current; never the real ~/.apec.
        self.apec = Path(self.temp.name) / "apec home"
        (self.apec / "releases").mkdir(parents=True)
        (self.apec / "releases" / "fake").symlink_to(installer.SOURCE, target_is_directory=True)
        (self.apec / "current").symlink_to("releases/fake", target_is_directory=True)
        environment = patch.dict(os.environ, {"APEC_HOME": str(self.apec)})
        environment.start()
        self.addCleanup(environment.stop)

    def check_guidance_hosts_round_trip_preserves_rules_and_settings(self):
        for host in ("opencode", "portable"):
            with self.subTest(host=host):
                home = self.home / host
                home.mkdir()
                rules = home / "AGENTS.md"
                original = b"# User rules\n"
                rules.write_bytes(original)
                settings = home / "opencode.json"
                settings.write_bytes(b'{"custom": true}\n')
                installer.configure(home, "install", host)
                installed = rules.read_bytes()
                self.assertTrue(installed.startswith(original))
                self.assertEqual((home / "skills/apec").resolve(), installer.SOURCE)
                self.assertIn("hooks=unsupported", installer.configure(home, "status", host))
                installer.configure(home, "install", host)
                self.assertEqual(rules.read_bytes(), installed)
                self.assertEqual(sorted(p.name for p in home.iterdir()),
                                 ["AGENTS.md", "opencode.json", "skills"])
                installer.configure(home, "uninstall", host)
                self.assertEqual(rules.read_bytes(), original)
                self.assertEqual(settings.read_bytes(), b'{"custom": true}\n')
                self.assertFalse(os.path.lexists(home / "skills/apec"))

    def check_portable_cli_requires_explicit_destination(self):
        import contextlib
        import io
        from unittest.mock import patch
        with patch("sys.argv", ["install.py", "install", "--host", "portable"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    installer.main()
        self.assertEqual(error.exception.code, 2)

    def check_opencode_cli_uses_xdg_config_directory(self):
        import contextlib
        import io
        from unittest.mock import patch
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home)}):
            with patch("sys.argv", ["install.py", "install", "--host", "opencode"]):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(installer.main(), 0)
        self.assertTrue((self.home / "opencode/skills/apec/SKILL.md").is_file())
        self.assertTrue((self.home / "opencode/AGENTS.md").is_file())

    def check_preserves_rules_is_idempotent_and_removes_only_owned_content(self):
        original = "# Existing policy\r\nTürkçe kurallar".encode()
        agents = self.home / "CLAUDE.md"
        agents.write_bytes(original)
        installer.configure(self.home, "install")
        installed = agents.read_bytes()
        self.assertTrue(installed.startswith(original))
        self.assertEqual((self.home / "skills/apec").resolve(), installer.SOURCE)
        installer.configure(self.home, "install")
        self.assertEqual(agents.read_bytes(), installed)
        appended = b"\n# Later user edits\n"
        agents.write_bytes(installed + appended)
        installer.configure(self.home, "uninstall")
        self.assertEqual(agents.read_bytes(), original + appended)
        self.assertFalse((self.home / "skills/apec").exists())

    def check_conflicting_skill_is_untouched(self):
        conflict = self.home / "skills/apec"
        conflict.mkdir(parents=True)
        sentinel = conflict / "user.txt"
        sentinel.write_text("keep")
        with self.assertRaises(ValueError):
            installer.configure(self.home, "install")
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertFalse((self.home / "CLAUDE.md").exists())

    def check_modified_managed_instructions_are_not_deleted(self):
        installer.configure(self.home, "install")
        agents = self.home / "CLAUDE.md"
        edited = agents.read_bytes().replace(b"For software", b"For all software")
        agents.write_bytes(edited)
        with self.assertRaises(ValueError):
            installer.configure(self.home, "uninstall")
        self.assertEqual(agents.read_bytes(), edited)
        self.assertTrue((self.home / "skills/apec").is_symlink())

    def check_fresh_install_loads_entrypoint_and_the_guides(self):
        installer.configure(self.home, "install")
        skill = self.home / "skills/apec"
        self.assertIn("name: apec", (skill / "SKILL.md").read_text())
        for guide in ("engineering/workflow.md", "coding/workflow.md", "test.md", "security.md"):
            self.assertTrue((skill / "md" / "guides" / guide).is_file(), guide)
        self.assertIn("instructions=present", installer.configure(self.home, "status"))

    def check_claude_install_links_skill_and_agent_and_preserves_rules(self):
        original = "# Existing Claude rules\nTürkçe yanıt ver\n".encode()
        claude_md = self.home / "CLAUDE.md"
        claude_md.write_bytes(original)
        installer.configure(self.home, "install", "claude")
        installed = claude_md.read_bytes()
        self.assertTrue(installed.startswith(original))
        self.assertIn(b"apec skill", installed)
        self.assertEqual((self.home / "skills/apec").resolve(), installer.SOURCE)
        agent = self.home / "agents/apec-coding.md"
        self.assertIn("name: apec-coding", agent.read_text())
        self.assertFalse((self.home / "AGENTS.md").exists())
        self.assertIn("host=claude, skill=linked, instructions=present",
                      installer.configure(self.home, "status", "claude"))
        installer.configure(self.home, "install", "claude")
        self.assertEqual(claude_md.read_bytes(), installed)
        installer.configure(self.home, "uninstall", "claude")
        self.assertEqual(claude_md.read_bytes(), original)
        self.assertFalse(os.path.lexists(agent))
        self.assertFalse(os.path.lexists(self.home / "skills/apec"))

    def check_claude_conflicting_agent_blocks_install_before_mutation(self):
        agent = self.home / "agents/apec-coding.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("user agent")
        with self.assertRaises(ValueError):
            installer.configure(self.home, "install", "claude")
        self.assertEqual(agent.read_text(), "user agent")
        self.assertFalse((self.home / "skills").exists())
        self.assertFalse((self.home / "CLAUDE.md").exists())

    def check_claude_hooks_merge_with_user_settings_and_uninstall_cleanly(self):
        import json
        settings = self.home / "settings.json"
        user = {"enabledPlugins": {"x@y": True},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
        settings.write_text(json.dumps(user))
        installer.configure(self.home, "install", "claude")
        installed = json.loads(settings.read_text())
        self.assertEqual(installed["enabledPlugins"], user["enabledPlugins"])
        self.assertEqual(installed["hooks"]["Stop"][0], user["hooks"]["Stop"][0])
        for event in ("UserPromptSubmit", "Stop", "SubagentStop", "PreToolUse", "PostToolUse", "Notification"):
            self.assertTrue(any("apec_verify_hook.py" in hook["command"]
                                for group in installed["hooks"][event] for hook in group["hooks"]))
        self.assertIn("hooks=present", installer.configure(self.home, "status", "claude"))
        before = settings.read_text()
        installer.configure(self.home, "install", "claude")
        self.assertEqual(settings.read_text(), before)
        installer.configure(self.home, "uninstall", "claude")
        self.assertEqual(json.loads(settings.read_text()), user)

    def check_claude_install_links_only_the_skill_and_all_seven_agents(self):
        installer.configure(self.home, "install", "claude")
        self.assertEqual(sorted(path.name for path in (self.home / "skills").iterdir()), ["apec"])
        self.assertEqual(sorted(path.name for path in (self.home / "agents").iterdir()),
                         ["apec-brain.md", "apec-coding.md", "apec-plan.md", "apec-reviewer.md",
                          "apec-test.md", "apec-traffic-lights.md", "apec-zone.md"])
        for link in (self.home / "agents").iterdir():
            self.assertTrue(link.resolve().is_file(), link)

    def check_claude_invalid_settings_block_install_before_mutation(self):
        (self.home / "settings.json").write_text("{broken")
        with self.assertRaises(ValueError):
            installer.configure(self.home, "install", "claude")
        self.assertEqual((self.home / "settings.json").read_text(), "{broken")
        self.assertFalse((self.home / "skills").exists())

    def check_install_refuses_without_a_release_and_writes_nothing(self):
        (self.apec / "current").unlink()
        with self.assertRaisesRegex(ValueError, "install.py release"):
            installer.configure(self.home, "install", "claude")
        self.assertEqual(list(self.home.iterdir()), [])

    def check_hooks_and_links_go_through_current_with_spaces_in_every_path(self):
        import json
        import shlex
        installer.configure(self.home, "install", "claude")
        commands = [hook["command"] for groups in json.loads((self.home / "settings.json").read_text())["hooks"].values()
                    for group in groups for hook in group["hooks"]]
        self.assertEqual(len(commands), 7)
        for command in commands:
            words = shlex.split(command)
            self.assertEqual(words[1], str(self.apec / "current" / installer.HOOK_REL))
            self.assertNotIn(str(installer.HOOK_SCRIPT), command)
        self.assertEqual(os.readlink(self.home / "skills/apec"), str(self.apec / "current"))
        self.assertEqual(os.readlink(self.home / "agents/apec-coding.md"),
                         str(self.apec / "current/md/agents/apec-coding.md"))
        self.assertIn(", release=", installer.configure(self.home, "status", "claude"))

    def check_old_checkout_hooks_and_links_are_replaced_and_user_hooks_stay(self):
        import json
        user = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
        old_hooks = {"UserPromptSubmit": [{"hooks": [{"type": "command", "timeout": 60, "command":
                     f"python3 {installer.HOOK_SCRIPT} baseline claude"}]}],
                     "Stop": user["hooks"]["Stop"] + [{"hooks": [{"type": "command", "timeout": 900, "command":
                     f"python3 {installer.HOOK_SCRIPT} stop claude"}]}]}
        (self.home / "settings.json").write_text(json.dumps({"hooks": old_hooks}))
        (self.home / "skills").mkdir()
        (self.home / "skills/apec").symlink_to(installer.SOURCE, target_is_directory=True)
        (self.home / "agents").mkdir()
        (self.home / "agents/apec-coding.md").symlink_to(installer.AGENTS / "apec-coding.md")
        self.assertIn("hooks=stale", installer.configure(self.home, "status", "claude"))
        installer.configure(self.home, "install", "claude")
        hooks = json.loads((self.home / "settings.json").read_text())["hooks"]
        everything = json.dumps(hooks)
        self.assertNotIn(str(installer.HOOK_SCRIPT), everything)
        self.assertEqual(everything.count("apec_verify_hook.py"), 7)  # replaced, not duplicated
        self.assertEqual(hooks["Stop"][0], user["hooks"]["Stop"][0])
        self.assertEqual(os.readlink(self.home / "skills/apec"), str(self.apec / "current"))
        self.assertEqual(os.readlink(self.home / "agents/apec-coding.md"),
                         str(self.apec / "current/md/agents/apec-coding.md"))
        self.assertIn("hooks=present", installer.configure(self.home, "status", "claude"))

    def check_hosts_use_distinct_blocks(self):
        installer.configure(self.home, "install", "opencode")
        with self.assertRaises(ValueError):
            installer.split_owned((self.home / "AGENTS.md").read_bytes(), "claude")

    def check_codex_host_is_rejected(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, str(installer.SOURCE / "install.py"), "status", "--host", "codex"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_guidance_hosts_and_cli(self):
        run_each(self, self.check_guidance_hosts_round_trip_preserves_rules_and_settings,
                 self.check_hosts_use_distinct_blocks,
                 self.check_portable_cli_requires_explicit_destination,
                 self.check_opencode_cli_uses_xdg_config_directory,
                 self.check_codex_host_is_rejected)

    def test_install_round_trips(self):
        run_each(self, self.check_preserves_rules_is_idempotent_and_removes_only_owned_content,
                 self.check_fresh_install_loads_entrypoint_and_the_guides,
                 self.check_claude_install_links_skill_and_agent_and_preserves_rules,
                 self.check_claude_install_links_only_the_skill_and_all_seven_agents)

    def test_claude_hooks(self):
        run_each(self, self.check_claude_hooks_merge_with_user_settings_and_uninstall_cleanly,
                 self.check_hooks_and_links_go_through_current_with_spaces_in_every_path,
                 self.check_old_checkout_hooks_and_links_are_replaced_and_user_hooks_stay)

    def test_install_refusals_change_nothing(self):
        run_each(self, self.check_conflicting_skill_is_untouched,
                 self.check_modified_managed_instructions_are_not_deleted,
                 self.check_claude_conflicting_agent_blocks_install_before_mutation,
                 self.check_claude_invalid_settings_block_install_before_mutation,
                 self.check_install_refuses_without_a_release_and_writes_nothing)

    def test_update_without_a_clone_records_no_source_and_exits_zero(self):
        import json
        import subprocess
        import sys
        done = subprocess.run([sys.executable, str(installer.SOURCE / "install.py"), "update",
                               "--apec-home", str(self.apec)], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads((self.apec / "update.json").read_text())["result"], "no-source")
        self.assertIn("update=no-source", installer.configure(self.home, "status", "claude"))

    def test_update_when_origin_matches_current_does_not_release(self):
        import json
        import subprocess
        origin = Path(self.temp.name) / "origin"
        origin.mkdir()
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run([*git, "-C", str(origin), *args], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.apec / "source")], check=True)
        tip = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=True).stdout.strip()
        (self.apec / "releases" / "fake").unlink()
        (self.apec / "releases" / "fake").mkdir()
        (self.apec / "releases" / "fake" / "SKILL.md").write_text("x")
        (self.apec / "releases" / "fake" / installer.RELEASE_MARKER).write_text(json.dumps({"commit": tip}))
        result = installer.update(self.apec, force=True, check_command=["false"], out=lambda *a, **k: None)
        self.assertEqual(result, "up-to-date")
        self.assertEqual(json.loads((self.apec / "update.json").read_text())["result"], "up-to-date")
        self.assertEqual((self.apec / "current").resolve().name, "fake")

    def test_doctor_reports_problems_on_an_empty_install(self):
        import contextlib
        import io
        empty = Path(self.temp.name) / "empty apec"
        lines = io.StringIO()
        with contextlib.redirect_stdout(lines):
            code = installer.doctor(self.home, "claude", empty)
        self.assertEqual(code, 1)
        self.assertIn("problem: release passed its checks", lines.getvalue())
        self.assertIn("problem: hooks registered", lines.getvalue())
        self.assertRegex(lines.getvalue(), r"APEC doctor: \d+ problem")

    def test_doctor_static_checks_pass_after_install(self):
        import json
        from unittest.mock import patch
        release = self.apec / "releases" / "fake"
        release.unlink()
        release.mkdir()
        (release / "SKILL.md").write_text("x")
        (release / installer.RELEASE_MARKER).write_text(json.dumps({"commit": "fake", "checks": "passed"}))
        installer.configure(self.home, "install", "claude")
        lines = []
        with patch.object(installer, "_smoke", return_value=[]):
            code = installer.doctor(self.home, "claude", self.apec, out=lines.append)
        self.assertEqual(code, 0, lines)
        self.assertEqual(lines[-1], "APEC doctor: OK")

    def test_doctor_reports_a_problem_when_github_main_differs(self):
        import json
        import subprocess
        from unittest.mock import patch
        origin = Path(self.temp.name) / "origin"
        origin.mkdir()
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(origin)]
        subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        source = self.apec / installer.SOURCE_DIR
        subprocess.run(["git", "clone", "-q", str(origin), str(source)], check=True)
        release = self.apec / "releases" / "fake"
        release.unlink()
        release.mkdir()
        (release / "SKILL.md").write_text("x")
        (release / installer.RELEASE_MARKER).write_text(json.dumps({"commit": "0" * 40, "checks": "passed"}))
        installer.configure(self.home, "install", "claude")
        lines = []
        with patch.object(installer, "_smoke", return_value=[]):
            code = installer.doctor(self.home, "claude", self.apec, out=lines.append)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any(line.startswith("problem: GitHub main") and "in use 000000000000" in line
                            for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
