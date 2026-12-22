# Copyright (c) Microsoft Corporation. All rights reserved.
"""End-to-end unit tests for SDK Hotfix (Engineering #3033) & combined SDK + Authenticator hotfixes."""
from __future__ import annotations

import os
import pytest

from orchestrator.commands import console_rpc
from orchestrator.engine import Orchestrator
from orchestrator.state import ReleaseState, StepState
from steps.hotfix_prep import commit_changes as auth_commit, update_sdk_versions as auth_sdk_bump
from steps.sdk_hotfix_prep import branch_setup, commit_changes as sdk_commit, trigger_pipeline
from steps.sdk_hotfix_publish import (
    approve_publish,
    approve_release_notes,
    publish_and_branches,
    release_prs,
    release_prs_merged,
    verify_publication,
)
from steps.sdk_hotfix_rc import approve_rc_testing, mrwp_ecs, mrwp_local, rc_gate
from tools import pipelines as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config", "phases.yaml")

SAMPLE_GRADLE_PROPERTIES = """# Android settings
org.gradle.jvmargs=-Xmx4g
# adAccountsVersion == Broker
broker_adAccountsVersion=16.8.0
broker_commonVersion=25.1.0
broker_msalVersion=8.7.0
"""


def _sdk_state(
    *,
    targets=("sdk",),
    sdk_components=None,
    is_latest=True,
    versions=None,
    run_id=None,
) -> ReleaseState:
    hf = {
        "branch_date": "2026-12-17",
        "sdk_components": sdk_components or {"broker": "16.8.0", "common": "skip", "msal": "skip"},
        "is_latest_release": is_latest,
    }
    if run_id:
        hf["sdk_hotfix_run_id"] = str(run_id)
    if "authenticator" in targets:
        hf["source_branch"] = "release/2026/11/11"
    st = ReleaseState(
        release_id="2026-12-17-sdk-hotfix",
        ccd="2026-12-17",
        release_kind="hotfix",
        targets=list(targets),
        hotfix=hf,
    )
    if versions:
        st.versions.update(versions)
    return st


# ── 1. Pipeline contract helpers ──────────────────────────────────────────────

def test_component_resolution_common_cascade_vs_selective():
    assert P.resolve_expected_sdk_components({"common": "25.1.0", "msal": "skip", "broker": "skip"}) == (
        "common", "msal", "broker",
    )
    assert P.resolve_expected_sdk_components({"common": "skip", "msal": "8.7.0", "broker": "skip"}) == ("msal",)
    assert P.resolve_expected_sdk_components({"common": "skip", "msal": "skip", "broker": "16.8.0"}) == ("broker",)
    assert P.resolve_expected_sdk_components({"common": "skip", "msal": "8.7.0", "broker": "16.8.0"}) == (
        "msal", "broker",
    )
    assert P.resolve_expected_sdk_components({"common": "skip", "msal": "skip", "broker": "skip"}) == ()


def test_extract_sdk_hotfix_versions_and_mrwp_hf_tags():
    build = {
        "id": 1732725,
        "tags": [
            "HotfixBrokerVersion-16.8.1",
            "HotfixCommonVersion-25.1.1",
            "HotfixMsalVersion-8.7.1",
            "HF1-ECS=1732801",
            "HF1-Local=1732802",
            "HF2-ECS=1732901",
            "HF2-Local=1732902",
        ],
    }
    assert P.extract_sdk_hotfix_versions(build) == {
        "broker": "16.8.1",
        "common": "25.1.1",
        "msal": "8.7.1",
    }
    ok, ids, det, src = P.sdk_hotfix_mrwp_run_ids(build)
    assert ok is True and det == "" and src == "tags"
    assert ids == {"ECS": "1732901", "Local": "1732902", "rc": 2}


def test_rewrite_auth_gradle_properties_updates_only_patched_keys():
    # Broker-only hotfix updates ONLY broker_adAccountsVersion
    updated, changed = P.rewrite_auth_gradle_properties(
        SAMPLE_GRADLE_PROPERTIES,
        {"broker": "16.8.1"},
    )
    assert changed == {"broker": ("16.8.0", "16.8.1")}
    assert "broker_adAccountsVersion=16.8.1" in updated
    assert "broker_commonVersion=25.1.0" in updated
    assert "broker_msalVersion=8.7.0" in updated

    # Re-running with identical values is a clean no-op
    updated2, changed2 = P.rewrite_auth_gradle_properties(updated, {"broker": "16.8.1"})
    assert changed2 == {}
    assert updated2 == updated


# ── 2. Phase 1: sdk_hotfix_prep ───────────────────────────────────────────────

def test_trigger_pipeline_queue_attach_and_empty_guard():
    # Empty components -> Blocked
    st_empty = _sdk_state(sdk_components={"broker": "skip", "common": "skip", "msal": "skip"})
    orch_e = Orchestrator(CONFIG, st_empty, step_defaults={})
    out_e = trigger_pipeline.build(orch_e.context("sdk_hotfix_prep", "trigger_pipeline"))
    assert out_e.kind == "blocked"
    assert "no SDK component" in out_e.reason

    # Common provided -> cascades to all 3 components in NeedsSkill plan
    st_c = _sdk_state(sdk_components={"broker": "skip", "common": "25.1.0", "msal": "skip"})
    orch_c = Orchestrator(CONFIG, st_c, step_defaults={})
    out_c = trigger_pipeline.build(orch_c.context("sdk_hotfix_prep", "trigger_pipeline"))
    assert out_c.kind == "needs_skill"
    assert out_c.tool == "trigger-sdk-hotfix"
    assert out_c.payload["plan"]["expected_components"] == ["common", "msal", "broker"]
    assert "cascades" in out_c.note

    # Existing run_id attached -> Done immediately
    st_a = _sdk_state(run_id="1732725")
    orch_a = Orchestrator(CONFIG, st_a, step_defaults={})
    out_a = trigger_pipeline.build(orch_a.context("sdk_hotfix_prep", "trigger_pipeline"))
    assert out_a.kind == "done"
    assert "#1732725" in out_a.note


