# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Source-root discovery: any checkout location, and sessions running in a git worktree."""

import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import preflight


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ResolveRootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.main = base / "Repos" / "android-complete"
        self.main.mkdir(parents=True)
        git("init", "-q", cwd=self.main)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init",
            cwd=self.main)
        git("worktree", "add", "-q", str(base / "wt"), cwd=self.main)
        self.worktree = base / "wt"
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        os.environ.pop("VULN_TRIAGE_SOURCE_ROOT", None)
        self.addCleanup(env.stop)
        missing = mock.patch.object(preflight, "DEFAULT_ROOT", base / "absent")
        missing.start()
        self.addCleanup(missing.stop)

    def tearDown(self):
        git("worktree", "remove", "--force", str(self.worktree), cwd=self.main)
        self.tmp.cleanup()

    def populate(self, root):
        for module, source in preflight.REQUIRED_SUBMODULES:
            checkout = root / module
            directory = checkout / source
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "Fixture.java").write_text("class Fixture {}", encoding="utf-8")
            if not (checkout / ".git").exists():
                git("init", "-q", cwd=checkout)
            git("add", source, cwd=checkout)

    def mark_integration(self, root):
        (root / "settings.gradle").write_text("", encoding="utf-8")
        skill = root / ".github" / "skills" / "vuln-triage-reporter" / "SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text("", encoding="utf-8")

    def test_worktree_session_uses_its_populated_main_checkout(self):
        self.populate(self.main)
        root, how = preflight.resolve_root(starts=[self.worktree])
        self.assertEqual(root, self.main)
        self.assertIn("main checkout", how)

    def test_populated_worktree_is_used_directly(self):
        self.populate(self.worktree)
        root, how = preflight.resolve_root(starts=[self.worktree])
        self.assertEqual(root, self.worktree)
        self.assertIn("current checkout", how)

    def test_checkout_outside_default_location_is_found(self):
        self.populate(self.main)
        self.mark_integration(self.main)
        fallback = self.worktree
        self.populate(fallback)
        self.assertEqual(preflight.resolve_root(starts=[self.main / "common" / "common" / "src", fallback]),
                         (self.main, "found automatically: current checkout"))

    def test_skill_checkout_is_not_reported_as_a_worktree_fallback(self):
        self.populate(self.main)
        unrelated = self.main.parent / "unrelated"
        unrelated.mkdir()
        git("init", "-q", cwd=unrelated)
        self.assertEqual(preflight.resolve_root(starts=[unrelated, self.main]),
                         (self.main, "found automatically: skill's checkout"))

    def test_partial_worktree_uses_same_source_requirement_for_discovery_and_gate(self):
        self.populate(self.main)
        for module, source in preflight.REQUIRED_SUBMODULES:
            residual = self.worktree / module / source
            residual.mkdir(parents=True, exist_ok=True)
            (residual / "build.gradle").write_text("", encoding="utf-8")
        git("init", "-q", cwd=self.worktree / "common")
        result = preflight.resolve_root(starts=[self.worktree])
        self.assertEqual(result[0], self.main)
        report = preflight.Report()
        preflight.check_submodules(self.worktree, report)
        self.assertEqual(len(report.failed), len(preflight.REQUIRED_SUBMODULES))
        shared_source = self.main / "common" / "common4j" / "src" / "main" / "Fixture.java"
        shared_source.unlink()
        self.assertFalse(preflight.populated(self.main))

    def test_fallback_reports_module_paths_branches_and_full_commits(self):
        self.populate(self.main)
        expected = {}
        for module, _ in preflight.REQUIRED_SUBMODULES:
            if module in expected:
                continue
            checkout = self.main / module
            git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "source", cwd=checkout)
            branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=checkout, text=True).strip()
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
            expected[module] = f"{checkout} | branch={branch} | commit={commit}"
        stream = io.StringIO()
        preflight.describe_main_checkout(self.main, preflight.Report(), stream=stream)
        lines = stream.getvalue().splitlines()
        self.assertIn("Module source is being read from the main checkout", lines[0])
        self.assertCountEqual([line.strip() for line in lines[1:]], expected.values())

    def test_explicit_root_and_environment_win(self):
        self.populate(self.main)
        chosen = self.main / "chosen"
        self.assertEqual(preflight.resolve_root(str(chosen), starts=[self.main])[0], chosen)
        with mock.patch.dict(os.environ, {"VULN_TRIAGE_SOURCE_ROOT": str(self.worktree)}):
            self.assertEqual(preflight.resolve_root(starts=[self.main]),
                             (self.worktree, "$VULN_TRIAGE_SOURCE_ROOT"))

    def test_unpopulated_worktree_check_names_the_main_checkout(self):
        self.populate(self.main)
        rep = preflight.Report()
        preflight.check_worktree(self.worktree, rep)
        self.assertEqual(rep.items[0]["status"], "FAIL")
        self.assertIn(str(self.main), rep.items[0]["fix"])


if __name__ == "__main__":
    unittest.main()
