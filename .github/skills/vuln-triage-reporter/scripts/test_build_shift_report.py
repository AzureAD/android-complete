# Copyright (c) Microsoft Corporation. All rights reserved.
"""Synthetic tests for the shift report generator (inbox + case pages + progress)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("build_shift_report.py")


def packet(icm, state=None, owner="on-call engineer", progress=None, **summary):
    p = {"schema_version": 1, "case": {"icm_id": icm, "filed_tier": "Important"},
         "product": {"components": ["common"]},
         "summary": {"title": f"Case {icm}", "reported": "A local app can open an internal screen.",
                     "answer": "Fix it.", "actions": [{"action": "Review the PR", "owner": owner}], **summary}}
    if state:
        p["disposition"] = {"state": state}
    if progress:
        p["progress"] = progress
    return p


class ShiftReportTests(unittest.TestCase):
    def setUp(self):
        self.shift = Path(self.enterContext(tempfile.TemporaryDirectory())) / "2026-01-07_to_2026-01-14"
        (self.shift / "packets").mkdir(parents=True)

    def write(self, *packets, raw=None):
        for p in packets:
            (self.shift / "packets" / f"{p['case']['icm_id']}.json").write_text(json.dumps(p), encoding="utf-8")
        if raw is not None:
            (self.shift / "packets" / "bad.json").write_text(raw, encoding="utf-8")

    def run_report(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), str(self.shift)],
                              capture_output=True, text=True, encoding="utf-8")
        return proc.returncode, proc

    def read(self, name):
        return (self.shift / "report" / name).read_text(encoding="utf-8")

    def test_inbox_counts_states_groups_cases_and_links_case_pages(self):
        self.write(packet("100001", "fix"), packet("100002", "no-fix"),
                   packet("100003", "duplicate", owner="parent case owner"),
                   packet("100004", "blocked", owner="device lab"),
                   packet("100005", progress={"current_step": "history", "waiting_on": "routing map"}))
        code, _ = self.run_report()
        self.assertEqual(code, 0)
        index = self.read("index.html")
        for label in ("Fix", "No fix", "Duplicate", "Blocked"):
            self.assertIn(f"<b>1</b><span>{label}</span>", index)
        self.assertIn("Needs you <span class=\"n\">(2)</span>", index)
        self.assertIn("Waiting on others <span class=\"n\">(2)</span>", index)
        self.assertIn("In progress <span class=\"n\">(1)</span>", index)
        self.assertIn("Step 4/9: History, waiting on routing map", index)
        for icm in ("100001", "100002", "100003", "100004", "100005"):
            self.assertIn(f'href="case-{icm}.html"', index)
            self.assertTrue((self.shift / "report" / f"case-{icm}.html").is_file())

    def test_case_page_escapes_text_and_tracks_progress(self):
        self.write(packet("100001", "no-fix", reported="<script>alert(1)</script>",
                          progress={"current_step": "closure"}))
        self.run_report()
        page = self.read("case-100001.html")
        self.assertNotIn("<script>alert(1)", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn('<li class="skip"><b>Fix and PR</b><small>not needed</small></li>', page)
        self.assertIn('<span class="ph-deliver done">Deliver</span>', page)
        self.assertLess(page.index("What's reported"), page.index("Our answer"))

        self.write(packet("100001", progress={"current_step": "investigate"}))
        self.run_report()
        page = self.read("case-100001.html")
        self.assertIn('<li class="now" aria-current="step">Investigate</li>', page)
        self.assertIn('<span class="sr">Done: </span>History</span></li>', page)
        self.assertIn('<span class="ph-gather done">Gather</span>', page)
        self.assertIn('<span class="ph-analyze now">Analyze</span>', page)

        self.write(packet("100001", progress={"current_step": "materials", "waiting_on": "bundle password"}))
        self.run_report()
        self.assertIn('<li class="now wait" aria-current="step">Materials<small>waiting</small></li>',
                      self.read("case-100001.html"))

    def test_missing_fields_show_a_visible_gap_and_poa_needs_confirmation(self):
        p = packet("100001", "fix", poa={"fix_plan": "Ship behind a flight."})
        del p["summary"]["reported"]
        self.write(p)
        self.run_report()
        page = self.read("case-100001.html")
        self.assertIn('<span class="gap">not recorded</span>', page)
        self.assertIn("Ship behind a flight.", page)
        self.assertEqual(page.count("needs human confirmation"), 3)

    def test_blocked_page_shows_missing_input_and_owner(self):
        p = packet("100001", "blocked")
        p["disposition"].update(missing_input="Device result for channel B", owner="device lab")
        self.write(p)
        self.run_report()
        page = self.read("case-100001.html")
        self.assertIn("Device result for channel B", page)
        self.assertNotIn("Our answer", page)

    def test_unreadable_packets_are_reported_not_rendered(self):
        self.write(packet("100001", "fix"), raw="{not json")
        code, proc = self.run_report()
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(proc.stdout)["cases"], 1)
        self.assertIn("bad.json", proc.stdout)

    def test_refuses_to_write_inside_a_git_checkout(self):
        (self.shift.parent / ".git").write_text("marker", encoding="utf-8")
        code, proc = self.run_report()
        self.assertEqual(code, 1)
        self.assertFalse((self.shift / "report").exists())


if __name__ == "__main__":
    unittest.main()