def test_branch_setup_records_versions_and_commit_changes_scopes_branches():
    st = _sdk_state(run_id="1732725")
    orch = Orchestrator(CONFIG, st, step_defaults={})
    ctx = orch.context(
        "sdk_hotfix_prep",
        "branch_setup",
        inputs={
            "build": {"id": 1732725, "tags": ["HotfixBrokerVersion-16.8.1", "HotfixMsalVersion-8.7.1"]},
            "stages": {
                "VersionResolution": {"state": "completed", "result": "succeeded"},
                "ValidateBranchesAndLibraries": {"state": "completed", "result": "succeeded"},
                "BranchSetup": {"state": "completed", "result": "succeeded"},
            },
        },
    )
    out = branch_setup.build(ctx)
    assert out.kind == "done"
    ver_updates = [u for u in out.updates if u.__class__.__name__ == "ReleaseVersions"]
    assert ver_updates and dict(ver_updates[0].values) == {"broker": "16.8.1", "msal": "8.7.1"}

    st.versions.update({"broker": "16.8.1", "msal": "8.7.1"})
    out_commit = sdk_commit.build(orch.context("sdk_hotfix_prep", "commit_changes"))
    assert out_commit.kind == "needs_human"
    assert "msal: `working/release/8.7.1`" in out_commit.prompt
    assert "broker: `working/release/16.8.1`" in out_commit.prompt
    assert "https://msft.ghe.com/security/ad-accounts-for-android/tree/working/release/16.8.1" in out_commit.prompt
    assert "common:" not in out_commit.prompt

    # board_view also exposes clickable working/release/* branch links directly on sdk_hotfix_prep.commit_changes
    from orchestrator import board_view
    snap = board_view.build_board_snapshot(orch)
    prep_phase = next(p for p in snap["phases"] if p["id"] == "sdk_hotfix_prep")
    commit_step = next(s for s in prep_phase["steps"] if s["id"] == "commit_changes")
    link_urls = [l["url"] for l in commit_step["links"]]
    assert "https://github.com/AzureAD/microsoft-authentication-library-for-android/tree/working/release/8.7.1" in link_urls
    assert "https://msft.ghe.com/security/ad-accounts-for-android/tree/working/release/16.8.1" in link_urls


# ── 3. Phase 2: sdk_hotfix_rc (Gate 1 + MRWP ECS/Local + RC Gate) ────────────

def test_sdk_hotfix_rc_gate_and_mrwp_steps():
    st = _sdk_state(run_id="1732725", versions={"broker": "16.8.1"})
    orch = Orchestrator(CONFIG, st, step_defaults={})

    # Gate 1 parked at TriggerRCTesting
    out_g1 = approve_rc_testing.build(
        orch.context(
            "sdk_hotfix_rc",
            "approve_rc_testing",
            inputs={
                "approval": {
                    "approval_id": "app-1",
                    "build_id": "1732725",
                    "stage_id": "TriggerRCTesting",
                    "stage": "Trigger RC Testing",
                },
            },
        )
    )
    assert out_g1.kind == "needs_human"
    assert "Trigger RC Testing" in out_g1.prompt

    # MRWP ECS & Local pass
    out_ecs = mrwp_ecs.build(
        orch.context(
            "sdk_hotfix_rc",
            "mrwp_ecs",
            inputs={
                "mrwp_build": {"id": 9001, "rc": 1, "status": "completed", "result": "succeeded"},
                "test_summary": {"passed": 98, "total": 100, "pass_rate_pct": 98.0},
            },
        )
    )
    assert out_ecs.kind == "done" and "98.0%" in out_ecs.note

    out_loc = mrwp_local.build(
        orch.context(
            "sdk_hotfix_rc",
            "mrwp_local",
            inputs={
                "mrwp_build": {"id": 9002, "rc": 1, "status": "completed", "result": "succeeded"},
                "test_summary": {"passed": 95, "total": 100, "pass_rate_pct": 95.0},
            },
        )
    )
    assert out_loc.kind == "done" and "95.0%" in out_loc.note

    st.set_step("sdk_hotfix_rc", "mrwp_ecs", StepState(status="done", data={"build_id": "9001", "result": "succeeded"}))
    st.set_step("sdk_hotfix_rc", "mrwp_local", StepState(status="done", data={"build_id": "9002", "result": "succeeded"}))
    out_rc = rc_gate.build(orch.context("sdk_hotfix_rc", "rc_gate"))
    assert out_rc.kind == "needs_human"
    assert "#9001" in out_rc.prompt and "#9002" in out_rc.prompt

    # Sub-90% pass rate on HF-ECS blocks `sdk_hotfix_rc.rc_gate` unless `--override-threshold --comment` is provided
    st.set_step(
        "sdk_hotfix_rc",
        "mrwp_ecs",
        StepState(status="done", data={"build_id": "9001", "result": "succeeded", "test_summary": {"passed": 82, "total": 100, "pass_rate_pct": 82.0}}),
    )
    err_sub90, _ = rc_gate.validate_gate_approval(st, override_threshold=False, comment="ok")
    assert "82.0% < 90.0%" in err_sub90 and "--override-threshold" in err_sub90
    err_no_cmt, _ = rc_gate.validate_gate_approval(st, override_threshold=True, comment="")
    assert "non-empty `--comment`" in err_no_cmt
    err_ov, used_ov = rc_gate.validate_gate_approval(st, override_threshold=True, comment="Known lab device flake")
    assert err_ov == "" and used_ov is True


