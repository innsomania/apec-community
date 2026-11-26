import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_all_checks as rac
from apec_lock import heavy_lock

PY = sys.executable


def fake(name, code, **kw):
    return rac.Step(name, (PY, "-c", code), **kw)


def run_main(steps):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = rac.main(steps)
    return code, buf.getvalue()


class RunAllChecksTests(unittest.TestCase):
    def test_pass_and_failure_exit_codes_and_all_steps_run(self):
        code, out = run_main([fake("a", "pass"), fake("b", "pass")])
        self.assertEqual(code, 0)
        self.assertNotIn("FAIL", out)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "ran"
            code, out = run_main([fake("bad", "raise SystemExit(3)"),
                                  fake("later", f"open({str(marker)!r}, 'w').close()")])
            self.assertNotEqual(code, 0)
            self.assertTrue(marker.exists())
        self.assertIn("FAIL", out)
        self.assertIn("PASS", out)

    def test_missing_tool_result_and_empty_runs_fail(self):
        step = rac.Step("ghost", ("no-such-tool-xyz",), tool="no-such-tool-xyz")
        with mock.patch.object(rac, "find_tool", return_value=None):
            code, out = run_main([step])
        self.assertNotEqual(code, 0)
        self.assertIn("not found", out)

        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertIsNone(rac.find_tool("no-such-tool-xyz"))

        code, out = run_main([fake("silent", "pass", result_file="x.json")])
        self.assertNotEqual(code, 0)
        self.assertIn("no result", out)

        step = rac.Step("w", (PY, "-c", "import sys; open(sys.argv[1], 'w').write('{}')", "{out}/x.json"),
                        result_file="x.json")
        self.assertEqual(run_main([step])[0], 0)

        code, _ = run_main([fake("empty", "print('nothing')", result_pattern=r"Ran [1-9]\d* tests?")])
        self.assertNotEqual(code, 0)

        self.assertNotEqual(run_main([])[0], 0)

    def test_default_steps_order_and_tools(self):
        names = [s.name for s in rac.default_steps()]
        self.assertEqual(names, ["unittest", "live controls", "mutation check", "ruff", "mypy"])

    def test_main_holds_heavy_lock_while_steps_run(self):
        seen = []

        def spy(steps, cwd=rac.ROOT, env=None):
            with heavy_lock(0.2, "probe") as got:
                seen.append(got)
            return [("s", True, 0.0, "")]

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APEC_HEAVY_LOCK": str(Path(tmp) / "outer.lock")}):
                with mock.patch.object(rac, "run_all", spy):
                    code, _ = run_main([fake("a", "pass")])
                with heavy_lock(0.2, "after") as free:
                    self.assertTrue(free)
        self.assertEqual(code, 0)
        self.assertEqual(seen, [False])

    def test_child_steps_get_their_own_lock_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = str(Path(tmp) / "outer.lock")
            marker = Path(tmp) / "inner"
            code_str = f"import os; open({str(marker)!r}, 'w').write(os.environ['APEC_HEAVY_LOCK'])"
            with mock.patch.dict(os.environ, {"APEC_HEAVY_LOCK": outer}):
                code, _ = run_main([fake("env", code_str)])
                self.assertEqual(os.environ["APEC_HEAVY_LOCK"], outer)
            self.assertEqual(code, 0)
            inner = marker.read_text()
        self.assertNotEqual(inner, outer)
        self.assertTrue(inner.endswith("inner-heavy.lock"))


if __name__ == "__main__":
    unittest.main()
