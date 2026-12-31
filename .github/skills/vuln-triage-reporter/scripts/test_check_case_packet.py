# Copyright (c) Microsoft Corporation. All rights reserved.
"""Synthetic regression tests for the one-go case packet readiness and closure gates."""

import copy
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import check_materials

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_case_packet.py")
BUILDER = Path(__file__).with_name("build_case_packet.py")
MATERIALS = Path(__file__).with_name("check_materials.py")


def zipcrypto(entries, password):
    """Synthetic ZIP with legacy ZipCrypto encryption (stored entries), like MSRC bundles."""
    import binascii
    import struct
    mask = 0xFFFFFFFF

    def step(crc, byte):
        return ~binascii.crc32(bytes([byte]), ~crc & mask) & mask

    local, central = bytearray(), bytearray()
    for name, data in entries:
        keys = [0x12345678, 0x23456789, 0x34567890]

        def update(byte):
            keys[0] = step(keys[0], byte)
            keys[1] = ((keys[1] + (keys[0] & 0xFF)) * 134775813 + 1) & mask
            keys[2] = step(keys[2], keys[1] >> 24)

        for byte in password.encode():
            update(byte)
        crc = binascii.crc32(data) & mask
        plain, cipher = bytes(11) + bytes([crc >> 24]) + data, bytearray()
        for byte in plain:
            temp = (keys[2] | 2) & 0xFFFF
            cipher.append(byte ^ (((temp * (temp ^ 1)) >> 8) & 0xFF))
            update(byte)
        raw = name.encode()
        fields = struct.pack("<HHHHHIII", 20, 1, 0, 0, 0x21, crc, len(cipher), len(data))
        central += b"PK\x01\x02" + struct.pack("<H", 20) + fields + struct.pack(
            "<HHHHHII", len(raw), 0, 0, 0, 0, 0, len(local)) + raw
        local += b"PK\x03\x04" + fields + struct.pack("<HH", len(raw), 0) + raw + cipher
    return bytes(local + central) + b"PK\x05\x06" + struct.pack(
        "<HHHHIIH", 0, 0, len(entries), len(entries), len(central), len(local), 0)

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
        self.workspace = Path(workspace).resolve()
        self.enterContext(mock.patch.dict(os.environ,
                                          {"VULN_TRIAGE_DOWNLOAD_DIRS": str(self.workspace / "downloads")}))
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

    def build(self, *flags, date="2026-01-08"):
        return subprocess.run(
            [sys.executable, str(BUILDER), "100001", *(["--date", date] if date else []), *flags],
            input=json.dumps(self.incident), capture_output=True, text=True, encoding="utf-8",
            env=dict(os.environ, VULN_TRIAGE_WORKSPACE=str(self.workspace)),
        )

    def recheck(self):
        proc = subprocess.run([sys.executable, SCRIPT, str(self.packet_path), "--json"],
                              capture_output=True, text=True, encoding="utf-8")
        return proc.returncode, json.loads(proc.stdout)

    def materials(self, *flags, templates=("synthetic-{case}",)):
        # Synthetic, non-secret templates; real ones live only in the private workspace config.
        config = self.workspace / "config" / "bundle-passwords.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps(list(templates)), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(MATERIALS), str(self.packet_path), *flags],
                              capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                              env=dict(os.environ, VULN_TRIAGE_WORKSPACE=str(self.workspace),
                                       VULN_TRIAGE_DOWNLOAD_DIRS=str(self.workspace / "downloads")))
        return proc.returncode, json.loads(proc.stdout) if proc.stdout else proc.stderr

    def write_bundle(self, case_text="Case Number: 2001\n\nSubmission", password="synthetic-2001"):
        source = zipcrypto([("src/Poc.kt", b"class Poc")], password)
        self.bundle_path.parent.mkdir(parents=True, exist_ok=True)
        self.bundle_path.write_bytes(zipcrypto([
            ("case/msrcfs_SubmissionData.txt", case_text.encode()),
            ("submission/msrcfs_poc.apk", b"not extracted"),
            ("submission/msrcfs_poc_source.zip", source),
            ("../escape.txt", b"zip slip"),
        ], password))

    def write_plain_bundle(self, entries):
        self.bundle_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(self.bundle_path, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)

    def ready_packet(self):
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        for field in ("product", "code_state", "shipping", "history", "closure_rules",
                      "tracking", "ownership"):
            packet[field] = READY_PACKET[field]
        packet["case"]["filed_tier"] = "Important"
        packet["submission"].update(READY_PACKET["submission"])
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        return packet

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

    def test_checked_materials_reach_ready_and_a_changed_or_missing_bundle_blocks(self):
        self.write_bundle()
        self.assertEqual(self.build().returncode, 2)
        packet = self.ready_packet()
        bundle_ref = "_intake/100001/bundle.zip"
        self.assertEqual(packet["submission"]["bundle_ref"], bundle_ref)
        code, result = self.recheck()  # Presence alone cannot make intake ready.
        self.assertEqual(code, 2)
        self.assertTrue(any(ask.startswith("submission.materials:") for ask in result["asks"]))

        code, result = self.materials()
        self.assertEqual((code, result["status"]), (0, "MATERIALS_OK"))
        self.assertTrue(result["checks"]["poc_source_present"])
        self.assertEqual(result["checks"]["binaries_kept_in_zip"], 1)
        extracted = self.bundle_path.parent / "materials"
        self.assertTrue((extracted / "submission" / "msrcfs_poc_source" / "src" / "Poc.kt").is_file())
        self.assertFalse((extracted / "submission" / "msrcfs_poc.apk").exists())
        self.assertFalse((self.bundle_path.parent / "escape.txt").exists())
        materials_json = (self.bundle_path.parent / "materials.json").read_text(encoding="utf-8")
        self.assertNotIn("synthetic-2001", materials_json)
        self.assertEqual(self.recheck()[0], 0)

        self.write_bundle(case_text="Case Number: 2001\n\nSubmission, re-sent")
        self.assertEqual(self.recheck()[0], 2)  # Checked a different copy.
        packet["submission"]["bundle_ref"] = "_intake/100002/bundle.zip"
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        self.assertEqual(self.recheck()[0], 2)
        packet["submission"]["bundle_ref"] = bundle_ref
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        self.bundle_path.unlink()
        code, result = self.recheck()
        self.assertEqual((code, result["status"]), (2, "BLOCKED"))
        self.assertTrue(any(ask.startswith("submission.bundle_ref:") for ask in result["asks"]))

    def test_wrong_password_or_another_cases_bundle_blocks_materials(self):
        self.write_bundle()
        self.build()
        code, result = self.materials(templates=("wrong-{case}",))
        self.assertEqual((code, result["status"]), (2, "MATERIALS_BLOCKED"))
        self.assertTrue(result["asks"][0].startswith("password:"))
        self.assertFalse((self.bundle_path.parent / "materials").exists())

        self.write_bundle(case_text="Case Number: 9999\n\nRelated case: 2001")
        code, result = self.materials()
        self.assertEqual(code, 2)
        self.assertFalse(result["checks"]["matches_case"])

    def test_interactive_password_is_tried_once_after_configured_passwords(self):
        self.build()
        inner = zipcrypto([("notes.txt", b"sample"), ("more.txt", b"more")], "synthetic-one-off")
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("source.zip", inner)])
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        with (mock.patch.object(check_materials, "candidate_passwords", return_value=["synthetic-other"]),
              mock.patch.object(check_materials.sys.stdin, "isatty", return_value=True),
              mock.patch.object(check_materials.sys.stderr, "isatty", return_value=True),
              mock.patch.object(check_materials.getpass, "getpass", return_value="synthetic-one-off") as prompt):
            result, intake = check_materials.check(packet, self.packet_path)
        self.assertEqual(result["status"], "MATERIALS_OK")
        self.assertEqual((intake / "materials" / "source" / "notes.txt").read_bytes(), b"sample")
        prompt.assert_called_once()

    def test_plain_zip_does_not_consult_passwords_and_missing_submission_has_own_error(self):
        self.build()
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        with mock.patch.object(check_materials, "candidate_passwords") as passwords:
            self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001")])
            self.assertEqual(check_materials.check(packet, self.packet_path)[0]["status"], "MATERIALS_OK")
            self.write_plain_bundle([("notes.txt", "sample")])
            result, _ = check_materials.check(packet, self.packet_path)
        passwords.assert_not_called()
        self.assertTrue(result["asks"][0].startswith("submission text: SubmissionData.txt is missing"))

    def test_wrong_case_removes_stale_output_and_replacement_publishes_only_new_files(self):
        self.build()
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("old.txt", "old")])
        self.assertEqual(self.materials()[0], 0)
        output = self.bundle_path.parent / "materials"
        self.assertTrue((output / "old.txt").exists())

        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 20019\n\nFiled 2001-01-01"),
                                 ("other.txt", "other")])
        code, result = self.materials()
        self.assertEqual(code, 2)
        self.assertFalse(result["checks"]["matches_case"])
        self.assertFalse(output.exists())

        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("new.txt", "new")])
        self.assertEqual(self.materials()[0], 0)
        self.assertEqual({p.name for p in output.iterdir()}, {"SubmissionData.txt", "new.txt"})

    def test_nested_zips_share_one_budget_and_leave_no_partial_output(self):
        self.build()
        inner = io.BytesIO()
        notes = b"sample notes"
        with zipfile.ZipFile(inner, "w") as archive:
            archive.writestr("notes.txt", notes)
        submission = "Case Number: 2001"
        self.write_plain_bundle([("SubmissionData.txt", submission), ("one.zip", inner.getvalue()),
                                 ("two.zip", inner.getvalue())])
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        exact_total = len(submission) + 2 * (len(inner.getvalue()) + len(notes))
        with mock.patch.object(check_materials, "MAX_TOTAL_BYTES", exact_total):
            result, intake = check_materials.check(packet, self.packet_path)
            self.assertEqual(result["status"], "MATERIALS_OK")
        with mock.patch.object(check_materials, "MAX_TOTAL_BYTES", exact_total - 1):
            result, _ = check_materials.check(packet, self.packet_path)
        self.assertEqual(result["status"], "MATERIALS_BLOCKED")
        self.assertIn("size limit", " ".join(result["asks"]))
        self.assertEqual(list(intake.iterdir()), [self.bundle_path])

    def test_encrypted_inner_member_without_a_matching_password_blocks_cleanly(self):
        self.build()
        inner = zipcrypto([("notes.txt", b"sample")], "synthetic-inner")
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("source.zip", inner)])
        code, result = self.materials()
        self.assertEqual((code, result["status"]), (2, "MATERIALS_BLOCKED"))
        self.assertTrue(result["asks"][0].startswith("password:"))
        self.assertFalse((self.bundle_path.parent / "materials").exists())

    def test_unsupported_archive_contents_block_without_partial_output(self):
        self.build()
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("notes.txt", "sample")])
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        with mock.patch.object(check_materials, "extract", side_effect=NotImplementedError):
            result, intake = check_materials.check(packet, self.packet_path)
        self.assertEqual(result["status"], "MATERIALS_BLOCKED")
        self.assertIn("unsupported archive", result["asks"][0])
        self.assertEqual(list(intake.iterdir()), [self.bundle_path])

    def test_linked_materials_path_is_rejected_before_outputs_change(self):
        self.build()
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001")])
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        output = self.bundle_path.parent / "materials"
        resolved = Path.resolve
        unrelated = self.workspace / "unrelated"
        with mock.patch.object(Path, "resolve", autospec=True,
                               side_effect=lambda path: unrelated if path == output else resolved(path)):
            with self.assertRaisesRegex(ValueError, "must not be a link"):
                check_materials.check(packet, self.packet_path)
        self.assertEqual(list(self.bundle_path.parent.iterdir()), [self.bundle_path])

    def test_missing_bundle_blocks_materials_with_a_download_ask(self):
        self.build()
        code, result = self.materials()
        self.assertEqual(code, 2)
        self.assertTrue(result["asks"][0].startswith("bundle:"))

        self.bundle_path.parent.mkdir(parents=True, exist_ok=True)
        self.bundle_path.write_bytes(b"<!DOCTYPE html><html><body>Sign in</body></html>")
        code, result = self.materials()
        self.assertEqual((code, result["checks"]["is_zip"]), (2, False))
        self.assertIn("sign-in web page", result["asks"][0])

    def test_stray_download_copy_blocks_until_removed(self):
        self.write_bundle()
        self.build()
        downloads = self.workspace / "downloads" / "MSRC"
        downloads.mkdir(parents=True)
        stray = downloads / "msrcfs_copy.zip"
        stray.write_bytes(self.bundle_path.read_bytes())
        code, result = self.materials()
        self.assertEqual((code, result["checks"]["confined_to_private_folder"]), (2, False))
        self.assertTrue(any(str(stray) in a for a in result["asks"]))
        code, result = self.materials("--remove-strays")
        self.assertEqual((code, result["status"]), (0, "MATERIALS_OK"))
        self.assertEqual(result["strays_removed"], [str(stray)])
        self.assertFalse(stray.exists())
        self.assertTrue(self.bundle_path.is_file())

    def test_receipt_is_bound_to_case_and_published_files(self):
        self.write_bundle()
        self.build()
        packet = self.ready_packet()
        self.assertEqual(self.materials()[0], 0)
        self.assertEqual(self.recheck()[0], 0)
        for field, value in (("msrc_case_id", "9999"), ("msrc_case_guid", "other-guid"),
                             ("msrc_submission_id", "other-submission")):
            changed = copy.deepcopy(packet)
            changed["case"][field] = value
            self.packet_path.write_text(json.dumps(changed), encoding="utf-8")
            self.assertEqual(self.recheck()[0], 2, field)
        self.packet_path.write_text(json.dumps(packet), encoding="utf-8")
        output = self.bundle_path.parent / "materials"
        added = output / "unvalidated.txt"
        added.write_text("extra", encoding="utf-8")
        self.assertEqual(self.recheck()[0], 2)
        added.unlink()
        source = output / "submission" / "msrcfs_poc_source" / "src" / "Poc.kt"
        source.write_text("changed", encoding="utf-8")
        self.assertEqual(self.recheck()[0], 2)
        source.unlink()
        self.assertEqual(self.recheck()[0], 2)

    def test_case_metadata_is_not_taken_from_report_body(self):
        self.build()
        self.write_plain_bundle([("SubmissionData.txt", "Report prose\n\nCase Number: 2001")])
        code, result = self.materials()
        self.assertEqual(code, 2)
        self.assertIn("--confirm-case", result["asks"][0])
        code, result = self.materials("--confirm-case")
        self.assertEqual((code, result["case_match_source"]), (0, "on_call_confirmation"))
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 9999\n\nRelated case 2001")])
        self.assertEqual(self.materials("--confirm-case")[0], 2)

    def test_only_allowlisted_utf8_files_are_published_and_old_git_entry_can_be_removed(self):
        self.build()
        output = self.bundle_path.parent / "materials"
        output.mkdir(parents=True)
        (output / ".git").write_text("stale", encoding="utf-8")
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as archive:
            archive.writestr("source.kt", "class Notes")
            archive.writestr("artifact.class", b"unpublished")
            archive.writestr("renamed.txt", b"\x00\x01")
        self.write_plain_bundle([("SubmissionData.txt", "Case Number: 2001"), ("attachment", "unknown"),
                                 (".git", "ignored"), ("inner.zip", inner.getvalue())])
        code, result = self.materials()
        self.assertEqual(code, 0)
        self.assertEqual(result["checks"]["binaries_kept_in_zip"], 3)
        self.assertEqual({p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()},
                         {"SubmissionData.txt", "inner/source.kt"})
        self.assertEqual(self.materials()[0], 0)

    def test_downloads_that_cannot_be_hashed_block_intake(self):
        self.write_bundle()
        self.build()
        downloads = self.workspace / "downloads" / "MSRC"
        downloads.mkdir(parents=True)
        candidate = downloads / "locked.zip"
        candidate.write_bytes(self.bundle_path.read_bytes())
        packet = json.loads(self.packet_path.read_text(encoding="utf-8"))
        file_sha256 = check_materials.file_sha256

        def digest(path):
            if path == candidate:
                raise PermissionError
            return file_sha256(path)

        with mock.patch.object(check_materials, "file_sha256", side_effect=digest):
            result, _ = check_materials.check(packet, self.packet_path, remove_strays=True)
        self.assertFalse(result["checks"]["confined_to_private_folder"])
        self.assertIn("could not verify download candidate", result["asks"][0])
        self.assertTrue(candidate.exists())

    def test_download_scan_does_not_descend_into_directory_reparse_points(self):
        self.write_bundle()
        downloads = self.workspace / "downloads"
        alias = downloads / "linked-directory"
        alias.mkdir(parents=True)
        (alias / "copy.zip").write_bytes(self.bundle_path.read_bytes())
        lstat = Path.lstat
        marker = mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with mock.patch.object(Path, "lstat", autospec=True,
                               side_effect=lambda path: marker if path == alias else lstat(path)):
            self.assertEqual(check_materials.stray_copies(self.bundle_path,
                             check_materials.file_sha256(self.bundle_path)), ([], []))

    def test_password_retry_discards_bytes_written_before_read_failure(self):
        info = zipfile.ZipInfo("notes.txt")
        info.flag_bits = 1
        first = mock.MagicMock()
        first.__enter__.return_value.read.side_effect = [b"discard these bytes", zipfile.BadZipFile()]
        archive = mock.Mock()
        archive.open.side_effect = [first, io.BytesIO(b"ok")]
        target = io.BytesIO()
        size, _, _ = check_materials.read_member(archive, info, lambda: iter([b"first", b"second"]),
                                                 target, remaining=100, text=True)
        self.assertEqual((size, target.getvalue()), (2, b"ok"))
        self.assertEqual(archive.open.call_args_list, [mock.call(info, pwd=b"first"),
                                                     mock.call(info, pwd=b"second")])

    def test_week_folder_defaults_to_icm_creation_date(self):
        proc = self.build(date=None)
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(self.packet_path.is_file())

    def test_missing_or_invalid_created_date_requires_explicit_shift(self):
        for created in (None, "2026-01-08bogus", "2026-02-31T14:00:00Z"):
            self.incident["createdDate"] = created
            proc = self.build(date=None)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("--date YYYY-MM-DD", proc.stderr)
            self.assertFalse(self.packet_path.exists())
        self.assertEqual(self.build().returncode, 2)
        self.assertTrue(self.packet_path.is_file())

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