# ── 4. Phase 3: sdk_hotfix_publish (Gates 2 & 3, ALL PRs merged, Maven skip) ─

def test_find_sdk_hotfix_pending_approval_unpacks_checkpoint_tuple_and_returns_int_build_id(monkeypatch):
    from orchestrator.approvals import ApprovalRequest
    from steps.finalize._orchestrator_gate import ApprovalParameters

    timeline = [
        {"id": "stage-4", "type": "Stage", "name": "Trigger RC Testing", "identifier": "TriggerRCTesting", "state": "pending"},
        {"id": "cp-4", "parentId": "stage-4", "type": "Checkpoint", "name": "Checkpoint", "state": "inProgress"},
        {"id": "appr-rec-4", "parentId": "cp-4", "type": "Checkpoint.Approval", "name": "Checkpoint.Approval", "state": "inProgress"},
    ]
    monkeypatch.setattr(P, "get_timeline", lambda org, proj, bid, timeout=60: (True, timeline, ""))
    monkeypatch.setattr(P, "_pending_approval_for_build", lambda org, proj, bid, timeout=90: (True, "appr-guid-1", ""))

    ok, info, detail = P.find_sdk_hotfix_pending_approval("1747701")
    assert ok, detail
    assert info is not None
    assert type(info["build_id"]) is int and info["build_id"] == 1747701
    assert info["stage_id"] == "TriggerRCTesting"
    assert info["stage"] == "Trigger RC Testing"
    assert info["approval_id"] == "appr-guid-1"

    st = _sdk_state(run_id="1747701", versions={"msal": "8.2.4"})
    orch = Orchestrator(CONFIG, st, step_defaults={})
    req = approve_rc_testing.prepare_approval(
        orch.context(
            "sdk_hotfix_rc",
            "approve_rc_testing",
            role="prepare_approval",
            inputs={"approval": info},
            parameters=ApprovalParameters(comment="test"),
        )
    )
    assert isinstance(req, ApprovalRequest)
    assert req.build_id == 1747701
    assert req.approval_id == "appr-guid-1"
    assert req.stage == "Trigger RC Testing"


def test_approve_publish_blocks_if_mrwp_in_flight():
    st = _sdk_state(run_id="1732725", versions={"broker": "16.8.1"})
    st.set_step("sdk_hotfix_rc", "mrwp_ecs", StepState(status="in_flight", data={"build_id": "9001", "status": "inProgress"}))
    orch = Orchestrator(CONFIG, st, step_defaults={})
    out = approve_publish.build(orch.context("sdk_hotfix_publish", "approve_publish"))
    assert out.kind == "blocked"
    assert "still 'inprogress'" in out.reason.lower()


def test_publish_and_branches_accepts_skipped_maven_or_vars():
    st = _sdk_state(run_id="1732725", versions={"broker": "16.8.1"}, is_latest=False)
    orch = Orchestrator(CONFIG, st, step_defaults={})
    out = publish_and_branches.build(
        orch.context(
            "sdk_hotfix_publish",
            "publish_and_branches",
            inputs={
                "stages": {
                    "RemoveRC": {"state": "completed", "result": "succeeded"},
                    "PublishInternal": {"state": "completed", "result": "succeeded"},
                    "PublishToMavenCentral": {"state": "completed", "result": "skipped"},
                    "UpdatePipelineVariables": {"state": "completed", "result": "skipped"},
                    "CreateBranchesForAutomatedPRs": {"state": "completed", "result": "succeeded"},
                },
            },
        )
    )
    assert out.kind == "done"


def test_release_prs_and_merge_all_gate_before_stage_10():
    st = _sdk_state(run_id="1732725", versions={"broker": "16.8.1"})
    orch = Orchestrator(CONFIG, st, step_defaults={})

    # release_prs scopes strictly to broker
    out_open = release_prs.build(orch.context("sdk_hotfix_publish", "release_prs"))
    assert out_open.kind == "needs_skill"
    assert out_open.payload["repos"] == ["broker"]

    prs_list = [
        {"repo": "broker", "kind": "freeze", "number": 501, "url": "https://msft.ghe.com/security/ad-accounts-for-android/pull/501"},
        {"repo": "broker", "kind": "integration", "number": 502, "url": "https://msft.ghe.com/security/ad-accounts-for-android/pull/502"},
    ]
    st.set_step("sdk_hotfix_publish", "release_prs", StepState(status="done", data={"prs": prs_list}))

    # Freeze merged but Integration still open -> MUST wait (user requirement: merge ALL PRs)
    out_wait = release_prs_merged.build(
        orch.context(
            "sdk_hotfix_publish",
            "release_prs_merged",
            inputs={"pr_states": {"broker:freeze": "MERGED", "broker:integration": "OPEN"}},
        )
    )
    assert out_wait.kind == "in_progress"
    assert "broker integration #502" in out_wait.note

    # Both merged -> Done
    out_done = release_prs_merged.build(
        orch.context(
            "sdk_hotfix_publish",
            "release_prs_merged",
            inputs={"pr_states": {"broker:freeze": "MERGED", "broker:integration": "MERGED"}},
        )
    )
    assert out_done.kind == "done" and "2/2" in out_done.note

    # Gate 3 parked at PublishGitHubReleaseNotes
    out_g3 = approve_release_notes.build(
        orch.context(
            "sdk_hotfix_publish",
            "approve_release_notes",
            inputs={
                "approval": {
                    "approval_id": "app-3",
                    "build_id": "1732725",
                    "stage_id": "PublishGitHubReleaseNotes",
                    "stage": "Publish GitHub Release Notes",
                },
            },
        )
    )
    assert out_g3.kind == "needs_human" and "Publish GitHub Release Notes" in out_g3.prompt


