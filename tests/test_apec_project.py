"""Project setup tool checks; every project is a disposable temporary folder."""

import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "apec_project", Path(__file__).resolve().parents[1] / "controls" / "apec_project.py")
project = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(project)


class APECProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "update 1"
        self.apec = Path(self.temp.name) / "apec home"  # never the real ~/.apec
        environment = patch.dict(os.environ, {"APEC_HOME": str(self.apec)})
        environment.start()
        self.addCleanup(environment.stop)
        (self.root / "store" / "src").mkdir(parents=True)
        (self.root / "store" / "src" / "page.tsx").write_text("export default 1\n")
        (self.root / "row").mkdir()
        (self.root / "row" / "index.html").write_text("<html>original</html>\n")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout

    def check_init_creates_repository_settings_and_baseline(self):
        # apec_project runs this through a shell; the interpreter's path can contain spaces.
        verify = f"{shlex.quote(sys.executable)} -c 'print(1)'"
        result = project.init(self.root, ["store/src/"], verify, 60, True,
                              ["row/", "store/node_modules/"])
        self.assertTrue(result["git_initialized"])
        self.assertEqual(result["verify_exit_code"], 0)
        self.assertEqual(json.loads((self.root / ".apec/scope.json").read_text()), {"allow": ["store/src/"]})
        self.assertTrue((self.root / ".apec/review.json").is_file())
        self.assertIn("row/", (self.root / ".gitignore").read_text())
        self.assertEqual(self.git("status", "--porcelain"), "")
        tracked = self.git("ls-files")
        self.assertIn("store/src/page.tsx", tracked)
        self.assertNotIn("row/index.html", tracked)

    def check_init_preserves_existing_repository_changes(self):
        self.git("init", "-q")
        self.git("add", "store/src/page.tsx", "row/index.html")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "base")
        page = self.root / "store/src/page.tsx"
        page.write_text("staged user change\n")
        self.git("add", "store/src/page.tsx")
        page.write_text("later unstaged user change\n")
        untracked = self.root / "personal.txt"
        untracked.write_text("keep this file\n")
        (self.root / ".gitignore").write_text("existing-ignore/\n")
        head_before = self.git("rev-parse", "HEAD")
        index_before = self.git("diff", "--cached", "--binary")
        result = project.init(self.root, ["store/src/"], "true", 60, True, ["row/"])

        self.assertFalse(result["git_initialized"])
        self.assertEqual(result["verify_exit_code"], 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertEqual(self.git("diff", "--cached", "--binary"), index_before)
        self.assertEqual(page.read_text(), "later unstaged user change\n")
        self.assertEqual(untracked.read_text(), "keep this file\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "store/src/page.tsx\n")
        self.assertTrue((self.root / ".apec/verify.json").is_file())
        self.assertIn("existing-ignore/", (self.root / ".gitignore").read_text())
        self.assertIn("row/", (self.root / ".gitignore").read_text())
        self.assertIn(".apec/", self.git("status", "--porcelain"))

    def check_init_preserves_an_existing_unborn_repository_index(self):
        self.git("init", "-q")
        self.git("add", "store/src/page.tsx")
        staged_before = self.git("diff", "--cached", "--binary")
        result = project.init(self.root, ["store/src/"], "true", 60, False, [])

        self.assertFalse(result["git_initialized"])
        self.assertEqual(self.git("diff", "--cached", "--binary"), staged_before)
        self.assertFalse((self.root / ".apec/review.json").exists())
        self.assertTrue((self.root / ".apec/apec.json").is_file())
        self.assertIn(".apec/", self.git("status", "--porcelain"))

    def check_failing_verify_is_reported(self):
        result = project.init(self.root, ["store/src/"], f"{shlex.quote(sys.executable)} -c 'import sys; sys.exit(3)'", 60, False, [])
        self.assertEqual(result["verify_exit_code"], 3)
        self.assertFalse((self.root / ".apec/review.json").exists())

    def check_verify_runs_in_a_shell_and_reports_its_exit_code(self):
        for verify, code in (("true && false", 1), ("FOO=1 true", 0), ("apec-no-such-command-xyz", 127)):
            with self.subTest(verify=verify):
                root = Path(tempfile.mkdtemp(dir=self.temp.name))
                result = project.init(root, ["src/"], verify, 60, False, [])
                self.assertEqual(result["verify_exit_code"], code)

    def check_refuses_subfolder_of_another_repository_and_existing_settings(self):
        project.init(self.root, ["store/src/"], "true", 60, True, [])
        with self.assertRaises(ValueError):
            project.init(self.root, ["store/src/"], "true", 60, True, [])
        with self.assertRaises(ValueError):
            project.init(self.root / "store", ["src/"], "true", 60, True, [])

    def check_requires_scope_and_verify(self):
        with self.assertRaises(ValueError):
            project.init(self.root, [], "true", 60, True, [])
        with self.assertRaises(ValueError):
            project.init(self.root, ["store/src/"], "  ", 60, True, [])
        self.assertFalse((self.root / ".git").exists())

    def check_rejects_recursive_and_parent_scope_patterns(self):
        with self.assertRaises(ValueError):
            project.init(self.root, ["tests/**"], "true", 60, True, [])
        self.assertFalse((self.root / ".apec").exists())


    def release(self, name="one"):
        """A stand-in release; `current` is the stable link projects record."""
        (self.apec / "releases" / name).mkdir(parents=True)
        (self.apec / "releases" / name / "SKILL.md").write_text("skill")
        link = self.apec / "current"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(f"releases/{name}", target_is_directory=True)

    def check_manifest_points_at_the_release_link_and_reports_the_release(self):
        apec = self.root / ".apec"
        apec.mkdir()
        (apec / "verify.json").write_text('{"command": "true", "timeout": 60}')
        result = project.upgrade(str(self.root))
        manifest = json.loads((apec / "apec.json").read_text())
        self.assertEqual(manifest["source"], str(self.apec / "current"))
        self.assertTrue(result["release"].startswith("missing:"), result["release"])
        self.assertIn("install.py release", result["release"])
        self.release("one")
        entry = project.find_projects([str(self.root.parent)])[0]
        self.assertEqual(entry["release"], "ok")
        self.release("two")  # a later release keeps the same recorded path
        self.assertEqual(project.find_projects([str(self.root.parent)])[0]["release"], "ok")
        self.assertEqual(project.main(["list", str(self.root.parent)]), 0)

    def check_a_manifest_pointing_at_a_development_checkout_is_reported_stale(self):
        self.release("one")
        apec = self.root / ".apec"
        apec.mkdir()
        (apec / "apec.json").write_text(json.dumps({"source": str(project.SOURCE), "format": project.FORMAT}))
        entry = project.find_projects([str(self.root.parent)])[0]
        self.assertTrue(entry["current"])
        self.assertTrue(entry["release"].startswith("stale:"), entry["release"])
        self.assertEqual(project.main(["list", str(self.root.parent)]), 3)
        project.upgrade(str(self.root))
        self.assertEqual(project.find_projects([str(self.root.parent)])[0]["release"], "ok")

    def check_the_tool_run_from_a_release_uses_that_releases_home(self):
        self.release("one")
        copy = self.apec / "releases" / "one" / "controls"
        copy.mkdir()
        (copy / "apec_project.py").write_bytes((Path(project.__file__)).read_bytes())
        (self.apec / "releases" / "one" / ".apec-release.json").write_text("{}")
        (self.root / ".apec").mkdir()
        (self.root / ".apec" / "verify.json").write_text("{}")
        env = {k: v for k, v in os.environ.items() if k != "APEC_HOME"}
        done = subprocess.run([sys.executable, str(self.apec / "current" / "controls" / "apec_project.py"),
                               "upgrade", "--root", str(self.root)], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        source = Path(json.loads((self.root / ".apec" / "apec.json").read_text())["source"])
        self.assertEqual((source.parent.resolve(), source.name), (self.apec.resolve(), "current"))

    def check_init_writes_a_manifest_pointing_at_the_release_link(self):
        self.assertEqual(project.main(["init", "--root", str(self.root), "--allow", "row/",
                                       "--verify", "true", "--no-review"]), 0)
        manifest = json.loads((self.root / ".apec" / "apec.json").read_text())
        self.assertEqual(manifest, {"source": str(self.apec / "current"), "format": project.FORMAT})

    def check_upgrade_adds_the_manifest_and_never_touches_the_rules(self):
        apec = self.root / ".apec"
        apec.mkdir()
        rules = {"verify.json": '{"command": "true", "timeout": 60}', "scope.json": '{"allow": ["row/"]}',
                 "review.json": "{}"}
        for name, text in rules.items():
            (apec / name).write_text(text)
        self.assertEqual(project.find_projects([str(self.root.parent)])[0]["format"], 0)
        result = project.upgrade(str(self.root))
        self.assertEqual((result["from"], result["to"]), (0, project.FORMAT))
        self.assertEqual({name: (apec / name).read_text() for name in rules}, rules)
        self.assertTrue(project.find_projects([str(self.root.parent)])[0]["current"])

    def check_upgrade_refuses_a_newer_format_and_a_missing_folder(self):
        with self.assertRaises(ValueError):
            project.upgrade(str(self.root))
        (self.root / ".apec").mkdir()
        (self.root / ".apec" / "apec.json").write_text(json.dumps({"format": project.FORMAT + 1}))
        with self.assertRaises(ValueError):
            project.upgrade(str(self.root))

    def check_list_skips_dependency_folders(self):
        (self.root / "store" / "node_modules" / "pkg" / ".apec").mkdir(parents=True)
        (self.root / "row" / ".apec").mkdir()
        roots = [entry["root"] for entry in project.find_projects([str(self.root)])]
        self.assertEqual(roots, [str((self.root / "row").resolve())])

    def check_suggest_reads_every_stack_and_skips_placeholders(self):
        (self.root / "App.slnx").write_text("")
        (self.root / "package.json").write_text(json.dumps({"scripts": {
            "test": 'echo "Error: no test specified" && exit 1', "typecheck": "tsc", "build": "vite build"}}))
        (self.root / "yarn.lock").write_text("")
        (self.root / "docs").mkdir()
        proposal = project.suggest(str(self.root))
        self.assertEqual(proposal["kind"], "dotnet+node")
        self.assertEqual(proposal["verify"], "dotnet build && dotnet test && yarn run typecheck && yarn run build")
        self.assertEqual(proposal["allow"], ["docs/"])

    def check_suggest_without_build_files_proposes_no_command(self):
        self.assertEqual(project.suggest(str(self.root / "row"))["verify"], None)

    def run_each(self, *checks):
        """Run each check as its own subtest, on a fresh setUp."""
        for index, check in enumerate(checks):
            if index:
                self.setUp()
            with self.subTest(check=check.__name__):
                check()

    def test_init_sets_up_the_project_and_keeps_existing_git_state(self):
        self.run_each(
            self.check_init_creates_repository_settings_and_baseline,
            self.check_init_preserves_existing_repository_changes,
            self.check_init_preserves_an_existing_unborn_repository_index,
        )

    def test_verify_command_runs_in_a_shell_and_failures_are_reported(self):
        self.run_each(
            self.check_failing_verify_is_reported,
            self.check_verify_runs_in_a_shell_and_reports_its_exit_code,
        )

    def test_init_refuses_bad_input(self):
        self.run_each(
            self.check_refuses_subfolder_of_another_repository_and_existing_settings,
            self.check_requires_scope_and_verify,
            self.check_rejects_recursive_and_parent_scope_patterns,
        )

    def test_manifest_points_at_the_release_link(self):
        self.run_each(
            self.check_manifest_points_at_the_release_link_and_reports_the_release,
            self.check_a_manifest_pointing_at_a_development_checkout_is_reported_stale,
            self.check_init_writes_a_manifest_pointing_at_the_release_link,
        )

    def test_the_tool_run_from_a_release_uses_that_releases_home(self):
        self.run_each(
            self.check_the_tool_run_from_a_release_uses_that_releases_home,
        )

    def test_upgrade_adds_the_manifest_and_refuses_bad_state(self):
        self.run_each(
            self.check_upgrade_adds_the_manifest_and_never_touches_the_rules,
            self.check_upgrade_refuses_a_newer_format_and_a_missing_folder,
        )

    def test_list_skips_dependency_folders(self):
        self.run_each(
            self.check_list_skips_dependency_folders,
        )

    def test_suggest_proposes_verify_commands(self):
        self.run_each(
            self.check_suggest_reads_every_stack_and_skips_placeholders,
            self.check_suggest_without_build_files_proposes_no_command,
        )


if __name__ == "__main__":
    unittest.main()
