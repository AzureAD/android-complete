# Copyright (c) Microsoft Corporation. All rights reserved.
"""Synthetic regression tests for the one-go case packet readiness and closure gates."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_case_packet.py")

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
    "investigation": {
        "rungs": {r: {"status": "done", "ref": f"notes.md#{r}"} for r in (
            "bundle", "shipped_client_code", "service_source", "documented_contract", "standards",
            "history", "telemetry", "own_check", "challenger")},
        "claims": {c: {"verdict": "not-vulnerable", "confidence": "high", "deciding_evidence": "notes.md#c"}
                   for c in ("C1", "C2")},
        "explainer": {"summary": ["Plain answer."], "terms": [], "attack_walkthrough": "No step works."}},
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

    def test_closure_needs_exhausted_ladder_and_explainer(self):
        p = self.packet(state="no-fix", claims={"C1": "no-fix", "C2": "no-fix"},
                        evidence_refs=["ref"], rationale_ref="ref")
        inv = p.pop("investigation")
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any(a.startswith("investigation:") for a in out["asks"]))

        p["investigation"] = inv
        inv["rungs"]["service_source"] = {"status": "unavailable"}
        del inv["rungs"]["telemetry"]
        inv["explainer"]["summary"] = ["line"] * 6
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("rungs.service_source: say why" in a for a in out["asks"]))
        self.assertTrue(any("rungs.telemetry: work this rung" in a for a in out["asks"]))
        self.assertTrue(any("explainer.summary" in a for a in out["asks"]))

    def test_open_claim_needs_precise_next_step(self):
        p = self.packet(state="no-fix", claims={"C1": "no-fix", "C2": "no-fix"},
                        evidence_refs=["ref"], rationale_ref="ref")
        for c in p["investigation"]["claims"].values():
            c.update(verdict="undetermined", confidence="low", would_change="service log",
                     next_step={"fact": "route used", "system": "token service", "owner": "service owner"})
        _, out = self.run_check(p, "--closure")
        self.assertTrue(any("give question, if_yes, if_no" in a for a in out["asks"]))
        self.assertTrue(any("every claim is undetermined" in a for a in out["asks"]))

        p["disposition"] = {"state": "blocked", "missing_input": "route used", "owner": "service owner",
                            "partial_evidence_ref": "notes.md"}
        for c in p["investigation"]["claims"].values():
            c["next_step"].update(question="Which route served request X?", if_yes="vulnerable",
                                  if_no="not-vulnerable")
        self.assertEqual(self.run_check(p, "--closure")[0], 0)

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


if __name__ == "__main__":
    unittest.main()