def test_verify_publication_broker_only_vs_common_cascade():
    # Broker-only: skips Maven Central completely once Stage 10 succeeds
    st_b = _sdk_state(run_id="1732725", versions={"broker": "16.8.1"})
    orch_b = Orchestrator(CONFIG, st_b, step_defaults={})
    out_b = verify_publication.build(
        orch_b.context(
            "sdk_hotfix_publish",
            "verify_publication",
            inputs={"stage_state": {"state": "completed", "result": "succeeded", "build_id": "1732725"}},
        )
    )
    assert out_b.kind == "done" and "Broker-only" in out_b.note

    # Common + MSAL + Broker: checks common4j, common, msal on Maven Central
    st_all = _sdk_state(
        run_id="1732725",
        versions={"common": "25.1.1", "msal": "8.7.1", "broker": "16.8.1"},
    )
    orch_all = Orchestrator(CONFIG, st_all, step_defaults={})
    out_pending = verify_publication.build(
        orch_all.context(
            "sdk_hotfix_publish",
            "verify_publication",
            inputs={
                "stage_state": {"state": "completed", "result": "succeeded", "build_id": "1732725"},
                "results": {"common4j": "published", "common": "published", "msal": "missing"},
            },
        )
    )
    assert out_pending.kind == "in_progress" and "MSAL 8.7.1" in out_pending.note

    out_ok = verify_publication.build(
        orch_all.context(
            "sdk_hotfix_publish",
            "verify_publication",
            inputs={
                "stage_state": {"state": "completed", "result": "succeeded", "build_id": "1732725"},
                "results": {"common4j": "published", "common": "published", "msal": "published"},
            },
        )
    )
    assert out_ok.kind == "done" and "Maven Central live" in out_ok.note


# ── 5. Combined SDK + Authenticator: PhoneFactor/gradle.properties bump ───────

def test_combined_hotfix_update_sdk_versions_and_commit_changes():
    st = _sdk_state(
        targets=("sdk", "authenticator"),
        versions={"broker": "16.8.1", "authenticator": "release/2026/12/17"},
    )
    orch = Orchestrator(CONFIG, st, step_defaults={})

    # Needs bump -> returns NeedsSkill targeting update-auth-sdk-versions
    out_bump = auth_sdk_bump.build(
        orch.context(
            "hotfix_prep",
            "update_sdk_versions",
            inputs={
                "working_commit": "abcdef1234567890",
                "gradle_properties": SAMPLE_GRADLE_PROPERTIES,
            },
        )
    )
    assert out_bump.kind == "needs_skill"
    assert out_bump.tool == "update-auth-sdk-versions"
    assert out_bump.payload["plan"]["changed"] == {"broker": {"from": "16.8.0", "to": "16.8.1"}}

    # Already bumped -> Done idempotently
    already_updated = SAMPLE_GRADLE_PROPERTIES.replace("16.8.0", "16.8.1")
    out_idem = auth_sdk_bump.build(
        orch.context(
            "hotfix_prep",
            "update_sdk_versions",
            inputs={
                "working_commit": "abcdef1234567890",
                "gradle_properties": already_updated,
            },
        )
    )
    assert out_idem.kind == "done" and "already matches" in out_idem.note

    # commit_changes mentions SDK versions are already updated when both targets are active
    out_cm = auth_commit.build(orch.context("hotfix_prep", "commit_changes"))
    assert out_cm.kind == "needs_human"
    assert "already updated in `PhoneFactor/gradle.properties`" in out_cm.prompt


# ── 6. Console RPC init & board_view projection ───────────────────────────────

def test_infer_is_latest_release_from_changelogs():
    latest = {"common": "25.1.0", "msal": "8.7.0", "broker": "16.8.1"}
    # Matching latest -> True
    is_lat, reason = P.infer_is_latest_release({"broker": "16.8.1", "common": "skip", "msal": "skip"}, latest)
    assert is_lat is True and "16.8.1" in reason

    # Newer than local checkout changelog -> True
    is_lat2, _ = P.infer_is_latest_release({"common": "25.2.0", "broker": "skip", "msal": "skip"}, latest)
    assert is_lat2 is True

    # Older than latest -> False
    is_lat3, reason3 = P.infer_is_latest_release({"broker": "16.7.0", "common": "skip", "msal": "skip"}, latest)
    assert is_lat3 is False and "16.7.0 < latest 16.8.1" in reason3


