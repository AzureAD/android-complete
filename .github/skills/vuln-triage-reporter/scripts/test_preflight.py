# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Source-root discovery: any checkout location, and sessions running in a git worktree."""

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
        for module, _ in preflight.REQUIRED_SUBMODULES:
            (root / module).mkdir(parents=True, exist_ok=True)
            (root / module / "build.gradle").write_text("", encoding="utf-8")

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
        root, _ = preflight.resolve_root(starts=[self.main / "common"])
        self.assertEqual(root, self.main)

    def test_skill_checkout_is_not_reported_as_a_worktree_fallback(self):
        self.populate(self.main)
        git("init", "-q", cwd=self.main / "common")
        self.assertEqual(preflight.resolve_root(starts=[self.main / "common", self.main]),
                         (self.main, "found automatically: skill's checkout"))

    def test_explicit_root_and_environment_win(self):
        self.populate(self.main)
        self.assertEqual(preflight.resolve_root("X:/chosen", starts=[self.main])[0], Path("X:/chosen"))
        with mock.patch.dict(os.environ, {"VULN_TRIAGE_SOURCE_ROOT": "Y:/env"}):
            self.assertEqual(preflight.resolve_root(starts=[self.main]),
                             (Path("Y:/env"), "$VULN_TRIAGE_SOURCE_ROOT"))

    def test_unpopulated_worktree_check_names_the_main_checkout(self):
        self.populate(self.main)
        rep = preflight.Report()
        preflight.check_worktree(self.worktree, rep)
        self.assertEqual(rep.items[0]["status"], "FAIL")
        self.assertIn(str(self.main), rep.items[0]["fix"])


if __name__ == "__main__":
    unittest.main()
