"""Release line checks: projects run fixed, checked releases, never the development checkout.

Everything happens in temporary folders (with spaces in their names); the real ~/.apec and ~/.claude are never touched. Most tests use a tiny git repository and a fake check command so they
stay fast and cannot recurse into the full check run; one test runs the real checks end to end.
"""

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Never touch the real ~/.apec/heavy.lock.
os.environ["APEC_HEAVY_LOCK"] = os.path.join(tempfile.mkdtemp(prefix="apec-test-lock-"), "heavy.lock")

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("apec_install", ROOT / "install.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
PASS = [sys.executable, "-c", "raise SystemExit(0)"]
FAIL = [sys.executable, "-c", "print('boom: a check failed'); raise SystemExit(1)"]
HOOK = "controls/claude-code/hooks/apec_verify_hook.py"
HOOK_TEXT = ("import pathlib\nprint('release', (pathlib.Path(__file__).resolve().parents[3] / 'VERSION')"
             ".read_text().strip())\n")


def run_each(case, *checks):
    """Run each check as its own subTest, rebuilding the fixture before every check after the first."""
    for index, check in enumerate(checks):
        with case.subTest(check=check.__name__):
            if index:
                case.setUp()
            check()


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV})
    if done.returncode != 0:
        raise AssertionError(f"git {args}: {done.stderr}")
    return done.stdout.strip()


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.repo = base / "dev checkout"
        self.apec = base / "apec home"
        self.claude = base / "claude home"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "controls/claude-code/hooks").mkdir(parents=True)
        (self.repo / "md/agents").mkdir(parents=True)
        (self.repo / "SKILL.md").write_text("---\nname: apec\n---\n")
        for name in ("apec-brain.md", "apec-plan.md", "apec-zone.md", "apec-traffic-lights.md",
                     "apec-test.md", "apec-coding.md", "apec-reviewer.md"):
            (self.repo / "md/agents" / name).write_text(f"name: {name}\n")
        (self.repo / HOOK).write_text(HOOK_TEXT)
        self.commit("1")

    def commit(self, version):
        (self.repo / "VERSION").write_text(version + "\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", f"v{version}")
        return git(self.repo, "rev-parse", "HEAD")

    def release(self, check=PASS, **options):
        messages = []

        def out(text, file=None):
            messages.append(str(text))
        code = installer.release(self.apec, check_command=check, source=self.repo, out=out, **{"run_checks": True, **options})
        return code, "\n".join(messages)

    def current(self):
        return (self.apec / "current").resolve().name

    def releases(self):
        return sorted(p.name for p in (self.apec / "releases").iterdir())

    def run_hook(self):
        settings = json.loads((self.claude / "settings.json").read_text())
        command = next(hook["command"] for group in settings["hooks"]["Stop"] for hook in group["hooks"]
                       if "apec_verify_hook.py" in hook["command"])
        done = subprocess.run(shlex.split(command), capture_output=True, text=True, input="{}")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def check_release_exports_head_only_and_publishes_it_as_current(self):
        head = self.commit("2")
        (self.repo / "VERSION").write_text("dirty\n")  # tracked file edited but not committed
        (self.repo / "untracked.txt").write_text("never released")
        code, text = self.release()
        self.assertEqual(code, 0, text)
        self.assertIn("not in this release", text)
        self.assertEqual(self.current(), head)
        release = self.apec / "releases" / head
        self.assertEqual((release / "VERSION").read_text(), "2\n")
        self.assertFalse((release / "untracked.txt").exists())
        self.assertFalse((release / ".git").exists())
        self.assertEqual(json.loads((release / installer.RELEASE_MARKER).read_text())["commit"], head)
        self.assertTrue((self.apec / "current").is_symlink())
        self.assertEqual([p.name for p in self.apec.iterdir() if p.name.startswith(".current")], [])

    def check_failed_checks_leave_current_unchanged_and_remove_the_new_release(self):
        first = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.release()[0], 0)
        self.commit("2")
        code, text = self.release(FAIL)
        self.assertEqual(code, 1)
        self.assertIn("boom: a check failed", text)
        self.assertIn("failed its checks", text)
        self.assertEqual(self.current(), first)
        self.assertEqual(self.releases(), [first])
        self.assertEqual(self.release(PASS)[0], 0)  # the same commit can be released once it passes

    def check_a_first_release_that_fails_creates_no_current(self):
        self.assertEqual(self.release(FAIL)[0], 1)
        self.assertFalse(os.path.lexists(self.apec / "current"))
        self.assertEqual(self.releases(), [])

    def check_checks_run_on_a_copy_so_the_release_stays_pristine(self):
        marker = [sys.executable, "-c", "open('check-ran-here.txt', 'w').write('x')"]
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.release(marker)[0], 0)
        self.assertFalse((self.apec / "releases" / head / "check-ran-here.txt").exists())
        self.assertFalse((self.repo / "check-ran-here.txt").exists())

    def test_release_publishes_the_exported_head(self):
        run_each(self, self.check_release_exports_head_only_and_publishes_it_as_current,
                 self.check_checks_run_on_a_copy_so_the_release_stays_pristine,
                 self.check_export_helper_ignores_the_working_tree,
                 self.check_status_reports_the_release_commit)

    def test_release_replaces_the_previous_release(self):
        run_each(self, self.check_a_second_release_leaves_one_release_folder_and_no_previous_link,
                 self.check_a_release_removes_a_previous_link_left_by_an_older_install,
                 self.check_releasing_the_current_commit_again_removes_a_stale_previous_link,
                 self.check_releasing_the_same_commit_again_reuses_it_without_running_checks)

    def test_failed_checks_never_publish(self):
        run_each(self, self.check_failed_checks_leave_current_unchanged_and_remove_the_new_release,
                 self.check_a_first_release_that_fails_creates_no_current)

    def test_release_refuses_wrong_branch_non_git_and_rollback(self):
        run_each(self, self.check_release_requires_the_tip_of_main_unless_allowed,
                 self.check_a_checkout_that_is_not_a_git_repository_is_refused,
                 self.check_the_rollback_action_is_rejected_by_the_command_line)

    def test_default_checks_are_the_full_check_runner_with_the_chosen_python(self):
        from unittest.mock import patch
        seen = {}

        def fake_run(command, **options):
            if command[0] != "/chosen/python":
                return _real_run(command, **options)
            seen.update(command=command, cwd=options["cwd"], env=options["env"])
            return subprocess.CompletedProcess(command, 0, "", "")
        with patch.object(installer.subprocess, "run", side_effect=fake_run):
            code = installer.release(self.apec, python="/chosen/python", source=self.repo,
                                     out=lambda *a, **k: None, run_checks=True)
        self.assertEqual(code, 0)
        self.assertEqual(seen["command"], ["/chosen/python", "tests/run_all_checks.py"])
        self.assertEqual(seen["env"]["APEC_RELEASE_CHECKS"], "1")
        self.assertNotEqual(Path(seen["cwd"]).resolve(), self.repo.resolve())

    def check_release_requires_the_tip_of_main_unless_allowed(self):
        git(self.repo, "checkout", "-q", "-b", "topic")
        self.commit("2")
        code, text = self.release()
        self.assertEqual(code, 1)
        self.assertIn("not the tip of main", text)
        self.assertFalse(self.apec.exists() and (self.apec / "releases").exists())
        code, text = self.release(allow_branch=True)
        self.assertEqual(code, 0, text)

    def check_a_checkout_that_is_not_a_git_repository_is_refused(self):
        plain = Path(self.temp.name) / "plain"
        plain.mkdir()
        messages = []
        code = installer.release(self.apec, check_command=PASS, source=plain,
                                 out=lambda text, file=None: messages.append(text))
        self.assertEqual(code, 1)
        self.assertIn("not a git checkout", messages[0])

    def check_releasing_the_same_commit_again_reuses_it_without_running_checks(self):
        self.assertEqual(self.release()[0], 0)
        code, text = self.release(FAIL)
        self.assertEqual(code, 0, text)
        self.assertIn("already passed", text)

    def check_a_second_release_leaves_one_release_folder_and_no_previous_link(self):
        first = git(self.repo, "rev-parse", "HEAD")
        self.release()
        self.assertEqual(self.releases(), [first])
        second = self.commit("2")
        code, text = self.release()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.current(), second)
        self.assertEqual(self.releases(), [second])
        self.assertFalse(os.path.lexists(self.apec / "previous"))
        self.assertIn(first, text)

    def check_a_release_removes_a_previous_link_left_by_an_older_install(self):
        first = git(self.repo, "rev-parse", "HEAD")
        self.release()
        second = self.commit("2")
        installer._point(self.apec / "previous", f"releases/{first}")
        self.assertEqual(self.release()[0], 0)
        self.assertFalse(os.path.lexists(self.apec / "previous"))
        self.assertEqual(self.releases(), [second])

    def check_releasing_the_current_commit_again_removes_a_stale_previous_link(self):
        first = git(self.repo, "rev-parse", "HEAD")
        self.release()
        installer._point(self.apec / "previous", f"releases/{first}")
        self.assertEqual(self.release()[0], 0)
        self.assertFalse(os.path.lexists(self.apec / "previous"))
        self.assertEqual(self.releases(), [first])

    def check_the_rollback_action_is_rejected_by_the_command_line(self):
        done = subprocess.run([sys.executable, str(ROOT / "install.py"), "rollback", "--apec-home",
                               str(self.apec)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("invalid choice: 'rollback'", done.stderr)
        self.assertFalse(hasattr(installer, "rollback"))
        self.assertFalse(self.apec.exists())

    def test_hooks_do_not_change_when_the_development_checkout_changes_branch(self):
        self.release()
        (self.claude).mkdir()
        (self.claude / "settings.json").write_text(json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
        installer.configure(self.claude, "install", "claude", self.apec)
        settings = json.loads((self.claude / "settings.json").read_text())
        self.assertEqual(settings["hooks"]["Stop"][0]["hooks"][0]["command"], "echo mine")
        before = self.run_hook()
        self.assertIn("release 1", before)
        # Work in progress on another branch, then a checkout back and forth.
        git(self.repo, "checkout", "-q", "-b", "wip")
        (self.repo / HOOK).write_text("print('DEV CHECKOUT RULES')\n")
        self.commit("2")
        (self.repo / HOOK).write_text("print('HALF FINISHED')\n")  # not even committed
        self.assertEqual(self.run_hook(), before)
        # A new release moves every project at the next invocation, with no reinstall.
        (self.repo / HOOK).write_text(HOOK_TEXT)
        self.commit("3")
        self.assertEqual(self.release(allow_branch=True)[0], 0)
        self.assertIn("release 3", self.run_hook())

    def check_status_reports_the_release_commit(self):
        head = git(self.repo, "rev-parse", "HEAD")
        self.claude.mkdir()
        self.assertIn("release=none", installer.configure(self.claude, "status", "claude", self.apec))
        self.release()
        self.assertIn(f"release={head}", installer.configure(self.claude, "status", "claude", self.apec))

    def check_export_helper_ignores_the_working_tree(self):
        (self.repo / "VERSION").write_text("changed\n")
        target = Path(self.temp.name) / "out dir"
        installer.export_head(self.repo, target)
        self.assertEqual((target / "VERSION").read_text(), "1\n")


_real_run = subprocess.run


class EndToEnd(unittest.TestCase):
    """The real path: CLI release, install, hook, branch switch, hook, second release.

    The checks are a stand-in (a fake tools Python that records its arguments); the real checks run at
    every actual `install.py release --check`, so this test does not run the whole suite a second time.
    """

    def test_release_install_hook_branch_switch_hook_second_release(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo, apec, claude = base / "dev checkout", base / "apec home", base / "claude home"
            listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others",
                                     "--exclude-standard", "-z"], capture_output=True)
            if listed.returncode == 0:
                names = list(filter(None, listed.stdout.decode().split("\0")))
            else:  # exported copy, not a git checkout: walk the tree instead
                skip = {"__pycache__", ".venv", ".git", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
                names = [str(path.relative_to(ROOT)) for path in ROOT.rglob("*")
                         if path.is_file() and not skip & set(path.relative_to(ROOT).parts)]
            for name in names:
                if (ROOT / name).is_file():
                    (repo / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / name, repo / name, follow_symlinks=False)
            home = base / "home"
            home.mkdir()
            env = {**os.environ, **GIT_ENV, "HOME": str(home), "GIT_CONFIG_GLOBAL": os.devnull,
                   "APEC_HOME": str(apec)}
            env.pop("APEC_RELEASE_CHECKS", None)
            for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "snapshot"]):
                subprocess.run(["git", "-C", str(repo), *command], check=True, env=env, capture_output=True)

            def installer_cli(*args):
                return subprocess.run([sys.executable, str(repo / "install.py"), *args, "--apec-home", str(apec)],
                                      capture_output=True, text=True, env=env, cwd=repo)
            refused = installer_cli("install", "--host", "claude", "--claude-home", str(claude))
            self.assertEqual(refused.returncode, 1)
            self.assertIn("run `python3 install.py release` first", refused.stderr)
            recorded = base / "check-args.txt"
            fake_python = apec / "tools" / "bin" / "python"
            fake_python.parent.mkdir(parents=True)
            fake_python.write_text(f'#!/bin/sh\necho "$@" > "{recorded}"\nexit 0\n')
            fake_python.chmod(0o755)
            released = installer_cli("release", "--check")
            self.assertEqual(released.returncode, 0, released.stdout + released.stderr)
            self.assertEqual(recorded.read_text().strip(), "tests/run_all_checks.py")
            self.assertTrue((apec / "current" / "SKILL.md").is_file())
            self.assertFalse((apec / "current" / ".git").exists())
            installed = installer_cli("install", "--host", "claude", "--claude-home", str(claude))
            self.assertEqual(installed.returncode, 0, installed.stderr)
            command = json.loads((claude / "settings.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
            words = [*shlex.split(command)[:2], "bogus"]
            before = subprocess.run(words, capture_output=True, text=True, input="{}", env=env)
            self.assertIn("usage: apec_verify_hook.py", before.stderr)
            # Development goes on in the checkout: another branch, changed hook code.
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "wip"], check=True, env=env)
            main_file = repo / "controls/claude-code/hooks/apec_verify/main.py"
            main_file.write_text(main_file.read_text().replace("usage: ", "DEV-CHECKOUT: "))
            after = subprocess.run(words, capture_output=True, text=True, input="{}", env=env)
            self.assertEqual((after.returncode, after.stderr), (before.returncode, before.stderr))
            self.assertNotIn("DEV-CHECKOUT", after.stderr)
            # The worker and the project tool run from the release too.
            for script in ("controls/apec_worker.py", "controls/apec_project.py"):
                done = subprocess.run([sys.executable, str(apec / "current" / script), "--help"],
                                      capture_output=True, text=True, env=env)
                self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(installer_cli("rollback").returncode, 2)  # no such action
            first = (apec / "current").resolve()
            subprocess.run(["git", "-C", str(repo), "commit", "-qam", "dev change"], check=True, env=env)
            second = installer.release(apec, check_command=PASS, source=repo, allow_branch=True,
                                       out=lambda t, file=None: None, run_checks=True)
            self.assertEqual(second, 0)
            self.assertNotEqual((apec / "current").resolve(), first)
            self.assertEqual([d.name for d in (apec / "releases").iterdir()], [(apec / "current").resolve().name])
            self.assertFalse(os.path.lexists(apec / "previous"))
            # The committed dev change is now the release every project runs.
            self.assertIn("DEV-CHECKOUT: apec_verify_hook.py", subprocess.run(
                words, capture_output=True, text=True, input="{}", env=env).stderr)


REAL_RUN = subprocess.run


class ToolsVenvTests(unittest.TestCase):
    """`release` prefers <apec-home>/tools when --python is not given; it never invents tools."""

    setUp = ReleaseTests.setUp
    commit = ReleaseTests.commit
    release = ReleaseTests.release
    current = ReleaseTests.current

    def fake_tools(self, exit_code=0):
        bin_dir = self.apec / "tools" / "bin"
        bin_dir.mkdir(parents=True)
        python = bin_dir / "python"
        python.write_text(f'#!/bin/sh\necho "$PATH" > "$APEC_TEST_OUT"\necho "$0" >> "$APEC_TEST_OUT"\nexit {exit_code}\n')
        python.chmod(0o755)
        return python

    def run_default_release(self, **options):
        record = Path(self.temp.name) / "record.txt"
        with mock.patch.dict(os.environ, {"APEC_TEST_OUT": str(record)}):
            messages = []
            code = installer.release(self.apec, source=self.repo, out=lambda t, file=None: messages.append(str(t)),
                                     **{"run_checks": True, **options})
        return code, "\n".join(messages), record

    def check_no_tools_venv_means_none(self):
        self.assertIsNone(installer.tools_python(self.apec))

    def check_release_uses_the_tools_venv_python_and_bin_first_on_path(self):
        python = self.fake_tools()
        code, text, record = self.run_default_release()
        self.assertEqual(code, 0, text)
        path, used = record.read_text().splitlines()
        self.assertEqual(path.split(os.pathsep)[0], str(python.parent))
        self.assertEqual(used, str(python))
        self.assertEqual(self.current(), git(self.repo, "rev-parse", "HEAD"))

    def check_failing_checks_in_the_tools_venv_leave_current_unchanged(self):
        self.assertEqual(self.release()[0], 0)
        before = self.current()
        self.commit("2")
        self.fake_tools(exit_code=1)
        code, text, _ = self.run_default_release()
        self.assertEqual(code, 1, text)
        self.assertIn("failed its checks", text)
        self.assertEqual(self.current(), before)

    def check_explicit_python_wins_over_the_tools_venv(self):
        self.fake_tools(exit_code=1)  # would fail the release if it were used
        record = Path(self.temp.name) / "record.txt"
        seen = []

        def fake_run(command, **kwargs):
            if command[0] == "git":
                return REAL_RUN(command, **kwargs)
            seen.append((command, kwargs["env"]["PATH"]))
            return subprocess.CompletedProcess(command, 0, "", "")
        with mock.patch.object(installer.subprocess, "run", fake_run):
            code = installer.release(self.apec, python="/explicit/python", source=self.repo,
                                     allow_branch=True, out=lambda t, file=None: None, run_checks=True)
        self.assertEqual(code, 0)
        self.assertEqual(seen[0][0][0], "/explicit/python")
        self.assertNotIn(str(self.apec / "tools"), seen[0][1])
        self.assertFalse(record.exists())

    def check_without_the_venv_the_default_python_is_used_and_missing_tools_still_fail_closed(self):
        seen = []

        def fake_run(command, **kwargs):
            if command[0] == "git":
                return REAL_RUN(command, **kwargs)
            seen.append(command)
            return subprocess.CompletedProcess(command, 1, "FAIL ruff: not found", "")
        with mock.patch.object(installer.subprocess, "run", fake_run):
            messages = []
            code = installer.release(self.apec, source=self.repo, out=lambda t, file=None: messages.append(str(t)),
                                     run_checks=True)
        self.assertEqual(code, 1)
        self.assertEqual(seen[0], [sys.executable, "tests/run_all_checks.py"])
        self.assertFalse((self.apec / "current").exists())

    def test_tools_venv_selection(self):
        run_each(self, self.check_no_tools_venv_means_none,
                 self.check_release_uses_the_tools_venv_python_and_bin_first_on_path,
                 self.check_failing_checks_in_the_tools_venv_leave_current_unchanged,
                 self.check_explicit_python_wins_over_the_tools_venv,
                 self.check_without_the_venv_the_default_python_is_used_and_missing_tools_still_fail_closed)

    def test_pins_and_make_tools(self):
        run_each(self, self.check_pins_come_from_requirements_dev,
                 self.check_make_tools_creates_the_venv_and_installs_the_pins,
                 self.check_make_tools_reports_a_failed_install_and_a_missing_pin_file)

    def check_pins_come_from_requirements_dev(self):
        pins = installer.pinned_tools()
        self.assertEqual([p.split("==")[0] for p in pins], ["ruff", "mypy"])
        text = (ROOT / "requirements-dev.txt").read_text()
        for pin in pins:
            self.assertIn(pin, text)

    def check_make_tools_creates_the_venv_and_installs_the_pins(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            if "venv" in command:
                bin_dir = self.apec / "tools" / "bin"
                bin_dir.mkdir(parents=True)
                (bin_dir / "python").write_text("")
            return subprocess.CompletedProcess(command, 0, "", "")
        with mock.patch.object(installer.subprocess, "run", fake_run):
            code = installer.make_tools(self.apec, out=lambda t, file=None: None)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][1:3], ["-m", "venv"])
        self.assertEqual(calls[0][-1], str(self.apec / "tools"))
        self.assertEqual(calls[1][1:4], ["-m", "pip", "install"])
        self.assertEqual(calls[1][-2:], installer.pinned_tools())

    def check_make_tools_reports_a_failed_install_and_a_missing_pin_file(self):
        with mock.patch.object(installer.subprocess, "run",
                               lambda c, **k: subprocess.CompletedProcess(c, 1, "", "no network")):
            messages = []
            self.assertEqual(installer.make_tools(self.apec, out=lambda t, file=None: messages.append(str(t))), 1)
        self.assertIn("failed", messages[0])
        messages = []
        self.assertEqual(installer.make_tools(self.apec, source=self.repo,
                                              out=lambda t, file=None: messages.append(str(t))), 1)
        self.assertIn("requirements-dev.txt", messages[0])


class SetupProposalPathTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "controls" / "claude-code" / "hooks"))
        self.addCleanup(sys.path.remove, str(ROOT / "controls" / "claude-code" / "hooks"))
        import importlib
        self.baseline = importlib.import_module("apec_verify.baseline")

    def check_from_a_release_the_stable_current_path_is_shown(self):
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp) / "apec home" / "releases" / "abc123"
            (release / "controls").mkdir(parents=True)
            (release / self.baseline.RELEASE_MARKER).write_text("{}")
            tool = release / "controls" / "apec_project.py"
            self.assertEqual(self.baseline.shown_project_tool(tool),
                             Path(temp) / "apec home" / "current" / "controls" / "apec_project.py")

    def check_from_a_checkout_the_path_is_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            tool = Path(temp) / "checkout" / "controls" / "apec_project.py"
            (tool.parent).mkdir(parents=True)
            self.assertEqual(self.baseline.shown_project_tool(tool), tool)
            self.assertEqual(self.baseline.shown_project_tool(), self.baseline.PROJECT_TOOL)

    def check_a_folder_named_releases_without_the_marker_is_not_a_release(self):
        with tempfile.TemporaryDirectory() as temp:
            tool = Path(temp) / "releases" / "x" / "controls" / "apec_project.py"
            tool.parent.mkdir(parents=True)
            self.assertEqual(self.baseline.shown_project_tool(tool), tool)

    def test_shown_project_tool(self):
        run_each(self, self.check_from_a_release_the_stable_current_path_is_shown,
                 self.check_from_a_checkout_the_path_is_unchanged,
                 self.check_a_folder_named_releases_without_the_marker_is_not_a_release)

if __name__ == "__main__":
    unittest.main()