def test_console_rpc_init_sdk_hotfix_persists_params_and_top_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(
        P, "discover_latest_sdk_versions",
        lambda workspace_root=None: {"common": "25.1.0", "msal": "8.7.0", "broker": "16.8.1"},
    )
    runs_root = str(tmp_path / "runs")
    os.makedirs(runs_root, exist_ok=True)
    # 1. Auto-detects older release (24.9.0 < 25.1.0) without needing branch_date or manual checkbox
    res = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-17-sdk-hf",
            "release_kind": "hotfix",
            "targets": ["sdk"],
            "common_version": "24.9.0",
            "owner_email": "owner@microsoft.com",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert res["ok"] is True
    snap = res["snapshot"]
    assert [c["id"] for c in snap["top_cards"]] == ["sdk_hotfix_pipeline", "mrwp", "sdk_versions", "release_prs"]
    sdk_card = snap["top_cards"][0]
    assert sdk_card["title"] == "SDK Hotfix (#3033)"
    assert "Common" in sdk_card["sub"] and "MSAL" in sdk_card["sub"] and "Broker" in sdk_card["sub"]

    from orchestrator import cli_common as C
    st_old = ReleaseState.load(C.state_path(runs_root, "2026-12-17-sdk-hf"))
    assert st_old.hotfix["is_latest_release"] is False
    assert "branch_date" not in st_old.hotfix

    # 2. Auto-detects latest release (16.8.1 == 16.8.1) and auto-names <date>-sdk-hotfix
    res2 = console_rpc.handle_rpc(
        "init_release",
        {
            "release_kind": "hotfix",
            "targets": ["sdk"],
            "broker_version": "16.8.1",
            "owner_email": "owner@microsoft.com",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert res2["ok"] is True
    rid2 = res2["snapshot"]["release_id"]
    assert rid2.endswith("-sdk-hotfix")
    # 3. All 3 target combos on the same date get distinct IDs, and repeats auto-suffix -2
    r_sdk1 = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-20", "release_kind": "hotfix", "targets": ["sdk"], "broker_version": "16.8.1",
         "owner_email": "owner@microsoft.com", "auto_verify": False},
        runs_root=runs_root, config_path=CONFIG,
    )
    r_sdk2 = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-20", "release_kind": "hotfix", "targets": ["sdk"], "msal_version": "8.7.0",
         "owner_email": "owner@microsoft.com", "auto_verify": False},
        runs_root=runs_root, config_path=CONFIG,
    )
    r_auth = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-20", "release_kind": "hotfix", "targets": ["authenticator"],
         "source_branch": "release/2026/11/11", "owner_email": "owner@microsoft.com", "auto_verify": False},
        runs_root=runs_root, config_path=CONFIG,
    )
    r_both = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-20", "release_kind": "hotfix", "targets": ["sdk", "authenticator"],
         "broker_version": "16.8.1", "source_branch": "release/2026/11/11",
         "owner_email": "owner@microsoft.com", "auto_verify": False},
        runs_root=runs_root, config_path=CONFIG,
    )
    assert r_sdk1["snapshot"]["release_id"] == "2026-12-20-sdk-hotfix"
    assert r_sdk2["snapshot"]["release_id"] == "2026-12-20-sdk-hotfix-2"
    assert r_auth["snapshot"]["release_id"] == "2026-12-20-auth-hotfix"
    assert r_both["snapshot"]["release_id"] == "2026-12-20-sdk-auth-hotfix"


def test_fail_fast_rejects_nonexistent_sdk_tag_and_auth_branch(tmp_path, monkeypatch):
    runs_root = str(tmp_path / "runs")
    os.makedirs(runs_root, exist_ok=True)

    # Mock tag checker: 16.8.1 exists, 99.9.9 does NOT exist
    def fake_tag_check(comp, ver):
        if comp == "broker" and ver == "16.8.1":
            return (True, True, "")
        return (True, False, f"{comp} base version `v{ver}` does not exist.")

    monkeypatch.setattr(P, "check_sdk_base_tag_exists", fake_tag_check)

    # 1. init fails fast before creating any .release-runs folder
    res_bad = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-21-bad-sdk",
            "release_kind": "hotfix",
            "targets": ["sdk"],
            "broker_version": "99.9.9",
            "owner_email": "owner@microsoft.com",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    from orchestrator import cli_common as C
    assert res_bad["ok"] is False
    assert "v99.9.9" in res_bad["error"]
    assert not os.path.exists(C.state_path(runs_root, "2026-12-21-bad-sdk"))

    # 2. trigger_pipeline also blocks defense-in-depth if state has a non-existent base tag
    st_bad = _sdk_state(sdk_components={"broker": "99.9.9", "common": "skip", "msal": "skip"})
    orch_bad = Orchestrator(CONFIG, st_bad, step_defaults={})
    out_bad = trigger_pipeline.build(orch_bad.context("sdk_hotfix_prep", "trigger_pipeline"))
    assert out_bad.kind == "blocked"
    assert "v99.9.9" in out_bad.reason

    # 3. Non-existent Authenticator source_branch fails fast at init without creating release-state.json
    monkeypatch.setattr(P, "inspect_auth_branch_refs", lambda branches: (True, {b: None for b in branches}, ""))
    res_bad_auth = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-21-bad-auth",
            "ccd": "2026-12-21",
            "release_kind": "hotfix",
            "targets": ["authenticator"],
            "source_branch": "release/2099/01/01",
            "owner_email": "owner@microsoft.com",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert res_bad_auth["ok"] is False
    assert "does not exist" in res_bad_auth["error"]
    assert not os.path.exists(C.state_path(runs_root, "2026-12-21-bad-auth"))

    # 4. All-skip SDK hotfix with no sdk_run_id fails fast at init
    res_skip = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-21-empty-sdk",
            "release_kind": "hotfix",
            "targets": ["sdk"],
            "owner_email": "owner@microsoft.com",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert res_skip["ok"] is False
    assert "at least one base version" in res_skip["error"]
    assert not os.path.exists(C.state_path(runs_root, "2026-12-21-empty-sdk"))


