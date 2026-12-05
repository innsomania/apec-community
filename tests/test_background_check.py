"""Background-work checks: Stop waits for running jobs; the guard allows one heavy job at a time."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APEC_NO_NOTIFY"] = "1"  # never show Mac notifications
os.environ["APEC_REPLY_CONFIG"] = os.devnull  # never read the user's ~/.apec/reply.json

HOOKS = Path(__file__).resolve().parents[1] / "controls" / "claude-code" / "hooks"
sys.path.insert(0, str(HOOKS))

from apec_verify import output  # noqa: E402
from apec_verify.background_check import stop_reason  # noqa: E402
from apec_verify.guard import guard  # noqa: E402
from apec_verify.stop import stop  # noqa: E402

START = {"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "sleep 99", "run_in_background": True}}]}}
RESULT = {"type": "user", "message": {"content": [
    {"type": "tool_result", "tool_use_id": "tu1", "content": "Command running in background with ID: bg123abc."}]}}
DONE = {"type": "queue-operation", "content": "<task-notification>\n<task-id>bg123abc</task-id>\n"
        "<tool-use-id>tu1</tool-use-id>\n<status>completed</status>\n</task-notification>"}
PROMPT = {"type": "user", "message": {"role": "user", "content": "go"}}
TEXT = {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}


class BackgroundCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = mock.patch.dict(os.environ, {"APEC_HEAVY_LOCK": str(Path(self.temp.name) / "heavy.lock")})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("APEC_WORKER", None)
        output.OUTPUT.clear()
        self.addCleanup(output.OUTPUT.clear)

    def transcript(self, entries):
        path = Path(self.temp.name) / "t.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
        return str(path)

    def run_stop(self, entries, reply="ok", **extra):
        event = {"hook_event_name": "Stop", "session_id": "bg-test", "cwd": self.temp.name,
                 "transcript_path": self.transcript(entries), "last_assistant_message": reply, **extra}
        stop(event)
        return output.OUTPUT.get("decision")

    def run_guard(self, command, entries=(), **extra):
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "bg-guard",
                 "cwd": self.temp.name, "tool_input": {"command": command},
                 "transcript_path": self.transcript(list(entries)), **extra}
        guard(event)
        return output.OUTPUT.get("hookSpecificOutput", {}).get("permissionDecision")

    def test_stop_blocks_with_running_job(self):
        self.assertEqual(self.run_stop([PROMPT, START, RESULT, TEXT]), "block")

    def test_dev_server_does_not_block_stop(self):
        server = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "tu1", "name": "Bash",
             "input": {"command": "npm run dev", "run_in_background": True}}]}}
        path = self.transcript([PROMPT, server, RESULT, TEXT])
        self.assertIsNone(stop_reason({"hook_event_name": "Stop", "transcript_path": path}))

    def test_stop_passes_after_completion(self):
        self.assertIsNone(self.run_stop([PROMPT, START, RESULT, DONE, TEXT]))

    def test_stopped_job_is_not_running(self):
        call = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "tu2", "name": "TaskStop", "input": {"task_id": "bg123abc"}}]}}
        stopped = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu2",
             "content": json.dumps({"message": "Successfully stopped task: bg123abc (sleep 99)"})}]}}
        entries = [PROMPT, START, RESULT, call, stopped, TEXT]
        self.assertIsNone(self.run_guard("xcrun simctl boot X", entries))
        self.assertIsNone(self.run_stop(entries))

    def test_stop_hook_active_passes(self):
        self.assertIsNone(self.run_stop([PROMPT, START, RESULT, TEXT], stop_hook_active=True))

    def test_missing_transcript_passes(self):
        stop({"hook_event_name": "Stop", "session_id": "bg-test", "cwd": self.temp.name,
              "transcript_path": "/nonexistent/t.jsonl", "last_assistant_message": "bitince bildireceğim"})
        self.assertIsNone(output.OUTPUT.get("decision"))

    def test_guard_denies_boot_while_job_runs(self):
        self.assertEqual(self.run_guard("xcrun simctl boot X", [PROMPT, START, RESULT, TEXT]), "deny")
        self.assertIn("sleep 99", json.dumps(output.OUTPUT))

    def test_guard_denies_boot_while_lock_held(self):
        with mock.patch("apec_verify.guard._lock_holder", return_value="apec verify x (pid 1)"):
            self.assertEqual(self.run_guard("xcrun simctl boot X"), "deny")

    def test_guard_passes_plain_ls(self):
        self.assertIsNone(self.run_guard("ls", [PROMPT, START, RESULT, TEXT]))

    def test_guard_passes_boot_when_idle(self):
        self.assertIsNone(self.run_guard("xcrun simctl boot X", [PROMPT, TEXT]))

    def test_unstarted_or_denied_job_is_not_running(self):
        denied = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "denied"}]}}
        for entries in ([PROMPT, START], [PROMPT, START, denied, TEXT]):
            output.OUTPUT.clear()
            self.assertIsNone(self.run_guard("xcrun simctl boot X", entries))
            self.assertIsNone(self.run_stop(entries))

    def test_worker_env_passes(self):
        os.environ["APEC_WORKER"] = "1"
        self.assertIsNone(self.run_guard("xcrun simctl boot X", [PROMPT, START, RESULT, TEXT]))
        self.assertIsNone(self.run_stop([PROMPT, START, RESULT, TEXT]))


if __name__ == "__main__":
    unittest.main()
