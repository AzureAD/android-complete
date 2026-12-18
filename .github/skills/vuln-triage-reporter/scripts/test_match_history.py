# Copyright (c) Microsoft Corporation. All rights reserved.
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import match_history as mh

SCRIPT = Path(__file__).with_name("match_history.py")
INDEX = [
    {"icm_id": "100001", "vuln_type": "URL allowlist bypass", "repo": "common", "final_disposition": "fix",
     "linked_fix_pr_or_wi": "PR 1"},
    {"icm_id": "100002", "vuln_type": "exported activity caller validation", "repo": "broker"},
    {"icm_id": "100003", "vuln_type": "phishing"},
]


class MatchHistoryTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.index = self.dir / "index.csv"
        with self.index.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["icm_id", "vuln_type", "repo", "final_disposition",
                                               "linked_fix_pr_or_wi"])
            w.writeheader()
            w.writerows(INDEX)

    def packet(self, reported, **history):
        p = {"case": {"icm_id": "200000"}, "summary": {"reported": reported},
             "product": {"components": ["webview"], "repos": [{"name": "common"}]}, "history": history}
        path = self.dir / "packet.json"
        path.write_text(json.dumps(p), encoding="utf-8")
        return path

    def run_cli(self, path, *extra):
        out = subprocess.run([sys.executable, str(SCRIPT), str(path), "--index", str(self.index), *extra],
                             capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(out.stdout)

    def test_categorize_uses_ordered_rules(self):
        self.assertEqual(mh.categorize("Redirect URI allowlist bypass"), "url-allowlist")
        self.assertEqual(mh.categorize("Binder caller spoofing"), "ipc-caller-identity")
        self.assertEqual(mh.categorize("something new"), "uncategorized")

    def test_top_candidate_shares_category_and_repo_and_is_not_proof(self):
        out = self.run_cli(self.packet("Loose redirect allowlist lets an attacker URL through"))
        self.assertEqual(out["category"], "url-allowlist")
        top = out["candidates"][0]
        self.assertEqual(top["icm_id"], "100001")
        self.assertFalse(top["proven_same_root_cause"])
        self.assertEqual(top["prior_fix_ref"], "PR 1")
        self.assertIn("same repo or component", top["matched_on"])
        self.assertNotIn("100003", [c["icm_id"] for c in out["candidates"]])

    def test_write_keeps_existing_proof_and_never_sets_searched(self):
        path = self.packet("redirect allowlist", candidates=[
            {"icm_id": "100001", "proven_same_root_cause": True, "evidence_ref": "notes.md"}])
        self.run_cli(path, "--write")
        history = json.loads(path.read_text(encoding="utf-8"))["history"]
        kept = next(c for c in history["candidates"] if c["icm_id"] == "100001")
        self.assertTrue(kept["proven_same_root_cause"])
        self.assertEqual(kept["evidence_ref"], "notes.md")
        self.assertNotIn("searched", history)


if __name__ == "__main__":
    unittest.main()