def test_sdk_hotfix_engine_run_until_gate_applies_all_evidence_scopes():
    """Exercise every SDK hotfix auto_step through Orchestrator.run_until_gate() so EVIDENCE authority is verified end-to-end."""
    from orchestrator import m365_capabilities as M

    st = _sdk_state(run_id="1747069")
    # Sign readiness gate so phase steps are eligible
    for item_id in ("build_access", "mcp_servers", "m365_access", "teams_notify"):
        extra = {"capability_binding": M.binding(st)} if item_id == "m365_access" else {}
        st.readiness_items[item_id] = {"status": "pass", "at": "2026-12-18T00:00:00+00:00", **extra}
    for item_id in ("saw_ame", "yubikey"):
        st.readiness_items[item_id] = {"status": "attested", "at": "2026-12-18T00:00:00+00:00"}

    # 1. trigger_pipeline (attach mode) + branch_setup -> stops at human commit_changes
    defaults = {
        "sdk_hotfix_prep.branch_setup": {
            "build": {"id": 1747069, "tags": ["HotfixBrokerVersion-14.2.1"]},
            "stages": {
                "VersionResolution": {"state": "completed", "result": "succeeded"},
                "ValidateBranchesAndLibraries": {"state": "completed", "result": "succeeded"},
                "BranchSetup": {"state": "completed", "result": "succeeded"},
            },
        },
        "sdk_hotfix_rc.mrwp_ecs": {
            "mrwp_build": {"id": 9101, "rc": 1, "status": "completed", "result": "succeeded"},
            "test_summary": {"passed": 100, "total": 100, "pass_rate_pct": 100.0},
        },
        "sdk_hotfix_rc.mrwp_local": {
            "mrwp_build": {"id": 9102, "rc": 1, "status": "completed", "result": "succeeded"},
            "test_summary": {"passed": 100, "total": 100, "pass_rate_pct": 100.0},
        },
        "sdk_hotfix_publish.publish_and_branches": {
            "stages": {
                "RemoveRC": {"state": "completed", "result": "succeeded"},
                "PublishInternal": {"state": "completed", "result": "succeeded"},
                "PublishToMavenCentral": {"state": "completed", "result": "skipped"},
                "UpdatePipelineVariables": {"state": "completed", "result": "skipped"},
                "CreateBranchesForAutomatedPRs": {"state": "completed", "result": "succeeded"},
            },
        },
        "sdk_hotfix_publish.release_prs_merged": {
            "prs": [
                {"repo": "broker", "kind": "freeze", "number": 601, "url": "https://msft.ghe.com/security/ad-accounts-for-android/pull/601"},
                {"repo": "broker", "kind": "integration", "number": 602, "url": "https://msft.ghe.com/security/ad-accounts-for-android/pull/602"},
            ],
            "pr_states": {"broker:freeze": "MERGED", "broker:integration": "MERGED"},
        },
        "sdk_hotfix_publish.verify_publication": {
            "stage_state": {"state": "completed", "result": "succeeded", "build_id": "1747069"},
        },
    }
    # 1. trigger_pipeline (auto_write) completed by trigger-sdk-hotfix -> branch_setup runs via run_until_gate
    st.set_step("sdk_hotfix_prep", "trigger_pipeline", StepState(status="done", data={"run_id": "1747069"}))
    orch = Orchestrator(CONFIG, st, step_defaults=defaults)
    orch.run_until_gate()
    assert st.get_step("sdk_hotfix_prep", "branch_setup").status == "done"
    assert st.versions["broker"] == "14.2.1"
    assert st.pipeline_runs["sdk_hotfix"]["run_id"] == "1747069"

    # 2. Complete commit_changes & Gate 1 -> mrwp_ecs & mrwp_local run through engine and hold at rc_gate
    st.set_step("sdk_hotfix_prep", "commit_changes", StepState(status="done"))
    st.set_step("sdk_hotfix_rc", "approve_rc_testing", StepState(status="done"))
    st.gate_decisions.append({"step": "sdk_hotfix_rc.approve_rc_testing", "decision": "approved", "at": "2026-12-18T00:01:00+00:00"})
    orch.run_until_gate()
    assert st.get_step("sdk_hotfix_rc", "mrwp_ecs").status == "done"
    assert st.get_step("sdk_hotfix_rc", "mrwp_local").status == "done"
    assert st.get_step("sdk_hotfix_rc", "mrwp_ecs").data["build_id"] == "9101"

    # 3. Approve rc_gate & Gate 2 -> publish_and_branches runs and holds at release_prs
    st.set_step("sdk_hotfix_rc", "rc_gate", StepState(status="done"))
    st.gate_decisions.append({"step": "sdk_hotfix_rc.rc_gate", "decision": "approved", "at": "2026-12-18T00:02:00+00:00"})
    st.set_step("sdk_hotfix_publish", "approve_publish", StepState(status="done"))
    st.gate_decisions.append({"step": "sdk_hotfix_publish.approve_publish", "decision": "approved", "at": "2026-12-18T00:03:00+00:00"})
    orch.run_until_gate()
    assert st.get_step("sdk_hotfix_publish", "publish_and_branches").status == "done"

    # 4. Mark release_prs done -> release_prs_merged runs and holds at Gate 3
    st.set_step("sdk_hotfix_publish", "release_prs", StepState(status="done"))
    orch.run_until_gate()
    assert st.get_step("sdk_hotfix_publish", "release_prs_merged").status == "done"

    # 5. Mark Gate 3 done -> verify_publication runs and completes Phase 3
    st.set_step("sdk_hotfix_publish", "approve_release_notes", StepState(status="done"))
    st.gate_decisions.append({"step": "sdk_hotfix_publish.approve_release_notes", "decision": "approved", "at": "2026-12-18T00:04:00+00:00"})
    orch.run_until_gate()
    assert st.get_step("sdk_hotfix_publish", "verify_publication").status == "done"


