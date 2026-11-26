"""Check the worker launcher without contacting a model."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

# Never touch the real ~/.apec/heavy.lock.
os.environ["APEC_HEAVY_LOCK"] = os.path.join(tempfile.mkdtemp(prefix="apec-test-lock-"), "heavy.lock")
os.environ["APEC_NO_NOTIFY"] = "1"  # never show Mac notifications

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "controls" / "apec_worker.py"
sys.path.insert(0, str(WORKER.parent))
import apec_worker  # noqa: E402


class WorkerTests(unittest.TestCase):
    def dry_run(self, *extra: str) -> list[str]:
        with tempfile.TemporaryDirectory() as temp:
            task = Path(temp) / "task.md"
            task.write_text("Add `--json` to inventory.py; check: python3 -m unittest")
            result = subprocess.run([sys.executable, str(WORKER), "--project", temp, "--task-file", str(task),
                                     "--out", str(Path(temp) / "r.json"), "--dry-run", *extra],
                                    check=True, capture_output=True, text=True)
            command: list[str] = json.loads(result.stdout)
            return command

    def check_claude_workers_by_role(self):
        self.assertEqual(set(apec_worker.CLAUDE_ROLES), {"heavy", "focused", "ui", "light"})
        for role in ("heavy", "focused", "ui"):
            self.assertEqual(apec_worker.CLAUDE_ROLES[role], ("claude-sonnet-5-5", "medium"), role)
        self.assertEqual(apec_worker.CLAUDE_ROLES["light"], ("claude-haiku-5-5", "medium"))
        for model, _ in apec_worker.CLAUDE_ROLES.values():
            self.assertNotIn("opus", model.lower(), "Opus is the planner, never a worker")

    def check_default_dry_run_is_claude_medium_for_all_roles(self):
        for role in ("heavy", "focused", "ui", "light"):
            command = self.dry_run("--role", role)
            self.assertEqual(command[:2], ["claude", "-p"], role)
            expected = "claude-haiku-5-5" if role == "light" else "claude-sonnet-5-5"
            self.assertEqual(command[command.index("--model") + 1], expected, role)
            self.assertIn("medium", command, role)
            self.assertNotIn("opus", " ".join(command[:-1]).lower(), role)

    def live_run(self, claude_exit: int = 0, *extra: str, claude_err: str = "", claude_action: str = "",
                 initial_dirty: bool = False) -> dict:
        """Run the launcher for real against a fake `claude` program on PATH."""
        with tempfile.TemporaryDirectory() as temp:
            bin_dir, project = Path(temp) / "bin", Path(temp) / "project"
            bin_dir.mkdir()
            project.mkdir()
            if initial_dirty:
                subprocess.run(["git", "init", "-q"], cwd=project, check=True)
                (project / "README.md").write_text("base\n")
                subprocess.run(["git", "add", "README.md"], cwd=project, check=True)
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                                "commit", "-qm", "base"], cwd=project, check=True)
                (project / "README.md").write_text("pre-existing user edit\n")
            claude_out = json.dumps({"type": "result", "result": "Done by Claude", "usage": {"output_tokens": 5}})
            (Path(temp) / "claude.out").write_text(claude_out)
            fake = bin_dir / "claude"
            fake.write_text(f"#!/bin/sh\necho \"$@\" > '{temp}/claude.args'\n{claude_action}\n"
                            f"cat '{temp}/claude.out'\nprintf '%s' '{claude_err}' >&2\nexit {claude_exit}\n")
            fake.chmod(0o755)
            task, out = Path(temp) / "task.md", Path(temp) / "r.json"
            task.write_text("Fix the typo in README.md; check: grep -c teh README.md")
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            subprocess.run([sys.executable, str(WORKER), "--project", str(project), "--task-file", str(task),
                            "--out", str(out), *extra], env=env, capture_output=True, text=True, check=False)
            result: dict = json.loads(out.read_text())
            result["claude_args"] = (Path(temp) / "claude.args").read_text()
            return result

    def check_claude_runs_in_auto_mode_and_result_names_the_engine(self):
        result = self.live_run(0, "--role", "light")
        self.assertEqual((result["engine"], result["model"], result["effort"]),
                         ("claude", "claude-haiku-5-5", "medium"))
        self.assertNotIn("fallback", result)
        self.assertEqual((result["exit"], result["report"]), (0, "Done by Claude"))
        self.assertIn("--permission-mode auto", result["claude_args"])
        self.assertIn("Fix the typo in README.md", result["claude_args"])

    def check_engine_option_is_no_longer_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            task = Path(temp) / "task.md"
            task.write_text("x")
            result = subprocess.run([sys.executable, str(WORKER), "--project", temp, "--task-file", str(task),
                                     "--out", str(Path(temp) / "r.json"), "--role", "heavy",
                                     "--engine", "claude", "--dry-run"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)

    def check_engine_process_sees_apec_worker_env(self):
        with tempfile.TemporaryDirectory() as temp:
            bin_dir, project = Path(temp) / "bin", Path(temp) / "project"
            bin_dir.mkdir()
            project.mkdir()
            fake = bin_dir / "claude"
            fake.write_text(f"#!/bin/sh\necho \"$APEC_WORKER\" > '{temp}/env.txt'\n")
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            env.pop("APEC_WORKER", None)
            task, out = Path(temp) / "task.md", Path(temp) / "r.json"
            task.write_text("x")
            subprocess.run([sys.executable, str(WORKER), "--project", str(project), "--task-file", str(task),
                            "--out", str(out), "--role", "light"], env=env, capture_output=True, text=True,
                           check=False)
            self.assertEqual((Path(temp) / "env.txt").read_text().strip(), "1")

    def check_engine_waits_while_the_machine_lock_is_held(self):
        import apec_lock
        with tempfile.TemporaryDirectory() as temp:
            bin_dir, project = Path(temp) / "bin", Path(temp) / "project"
            bin_dir.mkdir()
            project.mkdir()
            fake = bin_dir / "claude"
            fake.write_text(f"#!/bin/sh\necho started > '{temp}/started.txt'\n")
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            task, out = Path(temp) / "task.md", Path(temp) / "r.json"
            task.write_text("x")
            with apec_lock.heavy_lock(5, "apec release other"):
                worker = subprocess.Popen([sys.executable, str(WORKER), "--project", str(project),
                                           "--task-file", str(task), "--out", str(out), "--role", "light"],
                                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                time.sleep(2.5)
                self.assertIsNone(worker.poll())
                self.assertFalse((Path(temp) / "started.txt").exists())
            _, err = worker.communicate(timeout=30)
            self.assertIn("waiting for apec release other", err)
            self.assertTrue((Path(temp) / "started.txt").exists())

    def check_existing_dirty_file_is_reported_only_when_worker_changes_it(self):
        result = self.live_run(0, "--role", "heavy", initial_dirty=True,
                               claude_action="printf 'worker edit\\n' > README.md")
        self.assertEqual(result["changed"], ["README.md"])
        unchanged = self.live_run(0, "--role", "heavy", initial_dirty=True)
        self.assertEqual(unchanged["changed"], [])

    def check_stderr_only_failure_is_retained_in_result(self):
        with tempfile.TemporaryDirectory() as temp:
            bin_dir, project = Path(temp) / "bin", Path(temp) / "project"
            bin_dir.mkdir()
            project.mkdir()
            fake = bin_dir / "claude"
            fake.write_text("#!/bin/sh\nprintf 'startup failed' >&2\nexit 2\n")
            fake.chmod(0o755)
            task, out = Path(temp) / "task.md", Path(temp) / "r.json"
            task.write_text("x")
            env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            subprocess.run([sys.executable, str(WORKER), "--project", str(project), "--task-file", str(task),
                            "--out", str(out), "--role", "heavy"], env=env, capture_output=True, text=True,
                           check=False)
            result = json.loads(out.read_text())
            self.assertIn("startup failed", result["stderr"])
            self.assertIn("startup failed", result["report"])

    def check_claude_json_stdout_parses_when_stderr_has_warning(self):
        result = self.live_run(1, "--role", "heavy", claude_err="warning")
        self.assertEqual(result["report"], "Done by Claude")
        self.assertEqual(result["usage"], {"output_tokens": 5})
        self.assertEqual(result["stderr"], "warning")

    def check_timeout_retains_stderr_diagnostic(self):
        # The timeout must outlast interpreter start-up on a loaded machine (the full suite runs many
        # processes), or the child has printed nothing yet when the timer fires; the sleep outlasts it.
        stdout, stderr, code = apec_worker.run(
            [sys.executable, "-c", "import sys,time; print('out', flush=True); print('err', file=sys.stderr, flush=True); time.sleep(30)"],
            Path.cwd(), 3)
        self.assertEqual((stdout, code), ("out\n", -1))
        self.assertIn("err", stderr)

    def spawn_tree(self, temp: str, extra: tuple[str, ...]) -> tuple[subprocess.Popen, dict]:
        """Start the launcher against a fake claude that spawns a grandchild; return it and the pids."""
        bin_dir, project = Path(temp) / "bin", Path(temp) / "project"
        bin_dir.mkdir()
        project.mkdir()
        fake = bin_dir / "claude"
        fake.write_text(f"#!/bin/sh\nsleep 300 &\necho $! > '{temp}/grandchild.pid'\n"
                        f"echo $$ > '{temp}/child.pid'\nwait\n")
        fake.chmod(0o755)
        task = Path(temp) / "task.md"
        task.write_text("x")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        worker = subprocess.Popen([sys.executable, str(WORKER), "--project", str(project), "--task-file", str(task),
                                   "--out", str(Path(temp) / "r.json"), "--role", "light", *extra], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (Path(temp) / "grandchild.pid").exists():
            time.sleep(0.05)
        time.sleep(0.2)
        pids = {"worker": worker.pid}
        for name in ("child", "grandchild"):
            pids[name] = int((Path(temp) / f"{name}.pid").read_text())
        return worker, pids

    @staticmethod
    def gone(pid: int, wait: float = 15) -> bool:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.1)
        return False

    def check_killing_the_worker_ends_child_and_grandchild(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with tempfile.TemporaryDirectory() as temp:
                worker, pids = self.spawn_tree(temp, ())
                try:
                    worker.send_signal(sig)
                    worker.communicate(timeout=30)
                    for name, pid in pids.items():
                        if name != "worker":
                            self.assertTrue(self.gone(pid), f"{name} still running after {sig.name}")
                    self.assertIsNotNone(worker.returncode)
                finally:
                    for pid in pids.values():
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(pid, signal.SIGKILL)

    def check_timeout_ends_child_and_grandchild(self):
        with tempfile.TemporaryDirectory() as temp:
            worker, pids = self.spawn_tree(temp, ("--timeout", "2"))
            try:
                worker.communicate(timeout=30)
                self.assertEqual(worker.returncode, 1)
                for name, pid in pids.items():
                    self.assertTrue(self.gone(pid), f"{name} still running after timeout")
                result = json.loads((Path(temp) / "r.json").read_text())
                self.assertEqual(result["exit"], -1)
                self.assertIn("timed out after 2 seconds", result["stderr"])
            finally:
                for pid in pids.values():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)

    def check_model_and_effort_can_be_overridden(self):
        command = self.dry_run("--role", "focused", "--model", "claude-haiku-5-5", "--effort", "low")
        self.assertEqual(command[command.index("--model") + 1], "claude-haiku-5-5")
        self.assertEqual(command[command.index("--effort") + 1], "low")

    def check_the_worker_is_told_not_to_plan_or_delegate(self):
        prompt = self.dry_run("--role", "heavy")[-1]
        self.assertIn("do not ask for plan approval", prompt)
        self.assertIn("do not delegate", prompt)
        self.assertTrue(prompt.endswith("Add `--json` to inventory.py; check: python3 -m unittest"))

    def run_each(self, *checks):
        """Run each check as its own subtest."""
        for check in checks:
            with self.subTest(check=check.__name__):
                check()

    def test_roles_models_and_dry_run_command(self):
        self.run_each(
            self.check_claude_workers_by_role,
            self.check_default_dry_run_is_claude_medium_for_all_roles,
            self.check_model_and_effort_can_be_overridden,
            self.check_the_worker_is_told_not_to_plan_or_delegate,
        )

    def test_engine_option_rejected_and_env_set(self):
        self.run_each(
            self.check_engine_option_is_no_longer_accepted,
            self.check_engine_process_sees_apec_worker_env,
        )

    def test_live_runs_report_results(self):
        self.run_each(
            self.check_claude_runs_in_auto_mode_and_result_names_the_engine,
            self.check_claude_json_stdout_parses_when_stderr_has_warning,
            self.check_stderr_only_failure_is_retained_in_result,
        )

    def test_existing_dirty_file_is_reported_only_when_worker_changes_it(self):
        self.run_each(
            self.check_existing_dirty_file_is_reported_only_when_worker_changes_it,
        )

    def test_engine_waits_while_the_machine_lock_is_held(self):
        self.run_each(
            self.check_engine_waits_while_the_machine_lock_is_held,
        )

    def test_timeout_retains_stderr_diagnostic(self):
        self.run_each(
            self.check_timeout_retains_stderr_diagnostic,
        )

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
    def test_killing_the_worker_ends_child_and_grandchild(self):
        self.run_each(
            self.check_killing_the_worker_ends_child_and_grandchild,
        )

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX-only")
    def test_timeout_ends_child_and_grandchild(self):
        self.run_each(
            self.check_timeout_ends_child_and_grandchild,
        )


if __name__ == "__main__":
    unittest.main()
