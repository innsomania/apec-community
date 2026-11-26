import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAPS = [ROOT / "AGENTS.md", ROOT / "md" / "hooks.md"]
SOURCES = [ROOT / "controls" / "claude-code" / "hooks" / "apec_verify_hook.py", ROOT / "install.py",
           ROOT / "controls" / "apec_worker.py",
           # Modular package files
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "classify.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "snapshot.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "state.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "review.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "guard.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "baseline.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "stop.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "main.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "types.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "grant.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "rules_check.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "background_check.py",
           ROOT / "controls" / "claude-code" / "hooks" / "apec_verify" / "notify.py",
]


class ProjectMapTests(unittest.TestCase):
    """A stale map sends every session to the wrong place, so it must name only what exists."""

    def test_maps_stay_short_and_claude_imports_them(self):
        for m in MAPS:
            self.assertLessEqual(len(m.read_text().split()), 300, m)
        self.assertEqual((ROOT / "CLAUDE.md").read_text().strip(), "@AGENTS.md")

    def test_every_named_path_function_and_constant_exists(self):
        text = "".join(m.read_text() for m in MAPS)
        paths = [p for p in re.findall(r"`([^`\s]+)`", text) if "/" in p or re.search(r"\.\w+$", p)]
        self.assertTrue(paths)
        for path in paths:
            if "*" in path:
                self.assertTrue(list(ROOT.glob(path)), path)
            else:
                self.assertTrue((ROOT / path).exists(), path)
        code = "".join(source.read_text() for source in SOURCES)
        for name in re.findall(r"`(\w+)\(\)`", text):
            self.assertIn(f"def {name}(", code, name)
        for name in re.findall(r"`([A-Z][A-Z_]+)`", text):
            self.assertRegex(code, rf"\n{name}(: [^=\n]+)? = ", name)


if __name__ == "__main__":
    unittest.main()