def test_patchable_versions_and_feed_collision_guard(tmp_path, monkeypatch):
    """Discover only latest patch per minor line (merging AndroidADAL feed) and block colliding targets."""
    # Build synthetic workspace changelogs where dev's broker/changes.txt has 16.2.0 (missing 16.2.1!)
    (tmp_path / "common").mkdir()
    (tmp_path / "msal").mkdir()
    (tmp_path / "broker").mkdir()
    (tmp_path / "common" / "changelog.txt").write_text("vNext\nVersion 25.1.0\nVersion 25.0.0\n", encoding="utf-8")
    (tmp_path / "msal" / "changelog").write_text("vNext\nVersion 8.7.0\nVersion 8.6.0\n", encoding="utf-8")
    (tmp_path / "broker" / "changes.txt").write_text(
        "vNext\nVersion 16.8.1\nVersion 16.2.0\nVersion 16.1.0\n", encoding="utf-8"
    )

    fake_feed = {
        "common": {"25.1.1", "25.1.0", "25.0.0"},
        "msal": {"8.7.0", "8.6.0", "21.0.0"},  # rogue test major version 21.0.0 should be ignored
        "broker": {"16.8.1", "16.2.1", "16.2.0", "16.1.0", "21.0.0"},
    }
    patchable = P.discover_patchable_sdk_versions(
        str(tmp_path),
        include_live_feed=True,
        feed_fetcher=lambda comp: (True, fake_feed[comp], ""),
    )
    # Broker 16.2.x line advances to 16.2.1 -> 16.2.2; 16.2.0 is NOT offered; rogue 21.0.0 excluded
    broker_vers = [item["version"] for item in patchable["broker"]]
    assert broker_vers == ["16.8.1", "16.2.1", "16.1.0"]
    assert patchable["broker"][0] == {"version": "16.8.1", "next_version": "16.8.2", "is_latest": True}
    assert patchable["broker"][1] == {"version": "16.2.1", "next_version": "16.2.2", "is_latest": False}
    # Common 25.1.x advances to 25.1.1 from feed
    assert patchable["common"][0]["version"] == "25.1.1"
    # MSAL excludes rogue 21.0.0
    assert [item["version"] for item in patchable["msal"]] == ["8.7.0", "8.6.0"]

    # Pre-flight validation blocks broker=16.2.0 because 16.2.1 already exists in AndroidADAL feed
    ok_bad, errs_bad = P.validate_sdk_base_versions_exist(
        {"broker": "16.2.0", "common": "skip", "msal": "skip"},
        check_fn=lambda comp, ver: (True, ver == "16.2.0", ""),
        feed_fn=lambda comp: (True, fake_feed[comp], ""),
    )
    assert ok_bad is False
    assert "16.2.1" in errs_bad[0] and "broker.hot.fix.version=16.2.2" in errs_bad[0]

    # Same base with explicit override 16.2.2 passes cleanly
    ok_ov, errs_ov = P.validate_sdk_base_versions_exist(
        {"broker": "16.2.0", "common": "skip", "msal": "skip"},
        check_fn=lambda comp, ver: (True, ver == "16.2.0", ""),
        feed_fn=lambda comp: (True, fake_feed[comp], ""),
        version_overrides={"broker": "16.2.2"},
    )
    assert ok_ov is True and errs_ov == []


def test_trigger_pipeline_override_var_names_and_rerun_queue_new(monkeypatch):
    """Verify #3033 receives exact `*.hot.fix.version` variable names and rerun queues a fresh run instead of re-attaching failed run."""
    captured = {}

    def fake_send(url, method, body, timeout=60):
        captured["body"] = body
        return (True, {"id": 1749999, "_links": {"web": {"href": "https://ado/1749999"}}}, "")

    monkeypatch.setattr(P, "_ado_rest_send", fake_send)
    ok, info, det = P.queue_sdk_hotfix_run(
        broker_version="16.2.0",
        is_latest_release=False,
        version_overrides={"broker": "16.2.2"},
    )
    assert ok is True and det == "" and info["run_id"] == "1749999"
    assert captured["body"]["variables"] == {
        "broker.hot.fix.version": {"value": "16.2.2", "isSecret": False}
    }

    # Simulate a previous failed run #1747587 pinned on state.hotfix after trigger_pipeline already ran once
    st = _sdk_state(sdk_components={"broker": "16.2.0", "common": "skip", "msal": "skip"}, run_id="1747587")
    st.set_step("sdk_hotfix_prep", "trigger_pipeline", StepState(
        status="done",
        data={"run_id": "1747587", "last_write_review": {"hash": "abc"}},
    ))
    orch = Orchestrator(CONFIG, st, step_defaults={})
    # Rerunning with flat override param `broker_override=16.2.2` MUST plan a fresh queue, NOT attach #1747587
    ctx = orch.context(
        "sdk_hotfix_prep",
        "trigger_pipeline",
        parameters=trigger_pipeline.TriggerParameters(broker_override="16.2.2"),
    )
    ok_p, plan, det_p, _ = trigger_pipeline.inspect_plan(ctx)
    assert ok_p is True and det_p == ""
    assert plan["mode"] == "queue"
    assert plan["version_overrides"] == {"broker": "16.2.2"}


def test_release_trains_and_cross_month_compatibility_guard(tmp_path):
    """Release trains group compatible Common/MSAL/Broker versions; incompatible mixes are rejected."""
    (tmp_path / "common").mkdir()
    (tmp_path / "msal").mkdir()
    (tmp_path / "broker").mkdir()
    (tmp_path / "common" / "changelog.txt").write_text(
        "vNext\nVersion 25.1.0\nVersion 25.0.0\nVersion 24.5.0\n", encoding="utf-8"
    )
    (tmp_path / "msal" / "changelog").write_text(
        "vNext\nVersion 8.7.0\n- Update common @25.1.0\nVersion 8.6.0\n- Update common @25.0.0\nVersion 8.4.1\n- Update common @24.5.0\n",
        encoding="utf-8",
    )
    (tmp_path / "broker" / "changes.txt").write_text(
        "vNext\nVersion 16.8.1\n- Update common @25.1.1\nVersion 16.7.0\n- Update common @25.0.0\nVersion 16.4.0\n- Update common @24.5.0\n",
        encoding="utf-8",
    )
    fake_feed = {
        "common": {"25.1.1", "25.1.0", "25.0.0", "24.5.0"},
        "msal": {"8.7.1", "8.7.0", "8.6.0", "8.4.1"},
        "broker": {"16.8.1", "16.7.0", "16.4.1", "16.4.0"},
    }
    trains = P.discover_sdk_release_trains(
        str(tmp_path),
        include_live_feed=True,
        feed_fetcher=lambda comp: (True, fake_feed[comp], ""),
    )
    assert len(trains) == 3
    assert trains[0]["is_latest"] is True
    assert (trains[0]["common"], trains[0]["msal"], trains[0]["broker"]) == ("25.1.1", "8.7.1", "16.8.1")
    assert (trains[1]["common"], trains[1]["msal"], trains[1]["broker"]) == ("25.0.0", "8.6.0", "16.7.0")
    assert (trains[2]["common"], trains[2]["msal"], trains[2]["broker"]) == ("24.5.0", "8.4.1", "16.4.1")

    # Compatible pair passes
    ok_good, errs_good = P.validate_sdk_version_compatibility(
        {"common": "25.0.0", "msal": "8.6.0", "broker": "skip"},
        workspace_root=str(tmp_path),
    )
    assert ok_good is True and errs_good == []

    # Cross-month pair (May Common 24.5.0 + October MSAL 8.6.0) is rejected
    ok_bad, errs_bad = P.validate_sdk_version_compatibility(
        {"common": "24.5.0", "msal": "8.6.0", "broker": "skip"},
        workspace_root=str(tmp_path),
    )
    assert ok_bad is False
    assert "Incompatible SDK component versions" in errs_bad[0]
    assert "24.5.0" in errs_bad[0] and "8.6.0" in errs_bad[0]


