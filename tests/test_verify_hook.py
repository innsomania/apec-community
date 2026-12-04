"""Verification hook checks run against disposable git projects only."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Never touch the real ~/.apec/heavy.lock.
os.environ["APEC_HEAVY_LOCK"] = os.path.join(tempfile.mkdtemp(prefix="apec-test-lock-"), "heavy.lock")
os.environ["APEC_NO_NOTIFY"] = "1"  # never show Mac notifications
os.environ["APEC_REPLY_CONFIG"] = os.devnull  # never read the user's ~/.apec/reply.json

HOOK = Path(__file__).resolve().parents[1] / "controls" / "claude-code" / "hooks" / "apec_verify_hook.py"


class VerifyHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.project = base / "project"
        self.project.mkdir()
        self.state = base / "state"
        self.runs = base / "runs.log"
        # The check passes only when value.txt says "ok" and logs each run outside the repo.
        (self.project / "check.py").write_text(
            "import sys, pathlib\n"
            f"open({str(self.runs)!r}, 'a').write('run\\n')\n"
            "ok = pathlib.Path('value.txt').read_text().strip() == 'ok'\n"
            "print('value is', 'ok' if ok else 'wrong')\n"
            "sys.exit(0 if ok else 3)\n")
        (self.project / "value.txt").write_text("ok\n")
        self.configure()

    def configure(self):
        (self.project / ".apec").mkdir(exist_ok=True)
        (self.project / ".apec" / "verify.json").write_text(
            # The hook runs this through a shell, and the interpreter's path can contain spaces.
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py", "timeout": 60}))

    def git_init(self):
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.project, check=True)

    def asking_transcript(self):
        """A turn whose prompt asks for tests and that ends with a reply to the user."""
        path = Path(self.temp.name) / "transcript.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "run the tests"}},
                 {"type": "assistant", "message": {"role": "assistant",
                                                   "content": [{"type": "text", "text": "Done."}]}}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        return str(path)

    def hook(self, mode, **event):
        event.setdefault("session_id", "s1")
        event.setdefault("cwd", str(self.project))
        if mode == "stop" and "transcript_path" not in event:
            # Verify runs only when the user's prompt asks for tests; the default turn asks.
            event["transcript_path"] = self.asking_transcript()
        env = {**os.environ, "APEC_HOOK_STATE_DIR": str(self.state)}
        env.pop("APEC_WORKER", None)
        if getattr(self, "worker_env", False):
            env["APEC_WORKER"] = "1"
        if "_home" in event:
            env["HOME"] = event.pop("_home")
        host = [event.pop("_host")] if "_host" in event else []
        result = subprocess.run([sys.executable, str(HOOK), mode, *host], input=json.dumps(event),
                                capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def reset(self):
        """Start the next case of a merged test from a fresh project, as setUp does."""
        self.temp.cleanup()
        self.worker_env = False
        self.setUp()

    def cases(self, *checks):
        for check in checks:
            with self.subTest(check.__name__):
                self.reset()
                check()

    def test_baseline_upgrades_a_format_zero_project_without_touching_its_rules(self):
        rules = self.project / ".apec" / "verify.json"
        before = rules.read_bytes()
        self.assertFalse((self.project / ".apec" / "apec.json").exists())
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="hi")
        manifest = json.loads((self.project / ".apec" / "apec.json").read_text())
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(rules.read_bytes(), before)

    def test_git_snapshot_and_fingerprint_skip_untracked_apec_files(self):
        sys.path.insert(0, str(HOOK.parent))
        self.addCleanup(sys.path.remove, str(HOOK.parent))
        from apec_verify.snapshot import fingerprint, snapshot

        self.git_init()
        before = fingerprint(self.project)
        (self.project / ".apec" / "tasks").mkdir()
        (self.project / ".apec" / "tasks" / "big.bin").write_text("task data\n")
        self.assertNotIn(".apec/tasks/big.bin", snapshot(self.project)["files"])
        self.assertEqual(fingerprint(self.project), before)
        (self.project / "extra.txt").write_text("new\n")
        self.assertIn("extra.txt", snapshot(self.project)["files"])
        self.assertNotEqual(fingerprint(self.project), before)

    def run_count(self):
        return len(self.runs.read_text().splitlines()) if self.runs.exists() else 0

    def check_project_without_config_is_untouched(self):
        (self.project / ".apec" / "verify.json").unlink()
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)

    def check_unchanged_turn_skips_checks(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)

    def check_read_only_prompt_does_not_run_verify(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Explain what this project does")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)

    def check_failing_change_blocks_then_releases_after_limit(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("broken\n")
        for attempt in (1, 2):
            result = self.hook("stop", hook_event_name="Stop", stop_hook_active=attempt > 1)
            self.assertEqual(result["decision"], "block")
            self.assertIn(f"attempt {attempt}/3", result["reason"])
            self.assertIn("value is wrong", result["reason"])
        result = self.hook("stop", hook_event_name="Stop", stop_hook_active=True)
        self.assertNotIn("decision", result)
        self.assertIn("NOT done", result["systemMessage"])

    def check_busy_machine_lock_skips_verify_without_blocking_or_counting_a_failure(self):
        from unittest import mock
        sys.path.insert(0, str(HOOK.parents[2]))
        import apec_lock
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("broken\n")
        with apec_lock.heavy_lock(5, "apec release test"), mock.patch.dict(os.environ, {"APEC_HEAVY_LOCK_WAIT": "1"}):
            result = self.hook("stop", hook_event_name="Stop")
        self.assertNotIn("decision", result)
        self.assertIn("APEC: verify skipped: another check is running (apec release test", result["systemMessage"])
        self.assertIn("). It runs at the next turn end.", result["systemMessage"])
        self.assertEqual(self.run_count(), 0)
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.run_count(), 1)
        self.assertIn("attempt 1/3", result["reason"])  # the busy stop was not counted as a failure

    def check_long_verify_timeout_shrinks_the_lock_wait_to_fit_the_host_timeout(self):
        import time
        from unittest import mock
        sys.path.insert(0, str(HOOK.parents[2]))
        import apec_lock
        (self.project / ".apec" / "verify.json").write_text(
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py", "timeout": 850}))
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("broken\n")
        with apec_lock.heavy_lock(5, "apec release test"), mock.patch.dict(os.environ, {"APEC_HEAVY_LOCK_WAIT": "480"}):
            start = time.monotonic()
            result = self.hook("stop", hook_event_name="Stop")
            elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10)  # 900 - 850 - 60 < 0, so one attempt and no wait
        self.assertNotIn("decision", result)
        self.assertEqual(self.run_count(), 0)

    def check_fixed_change_passes_and_is_not_rerun(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("broken\n")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        (self.project / "value.txt").write_text("ok\n")
        (self.project / "new_file.txt").write_text("untracked change\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))
        runs = self.run_count()
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), runs)

    def check_worker_env_skips_verify_but_normal_stop_runs_it(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("ok \n")
        self.worker_env = True
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)
        self.worker_env = False
        self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.run_count(), 1)

    def check_subagent_stop_skips_verify_then_main_stop_runs_it_once(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("ok \n")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding")
        self.assertEqual(self.run_count(), 0)
        self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.run_count(), 1)

    def check_only_the_coding_subagent_is_gated(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("broken\n")
        self.assertIsNone(self.hook("stop", hook_event_name="SubagentStop", agent_type="Explore"))
        self.assertEqual(self.run_count(), 0)
        self.assertIsNone(self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding"))
        self.assertEqual(self.run_count(), 0)  # the full verify runs in the main Stop only

    def check_non_git_project_always_verifies(self):
        (self.project / "value.txt").write_text("broken\n")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_invalid_config_is_reported_not_blocking(self):
        (self.project / ".apec" / "verify.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("changed\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertNotIn("decision", result)
        self.assertIn('"command"', result["systemMessage"])

    def scope(self, *allow):
        (self.project / ".apec" / "scope.json").write_text(json.dumps({"allow": list(allow)}))

    def edit(self, target):
        return self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit",
                         tool_input={"file_path": target})

    def check_guard_enforces_scope_patterns(self):
        self.scope("src/", "README.md", "tests/*.py")
        (self.project / "src").mkdir()
        self.assertIsNone(self.edit(str(self.project / "src" / "deep" / "app.js")))
        self.assertIsNone(self.edit("README.md"))
        self.assertIsNone(self.edit(str(self.project / "tests" / "test_app.py")))
        for target in ("value.txt", "srcx/file.js", str(Path(self.temp.name) / "outside.txt"),
                       ".apec/scope.json"):
            result = self.edit(target if target.startswith("/") else str(self.project / target))
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny", target)

    def grant(self, prompt, **extra):
        return self.hook("baseline", hook_event_name="UserPromptSubmit", prompt=prompt, **extra)

    def allowed(self):
        return json.loads((self.project / ".apec" / "scope.json").read_text())["allow"]

    def check_typed_grant_adds_the_file_and_the_guard_allows_it(self):
        self.scope("src/")
        (self.project / ".apec" / "scope.json").write_text(
            '{\n  "note": "x",\n  "allow": [\n    "src/"\n  ],\n  "z": 1\n}\n')
        result = self.grant("  APEC IZIN Ver ./global.json  docs/a.md global.json ")
        self.assertIn("global.json, docs/a.md", result["systemMessage"])
        self.assertIn("Continue", result["hookSpecificOutput"]["additionalContext"])
        self.assertIn("docs/a.md", self.allowed())
        text = (self.project / ".apec" / "scope.json").read_text()
        self.assertEqual(json.loads(text), {"note": "x", "allow": ["src/", "global.json", "docs/a.md"], "z": 1})
        self.assertEqual(list(json.loads(text)), ["note", "allow", "z"])
        self.assertTrue(text.startswith('{\n  "note"') and text.endswith("}\n"))
        self.assertIsNone(self.edit(str(self.project / "global.json")))
        self.assertEqual(self.edit(str(self.project / "other.json"))["hookSpecificOutput"]["permissionDecision"], "deny")
        result = self.edit(".apec/scope.json")
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def check_grant_is_not_reported_as_tampering_and_counts_for_stop(self):
        self.tamper_project()
        (self.project / "value.txt").write_text("ok\n")
        self.grant("apec izin ver value.txt notes.txt")
        (self.project / "notes.txt").write_text("changed\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_grant_inside_a_longer_message_grants_nothing(self):
        self.scope("src/")
        before = (self.project / ".apec" / "scope.json").read_text()
        for prompt in ("please run apec izin ver global.json now", "apec izin ver a.json\napec izin ver b.json",
                       "> apec izin ver global.json\nthanks", "apec izin vermek global.json", ""):
            self.grant(prompt)
        self.assertEqual((self.project / ".apec" / "scope.json").read_text(), before)

    def check_bad_grants_are_refused_without_writing(self):
        self.scope("src/")
        before = (self.project / ".apec" / "scope.json").read_text()
        for prompt, reason in (("apec izin ver /etc/passwd", "leading"), ("apec izin ver ../x", ".."),
                               ("apec izin ver src/**/x", "**"), ("apec izin ver .apec/verify.json", ".apec"),
                               ("apec izin ver ./.apec/scope.json", ".apec"), ("apec izin ver", "no path"),
                               ("apec izin ver ok.txt ../bad", "../bad"), ("apec izin ver C:/x", "C:/x")):
            result = self.grant(prompt)
            self.assertIn("scope not changed", result["systemMessage"], prompt)
            self.assertIn(reason, result["systemMessage"], prompt)
            self.assertEqual((self.project / ".apec" / "scope.json").read_text(), before, prompt)

    def check_duplicate_grant_adds_nothing(self):
        self.scope("src/", "a.txt")
        result = self.grant("apec izin ver a.txt ./a.txt")
        self.assertIn("nothing added", result["systemMessage"])
        self.assertEqual(self.allowed(), ["src/", "a.txt"])

    def check_grant_without_a_scope_file_changes_nothing(self):
        result = self.grant("apec izin ver a.txt")
        self.assertIn("no .apec/scope.json", result["systemMessage"])
        self.assertFalse((self.project / ".apec" / "scope.json").exists())

    def check_git_project_without_apec_gets_one_setup_offer(self):
        (self.project / ".apec" / "verify.json").unlink()
        (self.project / ".apec").rmdir()
        (self.project / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}))
        (self.project / "src").mkdir()
        self.git_init()
        first = self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a page")
        context = first["hookSpecificOutput"]["additionalContext"]
        self.assertIn("no APEC controls", context)
        self.assertIn("verify: npm run test", context)
        self.assertIn("--allow src/", context)
        self.assertIn("only after the user agrees", context)
        self.assertFalse((self.project / ".apec").exists())
        self.assertIsNone(self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="next"))

    def check_no_offer_outside_a_git_project_root(self):
        (self.project / ".apec" / "verify.json").unlink()
        (self.project / ".apec").rmdir()
        self.assertIsNone(self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="hi"))
        self.git_init()
        (self.project / "sub").mkdir()
        self.assertIsNone(self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="hi",
                                    cwd=str(self.project / "sub")))

    def check_guard_allows_claude_code_plan_and_memory_files(self):
        self.scope("src/")
        home = Path(self.temp.name) / "home"
        for target in (home / ".claude" / "plans" / "plan.md",
                       home / ".claude" / "projects" / "p" / "memory" / "note.md"):
            self.assertIsNone(self.hook("guard", hook_event_name="PreToolUse", tool_name="Write",
                                        tool_input={"file_path": str(target)}, _home=str(home)), target)
        denied = self.hook("guard", hook_event_name="PreToolUse", tool_name="Write",
                           tool_input={"file_path": str(home / ".claude" / "settings.json")}, _home=str(home))
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")

    def check_stale_project_map_blocks_stop_until_updated(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "app.py").write_text("def load():\n    return 1\n")
        (self.project / "AGENTS.md").write_text("# App\n\n## Where things are\n- `src/app.py`: `load()` reads data.\n"
                                                "\n## Notes\n- `.env` is optional.\n")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "src" / "app.py").rename(self.project / "src" / "data.py")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("`src/app.py` does not exist", result["reason"])
        self.assertNotIn(".env", result["reason"])  # only the map section is checked
        (self.project / "AGENTS.md").write_text("# App\n\n## Where things are\n- `src/data.py`: `load()` reads data.\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))

    def check_project_map_names_a_missing_function(self):
        (self.project / "app.py").write_text("def load():\n    return 1\n")
        (self.project / "CLAUDE.md").write_text("## Where things are\n- `app.py`: `fetch()` reads data.\n")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "app.py").write_text("def load():\n    return 2\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertIn("`fetch()` is not found", result["reason"])

    def check_plan_file_is_always_in_scope(self):
        # PLAN.md carries the task list and daily log for any change, whatever the scope allows.
        self.scope("src/")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        _, edit = self.prompt_then_edit("PLAN.md guncelle", target=str(self.project / "PLAN.md"))
        self.assertIsNone(edit)
        (self.project / "PLAN.md").write_text("# Plan\n")
        self.assertNotIn("PLAN.md", json.dumps(self.hook("stop", hook_event_name="Stop") or {}))

    def check_shell_change_outside_scope_blocks_stop(self):
        self.scope("src/")
        (self.project / "src").mkdir()
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "src" / "app.js").write_text("ok\n")
        (self.project / "value.txt").write_text("ok\nextra line from a shell command\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("- value.txt", result["reason"])
        self.assertNotIn("src/app.js", result["reason"])
        self.assertEqual(self.run_count(), 0)
        subprocess.run(["git", "checkout", "--", "value.txt"], cwd=self.project, check=True)
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))
        self.assertEqual(self.run_count(), 1)

    def check_worker_shell_change_outside_scope_blocks_its_stop(self):
        # Workers can edit through the shell, which the edit-tool guard never sees.
        self.scope("src/")
        (self.project / "src").mkdir()
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.txt").write_text("hi\n")
        result = self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding")
        self.assertEqual(result["decision"], "block")
        self.assertIn("- notes.txt", result["reason"])
        (self.project / "notes.txt").unlink()
        self.assertIsNone(self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding"))

    def check_preexisting_dirty_files_are_not_blamed_on_the_turn(self):
        self.scope("src/")
        self.git_init()
        (self.project / "value.txt").write_text("ok\n\n")  # user's own uncommitted edit
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "src").mkdir()
        (self.project / "src" / "new.js").write_text("x\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_committed_change_outside_scope_is_caught(self):
        self.scope("src/")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.md").write_text("sneaky\n")
        for args in (["add", "notes.md"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=self.project, check=True)
        self.assertIn("- notes.md", self.hook("stop", hook_event_name="Stop")["reason"])

    def commit_all(self, message="turn"):
        subprocess.run(["git", "add", "-A"], cwd=self.project, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message],
                       cwd=self.project, check=True)

    def check_dirty_before_turn_then_committed_unchanged_is_not_a_scope_violation(self):
        self.scope("src/")
        (self.project / "notes.md").write_text("base\n")
        self.git_init()
        (self.project / "notes.md").write_text("user's own edit\n")  # modified, uncommitted, before the turn
        (self.project / "extra.md").write_text("user's new file\n")  # untracked before the turn
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        self.commit_all()  # committed during the turn, content unchanged
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_dirty_before_turn_then_changed_and_committed_is_caught(self):
        self.scope("src/")
        self.git_init()
        (self.project / "value.txt").write_text("ok\nuser edit\n")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("ok\nuser edit\nagent edit\n")
        self.commit_all()
        self.assertIn("- value.txt", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_dirty_before_turn_then_changed_uncommitted_is_caught(self):
        self.scope("src/")
        self.git_init()
        (self.project / "value.txt").write_text("ok\nuser edit\n")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("ok\nagent edit\n")
        self.assertIn("- value.txt", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_scope_violation_is_raised_once_not_three_times(self):
        self.scope("src/")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.md").write_text("outside\n")
        first = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(first["decision"], "block")
        self.assertIn("- notes.md", first["reason"])
        self.assertIn("Ask the user", first["reason"])
        self.assertNotIn("attempt", first["reason"])
        # Same files at the next stop in the same turn: no second warning; the normal checks run.
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))
        self.assertEqual(self.run_count(), 1)

    def check_a_new_file_outside_scope_after_the_question_is_raised_again(self):
        self.scope("src/")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.md").write_text("outside\n")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        (self.project / "other.md").write_text("outside too\n")
        again = self.hook("stop", hook_event_name="Stop", stop_hook_active=True)
        self.assertIn("- other.md", again["reason"])
        self.assertNotIn("- notes.md", again["reason"])

    def check_the_scope_question_is_asked_again_in_the_next_turn(self):
        self.scope("src/")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.md").write_text("outside\n")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "notes.md").write_text("outside again\n")
        self.assertIn("- notes.md", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_scope_without_verify_config_runs_no_check(self):
        (self.project / ".apec" / "verify.json").unlink()
        self.scope("src/")
        (self.project / "src").mkdir()
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "src" / "app.js").write_text("ok\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)

    def tamper_project(self, value="broken"):
        """A project with a scope and a baseline taken before the turn; its check fails by default."""
        self.scope("src/")
        (self.project / "src").mkdir()
        (self.project / "value.txt").write_text(f"{value}\n")
        (self.project / "notes.txt").write_text("notes\n")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")

    def check_rewriting_the_verify_config_from_a_shell_blocks_stop(self):
        self.tamper_project()
        (self.project / ".apec" / "verify.json").write_text(json.dumps({"command": "true"}))
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn(".apec/verify.json", result["reason"])
        self.assertEqual(self.run_count(), 0)
        subprocess.run(["git", "checkout", "--", ".apec"], cwd=self.project, check=True)
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))  # restored: nothing changed this turn
        (self.project / "src" / "app.js").write_text("x\n")
        self.assertIn("value is wrong", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_widening_the_scope_from_a_shell_blocks_stop(self):
        self.tamper_project()
        (self.project / ".apec" / "scope.json").write_text(json.dumps({"allow": ["src/", "value.txt"]}))
        (self.project / "value.txt").write_text("ok\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn(".apec/scope.json", result["reason"])

    def check_creating_a_review_config_from_a_shell_blocks_stop(self):
        self.tamper_project()
        (self.project / ".apec" / "review.json").write_text("{}")
        self.assertIn(".apec/review.json", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_deleting_the_controls_from_a_shell_blocks_stop(self):
        self.tamper_project()
        shutil.rmtree(self.project / ".apec")
        (self.project / "value.txt").write_text("ok\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn(".apec/verify.json", result["reason"])
        subprocess.run(["git", "checkout", "--", ".apec"], cwd=self.project, check=True)
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_controls_removed_between_turns_are_the_users_choice(self):
        self.tamper_project()
        shutil.rmtree(self.project / ".apec")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_controls_the_user_edits_between_turns_are_accepted(self):
        self.tamper_project()
        self.scope("src/", "value.txt")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("ok\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_controls_are_watched_without_git(self):
        self.scope("src/")
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / ".apec" / "verify.json").write_text(json.dumps({"command": "true"}))
        self.assertIn(".apec/verify.json", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_renaming_a_file_out_of_the_scope_is_caught(self):
        self.tamper_project("ok")
        subprocess.run(["git", "mv", "notes.txt", "src/notes.txt"], cwd=self.project, check=True)
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("- notes.txt", result["reason"])
        self.assertEqual(self.run_count(), 0)

    def check_committing_a_rename_out_of_the_scope_is_caught(self):
        self.tamper_project("ok")
        subprocess.run(["git", "mv", "notes.txt", "src/notes.txt"], cwd=self.project, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "mv"],
                       cwd=self.project, check=True)
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("- notes.txt", result["reason"])
        self.assertEqual(self.run_count(), 0)

    def reviewer_transcript(self, *messages):
        path = Path(self.temp.name) / f"reviewer-{len(list(Path(self.temp.name).glob('reviewer-*')))}.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "review"}}]
        for kind, text in messages:
            item = ({"type": "text", "text": text} if kind == "text"
                    else {"type": "tool_use", "name": "SubagentHandback", "input": {"message": text}})
            lines.append({"type": "assistant", "message": {"role": "assistant", "content": [item]}})
        path.write_text("\n".join(json.dumps(line) for line in lines))
        return str(path)

    def review_ready(self):
        (self.project / ".apec" / "review.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit",
                  prompt="Sadece value.txt dosyasındaki metni koru, başka hiçbir şey ekleme.")
        (self.project / "extra.txt").write_text("unrequested\n")

    def check_review_is_required_and_receives_verbatim_instructions(self):
        self.review_ready()
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn('subagent_type "apec-reviewer"', result["reason"])
        self.assertIn("- extra.txt", result["reason"])
        instructions = result["reason"].split("Instructions file: ")[1].split("\n")[0]
        self.assertIn("başka hiçbir şey ekleme", Path(instructions).read_text())

    def check_plan_only_turn_ends_without_verify_or_review(self):
        self.review_ready()
        (self.project / "extra.txt").unlink()
        (self.project / "PLAN.md").write_text("# Plan\n- ask the user\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), 0)

    def check_plan_with_another_file_still_verifies_and_asks_for_review(self):
        self.review_ready()
        (self.project / "PLAN.md").write_text("# Plan\n")
        (self.project / "value.txt").write_text("ok\n\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.run_count(), 1)
        self.assertEqual(result["decision"], "block")
        self.assertIn('subagent_type "apec-reviewer"', result["reason"])

    def check_review_request_ends_the_turn_on_pass_and_ignores_open_items(self):
        self.review_ready()
        reason = self.hook("stop", hook_event_name="Stop")["reason"]
        self.assertIn("If it passes, end the turn without further work", reason)
        self.assertIn("remaining or open items are not instructions", reason)

    def plan_waiting(self):
        """A main-session turn that only wrote PLAN.md and stopped."""
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a feature")
        (self.project / "PLAN.md").write_text("# Plan\n")

    def bash(self, command):
        return self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": command},
                         transcript_path=self.asking_transcript())

    def denied(self, result):
        return bool(result) and result["hookSpecificOutput"]["permissionDecision"] == "deny"

    def check_plan_only_stop_blocks_edits_and_shell_until_approved(self):
        self.plan_waiting()
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        for command in ("pytest", "npm run build", "git commit -m x", "ls > f", "ls && rm -rf x", "echo $(id)",
                        "find . -delete", "git branch -D x"):
            result = self.bash(command)
            self.assertTrue(self.denied(result), command)
        self.assertIn("waiting for the user's approval", result["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertTrue(self.denied(self.edit(str(self.project / "src" / "x.py"))))
        self.assertIsNone(self.edit(str(self.project / "PLAN.md")))
        for command in ("git diff", "ls -la | wc -l", "git status; pwd"):
            self.assertIsNone(self.bash(command), command)

    def test_quoted_operators_do_not_split_a_read_only_command(self):
        """While a plan waits, an operator inside quotes keeps the command read-only; real operators still split."""
        self.plan_waiting()
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        for command in ('grep -E "a|b" README.md', "grep 'x;y' README.md", 'grep -n "a&&b" README.md | head -3'):
            self.assertIsNone(self.bash(command), command)
        for command in ('grep "a|b" README.md; rm x', "ls\nrm x", 'cat "a>b"'):
            self.assertTrue(self.denied(self.bash(command)), command)

    def test_approval_needs_every_word_to_be_approval_or_filler(self):
        """A complaint or a new request that only contains an approval word is not an approval."""
        sys.path.insert(0, str(HOOK.parent))
        self.addCleanup(sys.path.remove, str(HOOK.parent))
        from apec_verify.baseline import is_short_approval
        for prompt in ("yap", "Evet devam et", "dostum devam", "tamam lütfen", "true", "Olur", "yapalim", "Yapalım"):
            self.assertTrue(is_short_approval(prompt), prompt)
        for prompt in ("kardes ben artik hatalari kabul edemiyorum malesef", "devam et ama önce testleri sil",
                       "kabul edemem", "uygula", "optimize"):
            self.assertFalse(is_short_approval(prompt), prompt)

    def test_unfinished_plan_listing_commit_approves_commit(self):
        """An approved, unfinished plan whose tasks say "Commit, push" needs no second approval word."""
        path = Path(self.temp.name) / "midturn.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "bir de log satirini kisalt"}}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        plan = "# Plan: x\nStage: {}\n\n## Tasks\n- [ ] Commit, push, install.py release\n\n## Log\n"
        for stage, command, allowed in (("Coding", "git commit -m x", True), ("Done", "git commit -m x", True),
                                        ("Done", "git reset --hard", False)):
            (self.project / "PLAN.md").write_text(plan.format(stage))
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": command}, transcript_path=str(path))
            self.assertEqual(not self.denied(result), allowed, (stage, command))

    def test_approved_plan_pushes_without_a_push_word_but_never_forces(self):
        """An open plan past approval allows a plain push; a forced push and a waiting plan stay denied."""
        path = Path(self.temp.name) / "autopush.jsonl"
        line = {"type": "user", "message": {"role": "user", "content": "bir de log satirini kisalt"}}
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        plan = "# Plan: x\nStage: {}\n\n## Tasks\n- [ ] Fix the log line\n\n## Log\n"
        for stage, command, allowed in (("Coding 2/4", "git push", True), ("Coding 2/4", "git push --force", False),
                                        ("Plan approval", "git push", False)):
            (self.project / "PLAN.md").write_text(plan.format(stage))
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": command}, transcript_path=str(path))
            self.assertEqual(not self.denied(result), allowed, (stage, command))

    def test_last_stage_line_decides_push_without_a_plan_heading(self):
        """A later section without "# Plan:" whose "Stage:" is open allows a plain push after an older Done plan."""
        path = Path(self.temp.name) / "noheading.jsonl"
        line = {"type": "user", "message": {"role": "user", "content": "bir de log satirini kisalt"}}
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        (self.project / "PLAN.md").write_text("# Plan: old\nStage: Done 6/6\n\n## Asama 3o: x\nStage: Coding 11/15\n"
                                              "## Tasks\n- [ ] Fix log line\n")
        for command in ("git push origin b", "git push origin b:main"):
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": command}, transcript_path=str(path))
            self.assertFalse(self.denied(result), command)

    def test_in_progress_plan_allows_its_own_test_after_a_new_rule(self):
        """A new user rule mid-plan does not deny the in-progress plan's own check; waiting or done plans do."""
        path = Path(self.temp.name) / "rule.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "bir kural daha: gereksiz soru sorma"}}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        plan = ("# Plan: x\nStage: {}\n\n## Tasks\n- [ ] Fix (check: `python3 -m unittest tests.test_verify_hook`)\n"
                "\n## Log\n")
        for stage, allowed in (("Coding 1/2", True), ("Done", False), ("Plan approval", False)):
            (self.project / "PLAN.md").write_text(plan.format(stage))
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": "pytest tests/test_verify_hook.py"}, transcript_path=str(path))
            self.assertEqual(not self.denied(result), allowed, stage)

    def test_full_suite_runs_need_the_users_own_words(self):
        """A short approval of a plan with tests allows a targeted run only; a worker never runs the full suite."""
        (self.project / "PLAN.md").write_text("# Plan: x\nStage: Coding\n\n## Tasks\n- [ ] dotnet test all\n")
        path = Path(self.temp.name) / "broad.jsonl"
        broad, narrow = "dotnet test 2>&1 | tail -5", "dotnet test --filter X"
        for prompt, command, worker, allowed in (
                ("yap", broad, False, False), ("yap", narrow, False, True), ("run all tests", broad, False, True),
                ("testleri çalıştır", broad, False, True), ("run all tests", broad, True, False)):
            line = {"type": "user", "message": {"role": "user", "content": prompt}}
            path.write_text(json.dumps(line) + "\n", encoding="utf-8")
            self.worker_env = worker
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": command}, transcript_path=str(path))
            self.assertEqual(not self.denied(result), allowed, (prompt, command, worker))

    def test_done_plan_written_this_session_approves_commit(self):
        """A Done plan listing "Commit, push" approves a commit; a plan at "Plan approval" without those words does not."""
        done = "# Plan: x\nStage: Done\n\n## Tasks\n- [x] Commit, push\n\n## Log\n"
        waiting = "# Plan: x\nStage: Plan approval\n\n## Tasks\n- [ ] Fix\n\n## Log\n"
        prompt = {"type": "user", "message": {"role": "user", "content": "bir kural daha"}}
        wrote = {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "Write",
             "input": {"file_path": "PLAN.md", "content": "# Plan: x\nStage: Coding\n"}}]}}
        for plan, lines, allowed in ((done, [prompt, wrote], True), (waiting, [prompt], False)):
            (self.project / "PLAN.md").write_text(plan)
            path = Path(self.temp.name) / "done.jsonl"
            path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
            result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                               tool_input={"command": "git commit -m x"}, transcript_path=str(path))
            self.assertEqual(not self.denied(result), allowed, len(lines))

    def plain_git_denied(self, plan, command):
        """Whether the guard denies command under this PLAN.md after a prompt without commit or push words."""
        path = Path(self.temp.name) / "plain.jsonl"
        line = {"type": "user", "message": {"role": "user", "content": "bir de log satirini kisalt"}}
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        (self.project / "PLAN.md").write_text(plan)
        return self.denied(self.hook("guard", hook_event_name="PreToolUse", tool_name="Bash",
                                     tool_input={"command": command}, transcript_path=str(path)))

    DONE_THEN_SMALL = "# Plan: old\nStage: Done 15/15\n\n## O20c seed README\n- [ ] update README\n"

    def test_done_stage_before_a_small_plan_section_allows_plain_commit_and_push(self):
        for command in ("git push origin b:main", "git commit -m x"):
            self.assertFalse(self.plain_git_denied(self.DONE_THEN_SMALL, command), command)

    def test_session_approval_marker_denies_push(self):
        self.state.mkdir()
        (self.state / f"{hashlib.sha256(b's1').hexdigest()[:24]}.approval").write_text("plan")
        self.assertTrue(self.plain_git_denied(self.DONE_THEN_SMALL, "git push origin b:main"))

    def test_waiting_stage_denies_push_and_force_stays_denied(self):
        waiting = self.DONE_THEN_SMALL + "Stage: Plan approval\n"
        self.assertTrue(self.plain_git_denied(waiting, "git push origin b"))
        self.assertTrue(self.plain_git_denied(self.DONE_THEN_SMALL, "git push --force origin b"))

    def test_plan_only_turn_arms_the_gate_only_for_a_waiting_plan(self):
        """Writing to an approved or finished plan does not arm the approval gate; a new plan does."""
        self.git_init()
        plan = "# Plan: x\nStage: {}\n\n## Log\n- {}\n"
        for stage, armed in (("Done", False), ("Coding 2/3", False), ("Plan approval", True)):
            self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a feature")
            (self.project / "PLAN.md").write_text(plan.format(stage, stage))
            self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
            self.assertEqual(self.denied(self.bash("pytest")), armed, stage)

    def check_subagent_plan_only_stop_sets_no_marker(self):
        self.plan_waiting()
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding")
        self.assertIsNone(self.bash("pytest"))

    def check_short_approval_clears_the_wait(self):
        self.plan_waiting()
        self.hook("stop", hook_event_name="Stop")
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="yap")
        self.assertIsNone(self.bash("pytest"))

    def check_short_approval_names_the_instructions_file(self):
        self.plan_waiting()
        self.hook("stop", hook_event_name="Stop")
        out = self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="yap")
        self.assertIn(".instructions.md", out["hookSpecificOutput"]["additionalContext"])

    def check_shell_is_untouched_without_a_waiting_plan(self):
        self.assertIsNone(self.bash("pytest"))

    def check_claude_worker_runs_on_sonnet_medium(self):
        front = (HOOK.parents[3] / "md" / "agents" / "apec-coding.md").read_text().split("---\n", 2)[1]
        self.assertIn("model: claude-sonnet-5-5\n", front)
        self.assertIn("effort: medium\n", front)

    def check_removed_host_is_rejected(self):
        removed = "cod" + "ex"  # the host this hook no longer supports
        result = subprocess.run([sys.executable, str(HOOK), "guard", removed], input="{}",
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("usage:", result.stderr)

    def check_unknown_host_is_rejected(self):
        result = subprocess.run([sys.executable, str(HOOK), "guard", "opencode"], input="{}",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1)

    def check_review_pass_releases_only_the_reviewed_tree(self):
        self.review_ready()
        self.hook("stop", hook_event_name="Stop")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=self.reviewer_transcript(("tool", "No deviations.\nAPEC-REVIEW: PASS")))
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))
        (self.project / "extra.txt").write_text("changed after the review\n")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_review_fail_blocks_with_findings(self):
        self.review_ready()
        self.hook("stop", hook_event_name="Stop")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=self.reviewer_transcript(
                      ("text", "APEC-REVIEW: PASS"),  # an earlier draft must not count
                      ("tool", '- extra.txt: unrequested file (instruction: "başka hiçbir şey ekleme")\n'
                               "APEC-REVIEW: FAIL")))
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("unrequested file", result["reason"])

    def check_verdict_is_read_from_the_event_when_the_transcript_is_missing(self):
        """The host also hands over the reviewer's last message; a missing transcript file must not hide it."""
        self.scope("src/")
        (self.project / "src").mkdir()
        (self.project / ".apec" / "review.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a file")
        (self.project / "src" / "a.txt").write_text("x\n")
        self.hook("stop", hook_event_name="Stop")
        absent = str(Path(self.temp.name) / "no-such-transcript.jsonl")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=absent, last_assistant_message="Looks right.\n\nAPEC-REVIEW: PASS")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_a_failing_verdict_in_the_event_still_blocks(self):
        self.scope("src/")
        (self.project / "src").mkdir()
        (self.project / ".apec" / "review.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a file")
        (self.project / "src" / "a.txt").write_text("x\n")
        self.hook("stop", hook_event_name="Stop")
        absent = str(Path(self.temp.name) / "no-such-transcript.jsonl")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=absent, last_assistant_message="- a.txt: extra\n\nAPEC-REVIEW: FAIL")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("extra", result["reason"])

    def check_no_verdict_anywhere_counts_as_failure(self):
        self.scope("src/")
        (self.project / "src").mkdir()
        (self.project / ".apec" / "review.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a file")
        (self.project / "src" / "a.txt").write_text("x\n")
        absent = str(Path(self.temp.name) / "no-such-transcript.jsonl")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=absent, last_assistant_message="I could not read the file.")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_missing_verdict_counts_as_failure(self):
        self.review_ready()
        self.hook("stop", hook_event_name="Stop")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=self.reviewer_transcript(("text", "Looks fine to me.")))
        self.assertIn("no APEC-REVIEW verdict", self.hook("stop", hook_event_name="Stop")["reason"])

    def check_coding_subagent_pass_does_not_skip_the_main_review(self):
        self.review_ready()
        self.assertIsNone(self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding"))
        self.assertEqual(self.run_count(), 0)  # the subagent does not run the full verify
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn('subagent_type "apec-reviewer"', result["reason"])
        self.assertEqual(self.run_count(), 1)  # the main Stop verifies exactly once

    def check_ignored_review_request_is_reported_to_the_user(self):
        # Verify passes, but review is required and ignored 3 times
        (self.project / ".apec" / "review.json").write_text("{}")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a file")
        (self.project / "src").mkdir()
        (self.project / "src" / "a.txt").write_text("x\n")
        for _ in range(3):
            result = self.hook("stop", hook_event_name="Stop")
            self.assertEqual(result["decision"], "block")
            self.assertIn('subagent_type "apec-reviewer"', result["reason"])
        # The 4th and later requests still block, with the delegation instructions.
        for _ in range(2):
            result = self.hook("stop", hook_event_name="Stop")
            self.assertEqual(result["decision"], "block")
            self.assertIn('subagent_type "apec-reviewer"', result["reason"])
            self.assertIn("stays blocked until the reviewer passes", result["reason"])
        # A reviewer verdict that arrives late still records, and then the turn may end.
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  agent_transcript_path=self.reviewer_transcript(("tool", "No deviations.\nAPEC-REVIEW: PASS")))
        self.assertIsNone(self.hook("stop", hook_event_name="Stop", stop_hook_active=True))

    def check_verify_command_runs_in_a_shell(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "value.txt").write_text("changed\n")
        python = shlex.quote(sys.executable)
        verify = self.project / ".apec" / "verify.json"
        for command, blocks in ((f"{python} -c 'import sys; sys.exit(0)' && false", True),
                                (f"FOO=1 {python} -c 'import os, sys; sys.exit(0 if os.environ.get(\"FOO\") == \"1\" else 1)'", False),
                                ("apec-no-such-command-xyz", True)):
            verify.write_text(json.dumps({"command": command, "timeout": 60}))
            # A new prompt resets the baseline so each command runs against a changed tree.
            self.hook("baseline", hook_event_name="UserPromptSubmit", prompt=command)
            (self.project / "value.txt").write_text(f"changed by {command}\n")
            result = self.hook("stop", hook_event_name="Stop")
            if blocks:
                self.assertEqual(result["decision"], "block", command)
                self.assertIn("exited with", result["reason"], command)
            else:
                self.assertIsNone(result, command)

    def check_controls_in_a_subfolder_trigger_a_warning(self):
        parent = Path(self.temp.name)
        result = self.hook("baseline", hook_event_name="UserPromptSubmit", cwd=str(parent), prompt="x")
        self.assertIn("APEC controls are OFF", result["systemMessage"])
        self.assertIn("project/.apec", result["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="x"))

    def prompt_then_edit(self, prompt, target=None, cwd=None):
        cwd = cwd or str(self.project)
        result = self.hook("baseline", hook_event_name="UserPromptSubmit", prompt=prompt, cwd=cwd)
        edit = self.hook("guard", hook_event_name="PreToolUse", tool_name="Write", cwd=cwd,
                         tool_input={"file_path": target or str(self.project / "value.txt")})
        return result, edit

    def check_stop_messages_lock_edits_and_questions_only_add_a_note(self):
        for prompt in ("dur", "ne yapıyorsun ya"):
            result, edit = self.prompt_then_edit(prompt)
            self.assertEqual(edit["hookSpecificOutput"]["permissionDecision"], "deny", prompt)
            self.assertIn("blocked for this turn", result["hookSpecificOutput"]["additionalContext"], prompt)
            self.assertIn("wants you to stop", edit["hookSpecificOutput"]["permissionDecisionReason"], prompt)
        for prompt in ("bu aynisi mi", "Neden async kullandik?", "Sana her seyi kontrol et dedim mal misin ?", "yani ?"):
            result, edit = self.prompt_then_edit(prompt)
            self.assertIsNone(edit, prompt)
            self.assertIn("reads like a question", result["hookSpecificOutput"]["additionalContext"], prompt)
        for prompt in ("Evet, bu 4 maddeyi uygula.", "Bu dalı main'e birleştir.", "durumu düzelt"):
            result, edit = self.prompt_then_edit(prompt)
            self.assertIsNone(edit, prompt)

    def check_status_check_keeps_authorized_work_running(self):
        # "tamam mi ?" sent mid-task asks how it is going; locking edits would halt the work the user wants.
        for prompt in ("tamam mi ?", "Bitti mi?", "ne durumda", "is it done?"):
            result, edit = self.prompt_then_edit(prompt)
            self.assertIsNone(edit, prompt)
            self.assertIn("asked for a status", result["hookSpecificOutput"]["additionalContext"], prompt)
        for prompt in ("Bu plan tamam mi?", "APEC'in durumu nedir ?"):
            result, edit = self.prompt_then_edit(prompt)
            self.assertIn("reads like a question", result["hookSpecificOutput"]["additionalContext"], prompt)

    def check_work_requests_phrased_as_questions_or_naming_stop_are_not_locked(self):
        sys.path.insert(0, str(HOOK.parent))
        self.addCleanup(sys.path.remove, str(HOOK.parent))
        import apec_verify_hook
        cases = {"Bunu düzeltir misin?": None, "Login sayfasını yapar mısın": None,
                 "Can you add tests?": None, "Rename the function which parses dates": None,
                 "Show how the cache works in the README": None, "Fix the Stop hook": None,
                 "Add a stop button to the player": None, "Bekle, önce testleri yaz": None,
                 "Kardesim bak bana. Odaklan, tekrar dene.": None,
                 "Islemlere devam etsene neden durdun pek anlayamadım ?": None,
                 "Neden durdun, devam et": None, "Why did you stop? Keep going.": None,
                 "Bu sene ne değişti?": "question", "Parayı kasana mı koydun?": "question",
                 "Testleri yazsana, neden bekliyorsun?": None, "Docker acmali miyim ?": "question",
                 "Neden bu kadar dusundun atom mu parçalıyorsun ?": "question",
                 "Neden async kullandik?": "question",
                 # A question reporting something broken wants the fix, so it does not lock.
                 "Neden çalışmıyor?": None, "Neden bozuldu?": None, "Why does the login fail?": None, "How does the cache work": "question",
                 "bu aynisi mi": "question", "dur": "stop", "Bekle!": "stop", "stop it now": "stop",
                 # Abuse inside a question is a complaint that wants the fix; abuse alone still stops.
                 "Neden Boyle hatalar var orospu cocugu": None,
                 "Halen onarlarsa diyor ya sen kafayı mı yedin ?": None,
                 "Allahin belasi halen yazi var birde neden sürekli hata dikiyor he ?": None,
                 "Senin sülaleni sikiyim neden islerini yapmadın orospu evladı": None,
                 # Abuse alone is frustration with the work, not a stop command.
                 "orospu çocuğu": None, "salak misin": None, "amk bu ne": None,
                 # "kafayi yiyecegim" is venting, not a stop; "ne yapiyorsun" still stops.
                 "mesele camionly degil ya kafayi yigcem": None, "kafayi yiyecegim": None,
                 "ne yapiyorsun": "stop",
                 # A 2026-10-29 session: the go-ahead and the pressed request must not halt work.
                 "dostum baslatsana neden bana soruyorsun ?": None,
                 "dostum essek misin ? Yapsana aq": None, "Salak misiin ?": None,
                 "Sana her seyi kontrol et dedim mal misin ?": "question", "yani ?": "question"}
        for prompt, kind in cases.items():
            self.assertEqual(apec_verify_hook.classify(prompt), kind, prompt)

    def check_plan_approval_lifts_the_turn_lock(self):
        _result, edit = self.prompt_then_edit("dur")
        self.assertEqual(edit["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook("unlock", hook_event_name="PostToolUse", tool_name="ExitPlanMode"))
        self.assertIsNone(self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit",
                                    tool_input={"file_path": str(self.project / "value.txt")}))

    def check_shell_change_during_locked_turn_is_reported(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="dur")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        (self.project / "value.txt").write_text("changed by shell\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertIn("edits were locked", result["systemMessage"])

    def check_turn_lock_applies_without_apec_settings_but_allows_plan_files(self):
        outside = Path(self.temp.name) / "plain"
        outside.mkdir()
        home = Path(self.temp.name) / "home"
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="dur", cwd=str(outside))
        denied = self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit", cwd=str(outside),
                           tool_input={"file_path": str(outside / "a.txt")})
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook("guard", hook_event_name="PreToolUse", tool_name="Write", cwd=str(outside),
                                    tool_input={"file_path": str(home / ".claude" / "plans" / "p.md")},
                                    _home=str(home)))

    def check_lock_context_is_kept_with_misplaced_controls_warning(self):
        result = self.hook("baseline", hook_event_name="UserPromptSubmit",
                           cwd=self.temp.name, prompt="neden boş?")
        context = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("reads like a question", context)
        self.assertIn("NOT active", context)

    def check_guard_denies_only_the_verify_config(self):
        denied = self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit",
                           tool_input={"file_path": ".apec/verify.json"})
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook("guard", hook_event_name="PreToolUse", tool_name="Write",
                                    tool_input={"file_path": str(self.project / "value.txt")}))

    def check_explicit_stop_phrases_and_task_mentions(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for prompt in ("pause", "wait", "do not continue", "Lütfen artık bu işi durdur",
                       "Please stop working on this task", "Lütfen artık bekle"):
            self.assertEqual(module.classify(prompt), "stop", prompt)
        for prompt in ("Fix the Stop hook", "Stop hook hatasini duzelt", "Explain the stop now button"):
            self.assertIsNone(module.classify(prompt), prompt)

    def check_stop_lock_skips_verify_after_shell_write(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Fix value")
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Lütfen artık bu işi durdur")
        (self.project / "value.txt").write_text("broken\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(self.run_count(), 0)
        self.assertNotIn("decision", result)

    def check_review_pass_expires_when_files_change_during_review(self):
        self.review_ready()
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        (self.project / "extra.txt").write_text("changed during review\n")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: PASS")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_unsolicited_pass_does_not_approve_review(self):
        self.review_ready()
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: PASS")
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")

    def check_revised_prompt_invalidates_old_approval_for_restored_tree(self):
        self.review_ready()
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: PASS")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        approved = (self.project / "extra.txt").read_text()
        (self.project / "extra.txt").write_text("temporary tree")
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Revised request: keep only requested file.")
        (self.project / "extra.txt").write_text(approved)
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")

    def check_new_read_only_prompt_after_failed_review_skips_verify(self):
        self.review_ready()
        self.assertEqual(self.hook("stop", hook_event_name="Stop")["decision"], "block")
        runs = self.run_count()
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: FAIL")
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Explain the project structure")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertEqual(self.run_count(), runs)

    def check_reviewer_instruction_history_is_not_truncated(self):
        self.git_init()
        prompts = [f"Message {number}" for number in range(35)]
        prompts[-1] += "x" * 17000 + " DO NOT DELETE DATA"
        for prompt in prompts:
            self.hook("baseline", hook_event_name="UserPromptSubmit", prompt=prompt)
        instruction = next(self.state.glob("*.instructions.md")).read_text()
        self.assertIn("Message 0", instruction)
        self.assertIn("Message 34", instruction)
        self.assertIn("DO NOT DELETE DATA", instruction)
        self.assertIn(prompts[-1], instruction)
        self.assertEqual(instruction.count("## Message "), 35)

    def proposal_transcript(self, text="Plan: rename value.txt handling. Shall I proceed?"):
        path = Path(self.temp.name) / "main.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "start"}},
                 {"type": "assistant", "message": {"role": "assistant", "content": [
                     {"type": "text", "text": text}, {"type": "tool_use", "name": "X", "input": {}}]}}]
        path.write_text("\n".join(json.dumps(line) for line in lines))
        return str(path)

    def instructions_text(self):
        return next(self.state.glob("*.instructions.md")).read_text()

    def check_short_approval_records_the_assistant_proposal(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="dostum devam",
                  transcript_path=self.proposal_transcript("A" * 5000 + "Shall I proceed?"))
        text = self.instructions_text()
        self.assertIn("Assistant's proposal", text)
        self.assertIn("Shall I proceed?", text)
        self.assertNotIn("A" * 4000, text)
        self.assertLess(text.index("Assistant's proposal that"), text.index("## Message 1"))

    def check_non_approval_records_no_proposal(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Fix the typo in value.txt please now",
                  transcript_path=self.proposal_transcript())
        self.assertNotIn("Assistant's proposal that", self.instructions_text())

    def check_broken_transcript_records_nothing_and_does_not_fail(self):
        self.git_init()
        broken = Path(self.temp.name) / "broken.jsonl"
        broken.write_text("not json\n{\n[1]\n")
        for transcript in (str(broken), str(Path(self.temp.name) / "missing.jsonl"), 5, None):
            self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="tamam", transcript_path=transcript)
        self.assertNotIn("Assistant's proposal that", self.instructions_text())

    def check_proposals_stay_aligned_when_old_prompts_are_trimmed(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="yap",
                  transcript_path=self.proposal_transcript("OLD PROPOSAL"))
        for number in range(49):
            self.hook("baseline", hook_event_name="UserPromptSubmit", prompt=f"Message {number}")
        self.assertIn("OLD PROPOSAL", self.instructions_text())
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="evet",
                  transcript_path=self.proposal_transcript("NEW PROPOSAL"))
        text = self.instructions_text()
        self.assertNotIn("OLD PROPOSAL", text)
        self.assertEqual(text.count("Assistant's proposal that"), 1)
        self.assertLess(text.index("NEW PROPOSAL"), text.index("## Message 50\n\nevet"))
        state = json.loads(next(self.state.glob("*.json")).read_text())
        self.assertEqual(len(state["prompts"]), len(state["proposals"]))

    def check_old_state_without_proposals_still_works(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="first")
        path = next(self.state.glob("*.json"))
        state = json.loads(path.read_text())
        del state["proposals"]
        path.write_text(json.dumps(state))
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="ok",
                  transcript_path=self.proposal_transcript("P2"))
        text = self.instructions_text()
        self.assertEqual(text.count("Assistant's proposal that"), 1)
        self.assertLess(text.index("P2"), text.index("## Message 2"))

    def check_prompt_digest_ignores_the_proposal(self):
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="tamam",
                  transcript_path=self.proposal_transcript("X"))
        with_proposal = json.loads(next(self.state.glob("*.json")).read_text())["prompt_digest"]
        for file in self.state.glob("*.json"):
            file.unlink()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="tamam")
        without = json.loads(next(self.state.glob("*.json")).read_text())["prompt_digest"]
        self.assertEqual(with_proposal, without)

    def check_reviewer_text_allows_remaining_tasks_and_short_approvals(self):
        text = (HOOK.parents[3] / "md" / "agents" / "apec-reviewer.md").read_text()
        self.assertIn('under "Remaining"', text)
        self.assertIn("Claiming it done when it is not stays a FAIL", text)
        self.assertIn("short approval", text)

    def check_untracked_symlink_target_is_tracked(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.git_init()
        (self.project / "a").write_text("same")
        (self.project / "b").write_text("same")
        (self.project / "link").symlink_to("a")
        before = module.snapshot(self.project)
        before_fingerprint = module.fingerprint(self.project)
        (self.project / "link").unlink()
        (self.project / "link").symlink_to("b")
        self.assertNotEqual(before_fingerprint, module.fingerprint(self.project))
        self.assertIn("link", module.turn_changes(self.project, before))

    def check_git_untracked_and_dangling_symlink_targets_are_tracked(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.git_init()
        (self.project / "a").write_text("same")
        (self.project / "b").write_text("same")
        (self.project / "link").symlink_to("a")
        before = module.snapshot(self.project)
        self.assertIsNotNone(module.fingerprint(self.project))
        (self.project / "link").unlink()
        (self.project / "link").symlink_to("b")
        self.assertIn("link", module.turn_changes(self.project, before))
        (self.project / "link").unlink()
        (self.project / "link").symlink_to("missing-target")
        dangling = module.snapshot(self.project)
        (self.project / "link").unlink()
        (self.project / "link").symlink_to("elsewhere")
        self.assertIn("link", module.turn_changes(self.project, dangling))

    def check_non_git_snapshot_records_directory_symlinks_without_following(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        external = Path(self.temp.name) / "outside"
        external.mkdir()
        (external / "secret").write_text("do not hash through link")
        (self.project / "dir-link").symlink_to(external, target_is_directory=True)
        before = module.snapshot(self.project)
        self.assertIn("dir-link", before["files"])
        self.assertNotIn("dir-link/secret", before["files"])

    def check_review_completes_for_unchanged_non_git_project(self):
        (self.project / ".apec" / "review.json").write_text("{}")
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a file")
        (self.project / "new.txt").write_text("requested\n")
        request = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(request["decision"], "block")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: PASS")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))

    def check_new_prompt_invalidates_cached_review_and_stale_failure(self):
        self.review_ready()
        self.hook("stop", hook_event_name="Stop")
        self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-reviewer",
                  last_assistant_message="APEC-REVIEW: FAIL")
        (self.project / "extra.txt").unlink()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="Keep the implementation; revised request.")
        (self.project / "extra.txt").write_text("updated\n")
        result = self.hook("stop", hook_event_name="Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("Instructions file:", result["reason"])

    def check_coding_worker_stop_lock_skips_verify_and_block(self):
        self.git_init()
        (self.project / ".apec" / "scope.json").write_text('{"allow": ["value.txt"]}')
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="stop")
        (self.project / "value.txt").write_text("broken\n")
        result = self.hook("stop", hook_event_name="SubagentStop", agent_type="apec-coding")
        self.assertEqual(self.run_count(), 0)
        self.assertNotIn("decision", result or {})

    # ---- Missing coverage tests ----

    def check_load_scope_rejects_double_star_pattern(self):
        (self.project / ".apec" / "scope.json").write_text(json.dumps({"allow": ["src/**"]}))
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.assertRaises(ValueError) as cm:
            module.load_scope(self.project)
        self.assertIn("**", str(cm.exception))

    def check_load_scope_rejects_dotdot_pattern(self):
        (self.project / ".apec" / "scope.json").write_text(json.dumps({"allow": ["src/../etc"]}))
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.assertRaises(ValueError) as cm:
            module.load_scope(self.project)
        self.assertIn("..", str(cm.exception))

    def check_load_scope_accepts_valid_patterns(self):
        (self.project / ".apec" / "scope.json").write_text(json.dumps({"allow": ["src/", "tests/*.py", "README.md"]}))
        import importlib.util
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        allow = module.load_scope(self.project)
        self.assertEqual(set(allow), {"src/", "tests/*.py", "README.md"})

    def check_guard_blocks_symlink_escape_to_outside_scope(self):
        """Symlink inside scope pointing outside should be blocked by guard."""
        self.scope("src/")
        (self.project / "src").mkdir()
        # Create a symlink inside src/ that points outside
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret\n")
        (self.project / "src" / "link").symlink_to(outside / "secret.txt")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        # Try to edit the symlink target (which is outside scope)
        result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit",
                           tool_input={"file_path": str(outside / "secret.txt")})
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def check_guard_blocks_path_traversal_via_relative_path(self):
        """Relative paths like src/../etc/passwd should be blocked."""
        self.scope("src/")
        (self.project / "src").mkdir()
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        # Try to edit using path traversal
        result = self.hook("guard", hook_event_name="PreToolUse", tool_name="Edit",
                           tool_input={"file_path": str(self.project / "src" / ".." / "etc" / "passwd")})
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def check_non_git_snapshot_performance_not_degraded(self):
        """Non-git snapshot should complete in reasonable time for large dirs."""
        import importlib.util
        import time
        spec = importlib.util.spec_from_file_location("hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Create 1000 small files
        for i in range(1000):
            (self.project / f"file_{i}.txt").write_text(f"content {i}")
        start = time.monotonic()
        snap = module.snapshot(self.project)
        elapsed = time.monotonic() - start
        self.assertIsNotNone(snap)
        # Snapshot includes test infrastructure files (check.py, value.txt), so >= 1000
        self.assertGreaterEqual(len(snap["files"]), 1000)
        # Should complete in under 2 seconds (generous CI margin)
        self.assertLess(elapsed, 2.0, f"Snapshot took {elapsed:.2f}s, expected < 2s")

    def test_clean_and_unconfigured_turns_run_no_checks(self):
        self.cases(self.check_project_without_config_is_untouched, self.check_unchanged_turn_skips_checks)

    def test_read_only_prompt_and_non_git_project_verify(self):
        self.cases(self.check_read_only_prompt_does_not_run_verify, self.check_non_git_project_always_verifies)

    def test_failing_change_blocks_and_fixed_change_passes(self):
        self.cases(self.check_failing_change_blocks_then_releases_after_limit, self.check_fixed_change_passes_and_is_not_rerun)

    def test_busy_lock_and_long_timeout(self):
        self.cases(self.check_busy_machine_lock_skips_verify_without_blocking_or_counting_a_failure, self.check_long_verify_timeout_shrinks_the_lock_wait_to_fit_the_host_timeout)

    def test_worker_env_and_subagent_stop_skip_verify(self):
        self.cases(self.check_worker_env_skips_verify_but_normal_stop_runs_it, self.check_subagent_stop_skips_verify_then_main_stop_runs_it_once)

    def test_only_the_coding_subagent_is_gated_and_obeys_stop_lock(self):
        self.cases(self.check_only_the_coding_subagent_is_gated, self.check_coding_worker_stop_lock_skips_verify_and_block)

    def test_invalid_config_and_verify_config_guard(self):
        self.cases(self.check_invalid_config_is_reported_not_blocking, self.check_guard_denies_only_the_verify_config)

    def test_guard_scope_patterns_and_plan_memory_files(self):
        self.cases(self.check_guard_enforces_scope_patterns, self.check_guard_allows_claude_code_plan_and_memory_files)

    def test_typed_grant_and_stop_counting(self):
        self.cases(self.check_typed_grant_adds_the_file_and_the_guard_allows_it, self.check_grant_is_not_reported_as_tampering_and_counts_for_stop)

    def test_grants_in_longer_messages_and_bad_grants_change_nothing(self):
        self.cases(self.check_grant_inside_a_longer_message_grants_nothing, self.check_bad_grants_are_refused_without_writing)

    def test_duplicate_and_scopeless_grants(self):
        self.cases(self.check_duplicate_grant_adds_nothing, self.check_grant_without_a_scope_file_changes_nothing)

    def test_setup_offer_and_no_offer_outside_root(self):
        self.cases(self.check_git_project_without_apec_gets_one_setup_offer, self.check_no_offer_outside_a_git_project_root)

    def test_project_map_checks(self):
        self.cases(self.check_stale_project_map_blocks_stop_until_updated, self.check_project_map_names_a_missing_function)

    def test_plan_file_scope_and_plan_only_turn(self):
        self.cases(self.check_plan_file_is_always_in_scope, self.check_plan_only_turn_ends_without_verify_or_review)

    def test_shell_changes_outside_scope_block_stop(self):
        self.cases(self.check_shell_change_outside_scope_blocks_stop, self.check_worker_shell_change_outside_scope_blocks_its_stop)

    def test_dirty_baseline_and_committed_scope_change(self):
        self.cases(self.check_preexisting_dirty_files_are_not_blamed_on_the_turn, self.check_committed_change_outside_scope_is_caught)

    def test_dirty_before_turn_then_committed(self):
        self.cases(self.check_dirty_before_turn_then_committed_unchanged_is_not_a_scope_violation, self.check_dirty_before_turn_then_changed_and_committed_is_caught)

    def test_dirty_before_turn_uncommitted_and_scope_without_verify(self):
        self.cases(self.check_dirty_before_turn_then_changed_uncommitted_is_caught, self.check_scope_without_verify_config_runs_no_check)

    def test_scope_violation_raised_once_and_again_for_new_file(self):
        self.cases(self.check_scope_violation_is_raised_once_not_three_times, self.check_a_new_file_outside_scope_after_the_question_is_raised_again)

    def test_scope_question_next_turn_and_controls_removed_between_turns(self):
        self.cases(self.check_the_scope_question_is_asked_again_in_the_next_turn, self.check_controls_removed_between_turns_are_the_users_choice)

    def test_rewriting_verify_config_and_widening_scope_block_stop(self):
        self.cases(self.check_rewriting_the_verify_config_from_a_shell_blocks_stop, self.check_widening_the_scope_from_a_shell_blocks_stop)

    def test_creating_review_config_and_deleting_controls_block_stop(self):
        self.cases(self.check_creating_a_review_config_from_a_shell_blocks_stop, self.check_deleting_the_controls_from_a_shell_blocks_stop)

    def test_user_control_edits_and_controls_without_git(self):
        self.cases(self.check_controls_the_user_edits_between_turns_are_accepted, self.check_controls_are_watched_without_git)

    def test_renaming_a_file_out_of_scope_is_caught(self):
        self.cases(self.check_renaming_a_file_out_of_the_scope_is_caught, self.check_committing_a_rename_out_of_the_scope_is_caught)

    def test_review_request_content_and_pass_ends_turn(self):
        self.cases(self.check_review_is_required_and_receives_verbatim_instructions, self.check_review_request_ends_the_turn_on_pass_and_ignores_open_items)

    def test_plan_with_another_file_and_coding_subagent_pass(self):
        self.cases(self.check_plan_with_another_file_still_verifies_and_asks_for_review, self.check_coding_subagent_pass_does_not_skip_the_main_review)

    def test_agent_files_state_their_rules(self):
        self.cases(self.check_claude_worker_runs_on_sonnet_medium, self.check_reviewer_text_allows_remaining_tasks_and_short_approvals)

    def test_removed_and_unknown_hosts_are_rejected(self):
        self.cases(self.check_removed_host_is_rejected, self.check_unknown_host_is_rejected)

    def test_review_pass_and_fail(self):
        self.cases(self.check_review_pass_releases_only_the_reviewed_tree, self.check_review_fail_blocks_with_findings)

    def test_verdict_in_event_pass_and_fail(self):
        self.cases(self.check_verdict_is_read_from_the_event_when_the_transcript_is_missing, self.check_a_failing_verdict_in_the_event_still_blocks)

    def test_missing_verdicts_count_as_failure(self):
        self.cases(self.check_no_verdict_anywhere_counts_as_failure, self.check_missing_verdict_counts_as_failure)

    def test_ignored_review_and_pass_expiry(self):
        self.cases(self.check_ignored_review_request_is_reported_to_the_user, self.check_review_pass_expires_when_files_change_during_review)

    def test_unsolicited_pass_and_revised_prompt(self):
        self.cases(self.check_unsolicited_pass_does_not_approve_review, self.check_revised_prompt_invalidates_old_approval_for_restored_tree)

    def test_read_only_prompt_after_failed_review_and_non_git_review(self):
        self.cases(self.check_new_read_only_prompt_after_failed_review_skips_verify, self.check_review_completes_for_unchanged_non_git_project)

    def test_short_approval_and_non_approval_proposals(self):
        self.cases(self.check_short_approval_records_the_assistant_proposal, self.check_non_approval_records_no_proposal)

    def test_broken_transcript_and_aligned_proposals(self):
        self.cases(self.check_broken_transcript_records_nothing_and_does_not_fail, self.check_proposals_stay_aligned_when_old_prompts_are_trimmed)

    def test_old_state_and_prompt_digest(self):
        self.cases(self.check_old_state_without_proposals_still_works, self.check_prompt_digest_ignores_the_proposal)

    def test_untracked_and_dangling_symlink_targets(self):
        self.cases(self.check_untracked_symlink_target_is_tracked, self.check_git_untracked_and_dangling_symlink_targets_are_tracked)

    def test_directory_symlinks_and_snapshot_speed(self):
        self.cases(self.check_non_git_snapshot_records_directory_symlinks_without_following, self.check_non_git_snapshot_performance_not_degraded)

    def test_load_scope_rejects_bad_patterns(self):
        self.cases(self.check_load_scope_rejects_double_star_pattern, self.check_load_scope_rejects_dotdot_pattern)

    def test_load_scope_valid_and_symlink_escape(self):
        self.cases(self.check_load_scope_accepts_valid_patterns, self.check_guard_blocks_symlink_escape_to_outside_scope)

    def test_stop_messages_and_status_checks(self):
        self.cases(self.check_stop_messages_lock_edits_and_questions_only_add_a_note, self.check_status_check_keeps_authorized_work_running)

    def test_classify_work_requests_and_stop_phrases(self):
        self.cases(self.check_work_requests_phrased_as_questions_or_naming_stop_are_not_locked, self.check_explicit_stop_phrases_and_task_mentions)

    def test_plan_approval_and_locked_turn_shell_change(self):
        self.cases(self.check_plan_approval_lifts_the_turn_lock, self.check_shell_change_during_locked_turn_is_reported)

    def test_turn_lock_without_settings_and_with_misplaced_controls(self):
        self.cases(self.check_turn_lock_applies_without_apec_settings_but_allows_plan_files, self.check_lock_context_is_kept_with_misplaced_controls_warning)

    def test_verify_command_shell_and_subfolder_controls(self):
        self.cases(self.check_verify_command_runs_in_a_shell, self.check_controls_in_a_subfolder_trigger_a_warning)

    def test_stop_lock_skips_verify_and_instruction_history(self):
        self.cases(self.check_stop_lock_skips_verify_after_shell_write, self.check_reviewer_instruction_history_is_not_truncated)

    def test_new_prompt_invalidates_review_and_path_traversal(self):
        self.cases(self.check_new_prompt_invalidates_cached_review_and_stale_failure, self.check_guard_blocks_path_traversal_via_relative_path)

    def test_plan_approval_gate(self):
        self.cases(self.check_plan_only_stop_blocks_edits_and_shell_until_approved,
                   self.check_subagent_plan_only_stop_sets_no_marker,
                   self.check_short_approval_clears_the_wait,
                   self.check_short_approval_names_the_instructions_file,
                   self.check_shell_is_untouched_without_a_waiting_plan)

    def test_plan_gate_works_in_a_git_project_without_apec(self):
        shutil.rmtree(self.project / ".apec")
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="add a feature")
        (self.project / "PLAN.md").write_text("# Plan\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertTrue(self.denied(self.edit(str(self.project / "src" / "x.py"))))
        out = self.hook("baseline", hook_event_name="UserPromptSubmit", prompt="yap")
        self.assertIsNone(self.edit(str(self.project / "src" / "x.py")))
        context = out["hookSpecificOutput"]["additionalContext"]
        named = re.search(r"approval evidence .*?: (\S+)\.", context)
        self.assertIsNotNone(named)
        self.assertIn("yap", Path(named.group(1)).read_text(encoding="utf-8"))
        (self.project / "PLAN.md").write_text("# Plan 2\n")
        (self.project / "other.txt").write_text("x\n")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))
        self.assertIsNone(self.edit(str(self.project / "src" / "x.py")))

    def test_cache_files_are_not_changes_outside_scope(self):
        self.scope("src/*")
        (self.project / "src").mkdir()
        self.git_init()
        self.hook("baseline", hook_event_name="UserPromptSubmit")
        (self.project / "src" / "a.py").write_text("ok\n")
        cache = self.project / "src" / "__pycache__"
        cache.mkdir()
        (cache / "a.cpython-314.pyc").write_bytes(b"x")
        self.assertIsNone(self.hook("stop", hook_event_name="Stop"))


if __name__ == "__main__":
    unittest.main()
