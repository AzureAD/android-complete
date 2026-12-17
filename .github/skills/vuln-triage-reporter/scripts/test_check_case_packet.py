# Copyright (c) Microsoft Corporation. All rights reserved.
"""Synthetic regression tests for the one-go case packet readiness and closure gates."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_case_packet.py")
BUILDER = Path(__file__).with_name("build_case_packet.py")

READY_PACKET = {
    "schema_version": 1,
    "case": {"icm_id": "100001", "severity": 3, "filed_tier": "Important",
             "created": "2026-01-05", "owning_team": "team-placeholder"},
    "submission": {"claims": [{"id": "C1"}, {"id": "C2"}], "affected_version": "1.0.0",
                   "poc_source_available": True},
    "product": {"track": "authenticator", "components": ["authenticator"],
                "repos": [{"name": "authenticator", "branch": "main"}]},
    "code_state": {"preflight": "PASS",
                   "repos": [{"name": "authenticator", "head_sha": "abc1234",
                              "remote_ok": True, "pins_consistent": True}]},
    "shipping": {"in_current_release": True},
    "history": {"searched": True,
                "candidates": [{"icm_id": "100000", "proven_same_root_cause": False}]},
    "closure_rules": {"documented": True},
    "tracking": {"work_item": "WI-placeholder"},
    "ownership": {"escalation_contact": "track-owner-placeholder"},
    "summary": {"reported": "A local app could reach an internal screen.",
                "answer": "Fix it; the gap is confirmed in source.",
                "actions": [{"action": "Review the PR", "owner": "reviewers"}]},
}


class CasePacketTests(unittest.TestCase):
    def run_check(self, packet, *flags):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "packet.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(packet, f)
            proc = subprocess.run([sys.executable, SCRIPT, path, "--json", *flags],
                                  capture_output=True, text=True, encoding="utf-8")
        return proc.returncode, json.loads(proc.stdout)

    def packet(self, **disposition):
        p = copy.deepcopy(READY_PACKET)
        if disposition:
            p["disposition"] = disposition
        return p

    def test_complete_packet_is_ready(self):
        code, out = self.run_check(self.packet())
        self.assertEqual((code, out["status"], out["asks"]), (0, "READY", []))

    def test_missing_fields_block_with_precise_asks(self):
        p = self.packet()
        del p["submission"]["claims"]
        p["product"]["track"] = "server"
        code, out = self.run_check(p)
        self.assertEqual((code, out["status"]), (2, "BLOCKED"))
        self.assertTrue(any(a.startswith("submission.claims") for a in out["asks"]))
        self.assertTrue(any("not one of" in a for a in out["asks"]))

    def test_stale_environment_blocks(self):
        p = self.packet()
        p["code_state"]["preflight"] = "FAIL"
        p["code_state"]["repos"][0]["pins_consistent"] = False
        _, out = self.run_check(p)
        self.assertTrue(any("must PASS" in a for a in out["asks"]))
        self.assertTrue(any("pin mismatch" in a for a in out["asks"]))

    def test_unknown_shipping_and_closure_rules_warn_not_block(self):
        p = self.packet()
        p["shipping"]["in_current_release"] = None
        p["closure_rules"]["documented"] = False
        code, out = self.run_check(p)
        self.assertEqual(code, 0)
        self.assertEqual(len(out["warnings"]), 2)

    def test_fix_requires_verified_prs_and_all_claims(self):
        p = self.packet(state="fix", claims={"C1": "fix"}, evidence_refs=["ref"],
                        prs=[{"url": "pr-1", "tests_passed": True, "flight_on_off_verified": False,
                              "safety_sweep_passed": True}])
        code, out = self.run_check(p, "--closure")
        self.assertEqual((code, out["status"]), (2, "INCOMPLETE"))
        self.assertTrue(any("claims[C2]" in a for a in out["asks"]))
        self.assertTrue(any("flight_on_off_verified" in a for a in out["asks"]))

        p["disposition"]["claims"]["C2"] = "no-fix"
        p["disposition"]["prs"][0]["flight_on_off_verified"] = True
        self.assertEqual(self.run_check(p, "--closure")[0], 0)

    def test_duplicate_needs_proof_not_similarity(self):
        p = self.packet(state="duplicate", canonical_icm="100000", verified_at_sha="abc1234",
                        claims={"C1": "duplicate", "C2": "duplicate"}, evidence_refs=["ref"])
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("similarity is not proof" in a for a in out["asks"]))

        p["history"]["candidates"][0]["proven_same_root_cause"] = True
        self.assertEqual(self.run_check(p, "--closure")[0], 0)

    def test_no_fix_needs_rationale(self):
        p = self.packet(state="no-fix", claims={"C1": "no-fix", "C2": "out-of-scope"}, evidence_refs=["ref"])
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("rationale_ref" in a for a in out["asks"]))

    def test_claim_needing_fix_cannot_close_without_pr(self):
        p = self.packet(state="no-fix", claims={"C1": "fix", "C2": "no-fix"},
                        evidence_refs=["ref"], rationale_ref="ref")
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("cannot close the case" in a for a in out["asks"]))

    def test_fix_claim_must_be_a_submitted_claim(self):
        p = self.packet(state="fix", claims={"C1": "no-fix", "C2": "no-fix", "X": "fix"},
                        evidence_refs=["ref"], prs=[{"url": "pr-1", "tests_passed": True,
                                                     "flight_on_off_verified": True,
                                                     "safety_sweep_passed": True}])
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("outcome 'fix'" in a for a in out["asks"]))

    def test_case_page_needs_summary_and_action_owners(self):
        p = self.packet(state="no-fix", claims={"C1": "no-fix", "C2": "no-fix"},
                        evidence_refs=["ref"], rationale_ref="ref")
        self.assertEqual(self.run_check(p, "--closure")[0], 0)
        del p["summary"]["reported"]
        p["summary"]["actions"].append({"action": "Set a release date"})
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any(a.startswith("summary.reported") for a in out["asks"]))
        self.assertTrue(any("summary.actions[1]" in a for a in out["asks"]))

    def test_blocked_is_never_a_resolution(self):
        p = self.packet(state="blocked", missing_input="x", owner="y", partial_evidence_ref="z")
        code, out = self.run_check(p, "--closure")
        self.assertEqual(code, 0)
        self.assertTrue(any("not a resolution" in w for w in out["warnings"]))
        del p["disposition"]["owner"]
        self.assertEqual(self.run_check(p, "--closure")[0], 2)

    def test_unreadable_packet_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("[1, 2]")
            proc = subprocess.run([sys.executable, SCRIPT, path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)

    def test_readiness_requires_repo_state_and_true_booleans(self):
        p = self.packet()
        del p["code_state"]["repos"]
        _, out = self.run_check(p)
        self.assertTrue(any(a.startswith("code_state.repos") for a in out["asks"]))

        for field in ("remote_ok", "pins_consistent"):
            for value in (None, "true", 1):
                p = self.packet()
                p["code_state"]["repos"][0][field] = value
                with self.subTest(field=field, value=value):
                    _, out = self.run_check(p)
                    self.assertTrue(any(f".{field}:" in a for a in out["asks"]))
        for value in (None, "false", 0):
            p = self.packet()
            p["history"]["searched"] = value
            with self.subTest(searched=value):
                _, out = self.run_check(p)
                self.assertTrue(any(a.startswith("history.searched") for a in out["asks"]))

    def test_malformed_packets_ask_instead_of_crashing(self):
        cases = [
            ("readiness", lambda p: p["code_state"].update(repos=["authenticator"]), "code_state.repos[0]"),
            ("readiness", lambda p: p["product"].update(track=["broker"]), "product.track"),
            ("readiness", lambda p: p["submission"].update(claims={"id": "C1"}), "submission.claims"),
            ("closure", lambda p: p.update(disposition=["fix"]), "disposition"),
            ("closure", lambda p: p.update(disposition={"state": "fix", "claims": ["C1"]}), "disposition.claims"),
            ("closure", lambda p: p.update(disposition={"state": "fix", "claims": {"C1": "fix"},
                                                        "prs": ["https://example.invalid/pr/1"]}),
             "disposition.prs[0]"),
            ("closure", lambda p: (p.update(disposition={"state": "duplicate", "canonical_icm": "100000",
                                                         "claims": {"C1": "duplicate", "C2": "duplicate"}}),
                                   p["history"].update(candidates=["100000"])), "similarity is not proof"),
        ]
        for mode, mutate, expected in cases:
            p = self.packet()
            mutate(p)
            with self.subTest(mode=mode, expected=expected):
                code, out = self.run_check(p, *(["--closure"] if mode == "closure" else []))
                self.assertEqual(code, 2)
                self.assertTrue(any(a.startswith(expected) or expected in a for a in out["asks"]))

    def test_duplicate_claim_ids_block(self):
        p = self.packet()
        p["submission"]["claims"] = [{"id": "C1"}, {"id": "C1"}]
        _, out = self.run_check(p)
        self.assertTrue(any("duplicate claim id" in a for a in out["asks"]))

    def test_closure_needs_claims_and_matching_no_fix_outcome(self):
        p = self.packet(state="no-fix", claims={}, evidence_refs=["ref"], rationale_ref="ref")
        p["submission"]["claims"] = []
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("at least one claim with an outcome" in a for a in out["asks"]))

        p = self.packet(state="no-fix", claims={"C1": "duplicate", "C2": "duplicate"},
                        evidence_refs=["ref"], rationale_ref="ref")
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("'no-fix' or 'out-of-scope'" in a for a in out["asks"]))

    def test_duplicate_claim_needs_proof_under_any_state(self):
        p = self.packet(state="no-fix", claims={"C1": "no-fix", "C2": "duplicate"},
                        evidence_refs=["ref"], rationale_ref="ref")
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any(a.startswith("disposition.canonical_icm") for a in out["asks"]))
        self.assertTrue(any(a.startswith("disposition.verified_at_sha") for a in out["asks"]))

        p["disposition"].update(canonical_icm="100000", verified_at_sha="abc1234")
        p["history"]["candidates"][0]["proven_same_root_cause"] = True
        self.assertEqual(self.run_check(p, "--closure")[0], 0)

    def test_work_item_warns_at_readiness_and_is_required_for_fix(self):
        p = self.packet()
        del p["tracking"]["work_item"]
        code, out = self.run_check(p)
        self.assertEqual(code, 0)
        self.assertTrue(any("no work item" in w for w in out["warnings"]))

        p["disposition"] = {"state": "fix", "claims": {"C1": "fix", "C2": "no-fix"}, "evidence_refs": ["ref"],
                            "prs": [{"url": "pr-1", "tests_passed": True, "flight_on_off_verified": True,
                                     "safety_sweep_passed": True}]}
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any(a.startswith("tracking.work_item") for a in out["asks"]))

        p["disposition"] = {"state": "no-fix", "claims": {"C1": "no-fix", "C2": "out-of-scope"},
                            "evidence_refs": ["ref"], "rationale_ref": "ref"}
        self.assertEqual(self.run_check(p, "--closure")[0], 0)


class IcMIntakeTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.workspace = Path(workspace)
        self.shift = self.workspace / "msrc" / "2026-01-07_to_2026-01-14"
        self.packet_path = self.shift / "packets" / "100001.json"
        self.bundle_path = self.shift / "_intake" / "100001" / "bundle.zip"
        self.incident = {
            "id": 100001,
            "severity": 3,
            "createdDate": "2026-01-08T14:30:00Z",
            "owningTeamName": "team-placeholder",
            "assignedTo": 7001,
            "summary": "Do not copy this text",
            "contactAlias": "do-not-copy",
            "customFields": [{
                "Name": "MsrcCaseDetails",
                "StringValue": json.dumps({
                    "CaseNumber": 2001, "ParentCaseNumber": 2000,
                    "ResolveBy": "3/25/2026 11:19:59 PM", "Title": "Do not copy this text",
                }),
            }],
        }

    def build(self, *flags):
        return subprocess.run(
            [sys.executable, str(BUILDER), "100001", "--date", "2026-01-08", *flags],
            input=json.dumps(self.incident), capture_output=True, text=True, encoding="utf-8",
            env=dict(os.environ, VULN_TRIAGE_WORKSPACE=str(self.workspace)),
        )

    def recheck(self):
        proc = subprocess.run([sys.executable, SCRIPT, str(self.packet_path), "--json"],
                              capture_output=True, text=True, encoding="utf-8")
        return proc.returncode, json.loads(proc.stdout)

    def test_live_shape_yields_private_partial_packet_and_actionable_handoff(self):
        proc = self.build("--discussion-entry-id", "entry-001")
        result = json.loads(proc.stdout)
        self.assertEqual((proc.returncode, result["status"], result["handoff_owner"]),
                         (2, "BLOCKED", "on-call engineer"))
        self.assertTrue(Path(result["packet"]).samefile(self.packet_path))
        self.assertTrue(any(ask.startswith("submission.bundle_ref:") for ask in result["asks"]))
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        self.assertEqual(packet["case"], {
            "icm_id": "100001", "msrc_case_id": "2001", "severity": 3,
            "created": "2026-01-08T14:30:00Z", "due": "3/25/2026 11:19:59 PM",
            "owning_team": "team-placeholder", "assignee_id": "7001", "parent_msrc_case_id": "2000",
        })
        self.assertEqual(packet["submission"], {"discussion_entry_id": "entry-001"})
        self.assertNotIn("Do not copy", self.packet_path.read_text(encoding="utf-8"))

    def test_bundle_and_verified_inputs_reach_ready_but_stale_reference_blocks(self):
        self.bundle_path.parent.mkdir(parents=True)
        self.bundle_path.write_bytes(b"opaque synthetic handoff")
        self.assertEqual(self.build().returncode, 2)  # Presence alone cannot make intake ready.
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        bundle_ref = "_intake/100001/bundle.zip"
        self.assertEqual(packet["submission"]["bundle_ref"], bundle_ref)
        for field in ("product", "code_state", "shipping", "history", "closure_rules",
                      "tracking", "ownership"):
            packet[field] = READY_PACKET[field]
        packet["case"]["filed_tier"] = "Important"
        packet["submission"].update(READY_PACKET["submission"])
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        self.assertEqual(self.recheck()[0], 0)

        packet["submission"]["bundle_ref"] = "_intake/100002/bundle.zip"
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        self.assertEqual(self.recheck()[0], 2)
        packet["submission"]["bundle_ref"] = bundle_ref
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        self.bundle_path.unlink()
        code, result = self.recheck()
        self.assertEqual((code, result["status"]), (2, "BLOCKED"))
        self.assertTrue(any(ask.startswith("submission.bundle_ref:") for ask in result["asks"]))

    def test_mismatched_id_and_malformed_msrc_metadata_are_errors_without_a_packet(self):
        self.incident["id"] = 100002
        proc = self.build()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("does not match", proc.stderr)
        self.incident["id"] = 100001
        self.incident["customFields"][0]["StringValue"] = "{not JSON"
        proc = self.build()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("invalid JSON", proc.stderr)
        self.assertNotIn("{not JSON", proc.stderr)
        self.assertFalse(self.packet_path.exists())

    def test_missing_msrc_case_number_is_blocked_not_guessed(self):
        self.incident.pop("customFields")
        proc = self.build()
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(any(ask.startswith("case.msrc_case_id:") for ask in json.loads(proc.stdout)["asks"]))

    def test_existing_packet_is_not_overwritten(self):
        self.packet_path.parent.mkdir(parents=True)
        self.packet_path.write_bytes(b"existing evidence")
        proc = self.build()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("left unchanged", proc.stderr)
        self.assertEqual(self.packet_path.read_bytes(), b"existing evidence")

    def test_workspace_inside_a_git_worktree_is_rejected(self):
        (self.workspace / ".git").write_text("worktree marker", encoding="utf-8")
        proc = self.build()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("outside Git", proc.stderr)
        self.assertFalse(self.packet_path.exists())


if __name__ == "__main__":
    unittest.main()