def test_find_active_matching_sdk_hotfix_run_adopts_in_progress_build_and_skips_excluded(monkeypatch, tmp_path):
    """`find_active_matching_sdk_hotfix_run` + `cmd_trigger_sdk_hotfix` adopt an in-progress #3033
    run matching `templateParameters` in the current attempt window instead of double-queueing."""
    from types import SimpleNamespace
    from orchestrator import cli_common as C, environment as env_mod
    from orchestrator.commands import sdk_hotfix_cmd

    monkeypatch.setattr(
        P,
        "_az_json",
        lambda *_a, **_kw: (
            True,
            [
                {
                    "id": 1750001,
                    "status": "completed",
                    "result": "failed",
                    "queueTime": "2026-12-16T09:00:00+00:00",
                    "templateParameters": {
                        "brokerVersion": "16.8.0",
                        "commonVersion": "skip",
                        "msalVersion": "skip",
                        "isLatestRelease": "true",
                    },
                },
                {
                    "id": 1750002,
                    "status": "inProgress",
                    "queueTime": "2026-12-16T10:05:00+00:00",
                    "templateParameters": {
                        "brokerVersion": "16.8.0",
                        "commonVersion": "skip",
                        "msalVersion": "skip",
                        "isLatestRelease": "true",
                    },
                },
            ],
            "",
        ),
    )

    ok_f, matched, det_f = P.find_active_matching_sdk_hotfix_run(
        template_parameters={
            "brokerVersion": "16.8.0",
            "commonVersion": "skip",
            "msalVersion": "skip",
            "isLatestRelease": "true",
        },
        min_queue_time="2026-12-16T10:00:00+00:00",
    )
    assert ok_f is True and det_f == ""
    assert matched is not None and matched["run_id"] == "1750002" and matched["adopted_existing"] is True

    # Excluded run IDs (e.g., superseded run during rerun) are never re-adopted
    ok_ex, none_match, _ = P.find_active_matching_sdk_hotfix_run(
        template_parameters={
            "brokerVersion": "16.8.0",
            "commonVersion": "skip",
            "msalVersion": "skip",
            "isLatestRelease": "true",
        },
        min_queue_time="2026-12-16T10:00:00+00:00",
        exclude_run_ids={"1750002"},
    )
    assert ok_ex is True and none_match is None

    # End-to-end `cmd_trigger_sdk_hotfix` adopts #1750002 without calling `queue_sdk_hotfix_run`
    from orchestrator.m365_capabilities import binding
    runs_root = str(tmp_path / "runs")
    st = _sdk_state(sdk_components={"broker": "16.8.0", "common": "skip", "msal": "skip"})
    st.owner_email = "pedroro@microsoft.com"
    st.timezone = "America/Los_Angeles"
    st.created_at = "2026-12-16T10:00:00+00:00"
    orch_sign = Orchestrator(CONFIG, st, step_defaults={})
    for item in orch_sign.gate.config["items"]:
        st.readiness_items[item["id"]] = {
            "status": "pass" if item["verify"] == "auto" else "attested",
            "at": "2026-12-16T10:00:00Z",
        }
    st.readiness_items["m365_access"]["capability_binding"] = binding(st)
    C.save_state(st, runs_root, st.release_id)

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(P, "validate_sdk_base_versions_exist", lambda *_a, **_kw: (True, []))
    monkeypatch.setattr(
        P,
        "find_active_matching_sdk_hotfix_run",
        lambda **kw: (
            True,
            {"run_id": "1750002", "build_id": "1750002", "url": P.sdk_hotfix_build_url(1750002), "adopted_existing": True},
            "",
        ),
    )
    queued_sdk: list = []
    monkeypatch.setattr(P, "queue_sdk_hotfix_run", lambda **kw: (queued_sdk.append(kw) or (False, None, "should not queue")))

    args = SimpleNamespace(
        runs_root=runs_root,
        release=st.release_id,
        config=CONFIG,
        as_of="2026-12-16",
        dry_run=False,
        execute=True,
        auto_approve=True,
        review_hash=None,
        approved_by=None,
        executor="sdk-hotfix-automation",
    )
    with C.state_lock(runs_root, st.release_id):
        assert sdk_hotfix_cmd.cmd_trigger_sdk_hotfix(args) == 0
    assert queued_sdk == []
    reloaded = C.load_state(runs_root, st.release_id)
    assert reloaded.hotfix["sdk_hotfix_run_id"] == "1750002"
    assert "Adopted existing" in (reloaded.get_step("sdk_hotfix_prep", "trigger_pipeline").note or "")




