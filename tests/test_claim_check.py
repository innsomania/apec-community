"""Stop hook: reply wording about limits, outages or failures never blocks."""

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
from apec_verify.stop import stop  # noqa: E402


def _user(text: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


TOOL = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}


class ClaimCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("APEC_WORKER", None)  # the main-session Stop is what is tested
        output.OUTPUT.clear()
        self.addCleanup(output.OUTPUT.clear)

    def run_stop(self, entries, reply, **extra):
        path = Path(self.temp.name) / "t.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
        event = {"hook_event_name": "Stop", "session_id": "claim-test", "cwd": self.temp.name,
                 "transcript_path": str(path), "last_assistant_message": reply, **extra}
        stop(event)
        return output.OUTPUT.get("decision")

    def test_claim_with_tool_does_not_block(self):
        entries = [_user("status?"), _assistant(TOOL),
                   {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}},
                   _assistant({"type": "text", "text": "Quota is used up."})]
        self.assertIsNone(self.run_stop(entries, "Quota is used up."))

    def test_no_claim_does_not_block(self):
        entries = [_user("hi"), _assistant({"type": "text", "text": "Done."})]
        self.assertIsNone(self.run_stop(entries, "Done."))

    def test_stop_hook_active_does_not_block(self):
        entries = [_user("hi"), _assistant({"type": "text", "text": "limit"})]
        self.assertIsNone(self.run_stop(entries, "limit reached", stop_hook_active=True))

    def test_missing_transcript_does_not_block(self):
        stop({"hook_event_name": "Stop", "session_id": "claim-test", "cwd": self.temp.name,
              "transcript_path": str(Path(self.temp.name) / "none.jsonl"),
              "last_assistant_message": "limit reached"})
        self.assertIsNone(output.OUTPUT.get("decision"))


if __name__ == "__main__":
    unittest.main()
