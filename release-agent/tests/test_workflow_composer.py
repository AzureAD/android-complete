# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for `orchestrator/workflow_composer.py` & workflow cache isolation."""
from __future__ import annotations

import os
import yaml
import pytest

from orchestrator import workflow_composer as WC
from orchestrator.engine import Orchestrator
from orchestrator.handlers import HandlerCatalog
from orchestrator.state import ReleaseState, StepState
from orchestrator.workflow import WorkflowDefinition
import steps as steps_pkg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config", "phases.yaml")
READINESS = os.path.join(ROOT, "config", "readiness.yaml")


def _base_phases():
    with open(CONFIG, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _base_readiness():
    with open(READINESS, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_normalize_targets_validation_and_canonical_ordering():
    assert WC.normalize_targets(["authenticator", "sdk"], release_kind="hotfix") == ["sdk", "authenticator"]
    assert WC.normalize_targets(["authenticator", "sdk"], release_kind="monthly") == ["sdk", "authenticator"]
    assert WC.normalize_targets(None, release_kind="monthly") == ["sdk", "authenticator"]
    assert WC.normalize_targets(None, release_kind="hotfix") == ["authenticator"]
    assert WC.normalize_targets(["sdk"], release_kind="monthly") == ["sdk"]
    assert WC.normalize_targets(["authenticator"], release_kind="monthly") == ["authenticator"]
    with pytest.raises(ValueError):
        WC.normalize_targets([], release_kind="hotfix")
    with pytest.raises(ValueError):
        WC.normalize_targets([], release_kind="monthly")
    with pytest.raises(ValueError):
        WC.normalize_targets(["unknown"], release_kind="hotfix")
    with pytest.raises(ValueError):
        WC.normalize_targets(["sdk"], release_kind="quarterly")


@pytest.mark.parametrize(
    "kind,targets,expected_phases,expected_cards",
    [
        (
            "monthly",
            ["sdk", "authenticator"],
            ["preflight", "ccd", "build_verify", "bug_bash", "finalize", "rollout_start", "monitor", "partner", "cleanup"],
            ("orchestrator_pipeline", "mrwp", "auth_build_ecs", "auth_ui_testing", "bug_bash_suites", "sdk_versions", "release_prs", "play_rollout"),
        ),
        (
            "monthly",
            ["sdk"],
            ["preflight", "ccd", "build_verify", "bug_bash", "finalize", "cleanup"],
            ("orchestrator_pipeline", "mrwp", "bug_bash_suites", "sdk_versions", "release_prs"),
        ),
        (
            "monthly",
            ["authenticator"],
            ["preflight", "ccd", "build_verify", "bug_bash", "finalize", "rollout_start", "monitor", "partner", "cleanup"],
            ("hotfix_branches", "auth_build_ecs", "auth_ui_testing", "bug_bash_suites", "sdk_versions", "release_prs", "play_rollout"),
        ),
        (
            "hotfix",
            ["authenticator"],
            ["hotfix_prep", "build_verify", "finalize", "rollout_start", "monitor", "partner", "cleanup"],
            ("hotfix_branches", "auth_build_ecs", "auth_ui_testing", "sdk_versions", "release_prs", "play_rollout"),
        ),
        (
            "hotfix",
            ["sdk"],
            ["sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish", "cleanup"],
            ("sdk_hotfix_pipeline", "mrwp", "sdk_versions", "release_prs"),
        ),
        (
            "hotfix",
            ["sdk", "authenticator"],
            [
                "sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish",
                "hotfix_prep", "build_verify", "finalize", "rollout_start", "monitor", "partner", "cleanup",
            ],
            (
                "sdk_hotfix_pipeline", "mrwp", "hotfix_branches", "auth_build_ecs", "auth_ui_testing",
                "sdk_versions", "release_prs", "play_rollout",
            ),
        ),
    ],
)
def test_compose_workflow_compiles_with_full_handler_catalog(kind, targets, expected_phases, expected_cards):
    composed = WC.compose_workflow(_base_phases(), release_kind=kind, targets=targets)
    wf = WorkflowDefinition.compile(composed, resolver=steps_pkg.get_step)
    catalog = HandlerCatalog.compile(wf, steps_pkg.get_step)

    assert [p.id for p in wf.phases] == expected_phases
    assert WC.top_card_ids_for(kind, targets) == expected_cards

    # Every compiled phase & step must have a valid bound handler and mandatory-only contract
    for idx, phase in enumerate(wf.phases):
        if kind == "hotfix":
            assert phase.raw.get("checklist_phase") == idx
            assert phase.anchor is None
        elif targets != ["sdk", "authenticator"]:
            assert phase.raw.get("checklist_phase") == idx
        for step in phase.steps:
            assert "required" not in step.raw
            assert catalog.get(phase.id, step.id) is not None

    if kind == "monthly" and targets == ["authenticator"]:
        assert [s.id for s in wf.phase("build_verify").steps] == [
            "cut_branches", "trigger_rc_build", "auth_ecs", "auth_ecs_ui", "telemetry_verify",
            "rc_report_generate", "rc_report_notify", "rc_report_gate",
        ]
        assert [s.id for s in wf.phase("bug_bash").steps] == [
            "clone_plans_auth", "ui_test_status", "distribute_tests",
            "send_invite", "activate_chat", "bugbash_updates",
        ]
        assert [s.id for s in wf.phase("finalize").steps] == [
            "cut_ri_branch", "integ_prs", "integ_prs_merged",
        ]
    elif kind == "monthly" and targets == ["sdk"]:
        assert [s.id for s in wf.phase("build_verify").steps] == [
            "checker_fired", "orchestrator_health", "mrwp_ecs", "mrwp_local",
            "rc_report_generate", "rc_report_notify", "rc_report_gate",
        ]
        assert [s.id for s in wf.phase("bug_bash").steps] == [
            "clone_plans_broker", "ui_test_status", "distribute_tests",
            "send_invite", "activate_chat", "bugbash_updates",
            "notify_native_auth", "native_auth_signoff",
        ]

    # Verify cross-phase dependencies for combined hotfix
    if kind == "hotfix" and targets == ["sdk", "authenticator"]:
        assert wf.phase("hotfix_prep").depends_on == ("sdk_hotfix_publish",)
        assert wf.step("hotfix_prep", "cut_branches").depends_on == ("sdk_hotfix_publish.verify_publication",)
        assert [s.id for s in wf.phase("hotfix_prep").steps] == [
            "cut_branches", "update_sdk_versions", "commit_changes", "trigger_rc_build",
        ]
    elif kind == "hotfix" and "authenticator" in targets:
        assert [s.id for s in wf.phase("hotfix_prep").steps] == ["cut_branches", "commit_changes", "trigger_rc_build"]
    if kind == "hotfix" and "authenticator" in targets:
        assert [s.id for s in wf.phase("build_verify").steps] == [
            "auth_ecs", "telemetry_verify", "auth_ecs_ui",
            "rc_report_generate", "rc_report_notify", "rc_report_gate",
        ]
        assert [s.id for s in wf.phase("finalize").steps] == ["cut_ri_branch", "integ_prs", "integ_prs_merged"]


def test_compose_readiness_filters_items_and_build_checks():
    base = _base_readiness()

    r_monthly = WC.compose_readiness(base, release_kind="monthly", targets=["sdk", "authenticator"])
    assert len(r_monthly["items"]) == 12

    r_monthly_sdk = WC.compose_readiness(base, release_kind="monthly", targets=["sdk"])
    sdk_monthly_ids = [it["id"] for it in r_monthly_sdk["items"]]
    assert sdk_monthly_ids == [
        "build_access", "ccd_confirmed", "mcp_servers", "m365_access", "teams_notify",
        "oncall_now", "oncall_window", "saw_ame", "yubikey",
    ]
    assert [c["id"] for c in r_monthly_sdk["items"][0]["checks"]] == [3155, 2828, 2519]

    r_monthly_auth = WC.compose_readiness(base, release_kind="monthly", targets=["authenticator"])
    auth_monthly_ids = [it["id"] for it in r_monthly_auth["items"]]
    assert auth_monthly_ids == [
        "build_access", "mcp_servers", "m365_access", "teams_notify", "adx_access",
        "oncall_now", "play_console_api", "play_console_access", "oncall_window", "saw_ame", "yubikey",
    ]
    assert "ccd_confirmed" not in auth_monthly_ids
    assert [c["id"] for c in r_monthly_auth["items"][0]["checks"]] == [475778, 444678, 355246, 397224, 405133]

    r_auth = WC.compose_readiness(base, release_kind="hotfix", targets=["authenticator"])
    auth_ids = [it["id"] for it in r_auth["items"]]
    assert auth_ids == [
        "build_access", "mcp_servers", "m365_access", "teams_notify",
        "adx_access", "play_console_api", "play_console_access", "saw_ame", "yubikey",
    ]
    assert "ccd_confirmed" not in auth_ids
    assert "oncall_now" not in auth_ids
    assert "oncall_window" not in auth_ids
    auth_defs = [c["id"] for c in r_auth["items"][0]["checks"]]
    assert auth_defs == [475778, 444678, 355246, 397224]

    r_sdk = WC.compose_readiness(base, release_kind="hotfix", targets=["sdk"])
    sdk_ids = [it["id"] for it in r_sdk["items"]]
    assert sdk_ids == ["build_access", "mcp_servers", "m365_access", "teams_notify", "saw_ame", "yubikey"]
    assert [c["id"] for c in r_sdk["items"][0]["checks"]] == [3033, 2519]

    r_both = WC.compose_readiness(base, release_kind="hotfix", targets=["sdk", "authenticator"])
    both_defs = [c["id"] for c in r_both["items"][0]["checks"]]
    assert both_defs == [3033, 2519, 475778, 444678, 355246, 397224]


def test_workflow_cache_isolates_monthly_and_hotfix_runs():
    st_monthly = ReleaseState(release_id="2026-12", ccd="2026-12-09")
    st_monthly_sdk = ReleaseState(release_id="2026-12-09-sdk", ccd="2026-12-09", targets=["sdk"])
    st_monthly_auth = ReleaseState(release_id="2026-12-09-auth", ccd="2026-12-09", targets=["authenticator"])
    st_auth_hf = ReleaseState(
        release_id="2026-12-16-hotfix",
        ccd="2026-12-16",
        release_kind="hotfix",
        targets=["authenticator"],
        hotfix={"source_branch": "release/2026/11/11", "branch_date": "2026-12-16"},
    )
    st_sdk_hf = ReleaseState(
        release_id="2026-12-16-sdk",
        ccd="2026-12-16",
        release_kind="hotfix",
        targets=["sdk"],
        hotfix={"branch_date": "2026-12-16"},
    )

    o_monthly = Orchestrator(CONFIG, st_monthly, step_defaults={})
    o_monthly_sdk = Orchestrator(CONFIG, st_monthly_sdk, step_defaults={})
    o_monthly_auth = Orchestrator(CONFIG, st_monthly_auth, step_defaults={})
    o_auth = Orchestrator(CONFIG, st_auth_hf, step_defaults={})
    o_sdk = Orchestrator(CONFIG, st_sdk_hf, step_defaults={})
    o_monthly_2 = Orchestrator(CONFIG, st_monthly, step_defaults={})

    assert [p.id for p in o_monthly.workflow.phases] == [p.id for p in o_monthly_2.workflow.phases]
    assert len(o_monthly.workflow.phases) == 9
    assert len(o_monthly_sdk.workflow.phases) == 6
    assert len(o_monthly_auth.workflow.phases) == 9
    assert len(o_auth.workflow.phases) == 7
    assert len(o_sdk.workflow.phases) == 4
    assert o_auth.gate.config["items"][0]["checks"][0]["id"] == 475778
    assert len(o_monthly.gate.checklist()["items"]) == 12
    assert len(o_monthly_sdk.gate.checklist()["items"]) == 9
    assert len(o_monthly_auth.gate.checklist()["items"]) == 11
    assert len(o_auth.gate.checklist()["items"]) == 9
    assert len(o_sdk.gate.checklist()["items"]) == 6


def test_integration_plan_respects_direct_release_branch_for_auth_only_regular(monkeypatch):
    """Authenticator-only regular releases cut `release/*` directly from `working-release/*`, so
    `_git_write_plans.integration_plan` must produce 0 operations when `integration_needed=False`
    (without even requiring a local git clone) and ONLY the Integration PR (`release-integration/*`
    -> `working`) with NO Freeze PR when `integration_needed=True`."""
    from types import SimpleNamespace
    from steps.finalize import _git_write_plans as GWP

    # Case 1: direct_release_branch=True, integration_needed=False -> 0 PRs, no git clone needed
    st_no_ri = ReleaseState(
        release_id="2026-12-09-auth",
        ccd="2026-12-09",
        release_kind="monthly",
        targets=["authenticator"],
    )
    st_no_ri.versions = {"authenticator": "release/2026/12/09"}
    st_no_ri.set_step("finalize", "cut_ri_branch", StepState(
        status="done",
        data={
            "direct_release_branch": True,
            "integration_needed": False,
            "working_release_branch": "working-release/2026/12/09",
            "release_branch": "release/2026/12/09",
            "ri_branch": "",
            "source_branch": "working",
        },
    ))
    orch_no_ri = Orchestrator(CONFIG, st_no_ri, step_defaults={})
    monkeypatch.setattr(GWP.G, "remote_url", lambda _p: (_ for _ in ()).throw(AssertionError("should not touch git")))
    plan_empty = GWP.integration_plan(
        orch_no_ri.context("finalize", "integ_prs"),
        SimpleNamespace(release=st_no_ri.release_id, repos=None, pbi=None, pbi_title=None),
    )
    assert plan_empty.operations == ()

    # Case 2: direct_release_branch=True, integration_needed=True -> ONLY Integration PR, NO Freeze PR
    st_ri = ReleaseState(
        release_id="2026-12-09-auth",
        ccd="2026-12-09",
        release_kind="monthly",
        targets=["authenticator"],
    )
    st_ri.versions = {"authenticator": "release/2026/12/09"}
    st_ri.set_step("finalize", "cut_ri_branch", StepState(
        status="done",
        data={
            "direct_release_branch": True,
            "integration_needed": True,
            "working_release_branch": "working-release/2026/12/09",
            "release_branch": "release/2026/12/09",
            "ri_branch": "release-integration/2026/12/09",
            "source_branch": "working",
        },
    ))
    orch_ri = Orchestrator(CONFIG, st_ri, step_defaults={})
    monkeypatch.setattr(
        GWP.G, "remote_url",
        lambda _p: "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android",
    )
    monkeypatch.setattr(
        GWP.PR, "provider_repository_urls",
        lambda _t: ["https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android"],
    )
    monkeypatch.setattr(GWP.G, "clean_repository", lambda _p: None)
    monkeypatch.setattr(GWP, "_tip", lambda _t, name: "a" * 40 if "integration" in name else "b" * 40)
    monkeypatch.setattr(GWP, "_find", lambda _t, _h, _b: None)
    monkeypatch.setattr(GWP.G, "plan_ri", lambda *_a, **_kw: {"commit": False, "commit_id": "a" * 40})
    plan_ri = GWP.integration_plan(
        orch_ri.context("finalize", "integ_prs"),
        SimpleNamespace(release=st_ri.release_id, repos=None, pbi="987654", pbi_title=None),
    )
    pr_ops = [op for op in plan_ri.operations if op.kind == "integration.create"]
    assert len(pr_ops) == 1
    assert pr_ops[0].content["kind"] == "integration"
    assert pr_ops[0].target["head"] == "release-integration/2026/12/09"
    assert pr_ops[0].target["base"] == "working"


def test_board_view_sdk_hotfix_comms_and_auth_cut_branches_actions(tmp_path):
    """SDK-only hotfix partner comms reports manual-only (not monthly Phase 2 heartbeat),
    Auth-only regular `build_verify.cut_branches` exposes `set_ccd`, `trigger-auth-rc-build` is
    fenced in `UNSANDBOXED_PROD_AUTO_WRITES`, and `_month_prefix` handles suffixed release IDs."""
    from orchestrator import board_view as BV, environment as ENV
    from tools.pipelines import orchestrator as ORCH_PL

    assert "trigger-auth-rc-build" in ENV.UNSANDBOXED_PROD_AUTO_WRITES
    assert ORCH_PL._month_prefix("2026-12-16-sdk") == "2026-12"
    assert ORCH_PL._month_prefix("2026-12-16-auth") == "2026-12"
    assert ORCH_PL._month_prefix("2026-12") == "2026-12"

    runs_root = str(tmp_path / "runs")
    st_sdk_hf = ReleaseState(
        release_id="2026-12-16-sdk-hotfix",
        ccd="2026-12-16",
        release_kind="hotfix",
        targets=["sdk"],
        hotfix={"branch_date": "2026-12-16"},
    )
    orch_sdk_hf = Orchestrator(CONFIG, st_sdk_hf, step_defaults={})
    snap_sdk = BV.build_board_snapshot(orch_sdk_hf, runs_root=runs_root, config_path=CONFIG)
    ps = snap_sdk["drain_journal"]["partner_status"]
    assert ps["active"] is False
    assert "SDK Hotfix" in ps["status_label"]
    assert ps["next_at"] is None

    st_auth = ReleaseState(
        release_id="2026-12-09-auth",
        ccd="2026-12-09",
        release_kind="monthly",
        targets=["authenticator"],
    )
    orch_auth = Orchestrator(CONFIG, st_auth, step_defaults={})
    snap_auth = BV.build_board_snapshot(orch_auth, runs_root=runs_root, config_path=CONFIG)
    bv_phase = next(p for p in snap_auth["phases"] if p["id"] == "build_verify")
    cut_step = next(s for s in bv_phase["steps"] if s["id"] == "cut_branches")
    assert "set_ccd" in cut_step["available_actions"]
    assert snap_auth["capabilities"]["uses_pipeline_3155"] is False
    assert snap_auth["capabilities"]["can_change_ccd"] is True
    assert snap_sdk["capabilities"]["uses_pipeline_3155"] is False
    assert snap_sdk["capabilities"]["can_change_ccd"] is False


def test_dynamic_composition_inherits_base_yaml_and_dynamic_command_resolution():
    """Single-target regular workflows project dynamically from `base_phases_cfg` (no static drift),
    `ReleaseScope` drives capabilities uniformly, and `hotfix_cmd._resolve_target` resolves the
    active workflow's RC-trigger step dynamically without hardcoded fallbacks."""
    from copy import deepcopy
    from orchestrator.commands import hotfix_cmd

    base = deepcopy(_base_phases())
    # Mutate base config: change preflight availability & inject a new shared step
    preflight = next(p for p in base["phases"] if p["id"] == "preflight")
    preflight["available"] = "CCD-10"
    preflight["steps"].append({"id": "custom_shared_check", "depends_on": []})
    partner = next(p for p in base["phases"] if p["id"] == "partner")
    partner["steps"].append({"id": "custom_store", "depends_on": ["approvals"]})

    sdk_cfg = WC.compose_workflow(base, release_kind="monthly", targets=["sdk"])
    auth_cfg = WC.compose_workflow(base, release_kind="monthly", targets=["authenticator"])
    hf_auth_cfg = WC.compose_workflow(base, release_kind="hotfix", targets=["authenticator"])

    sdk_pf = next(p for p in sdk_cfg["phases"] if p["id"] == "preflight")
    auth_pf = next(p for p in auth_cfg["phases"] if p["id"] == "preflight")
    assert sdk_pf["available"] == "CCD-10"
    assert auth_pf["available"] == "CCD-10"
    assert "custom_shared_check" in [s["id"] for s in sdk_pf["steps"]]
    assert "custom_shared_check" in [s["id"] for s in auth_pf["steps"]]
    # Auth rollout tail inherited dynamically by both monthly auth-only and hotfix auth-only
    for cfg in (auth_cfg, hf_auth_cfg):
        p_partner = next(p for p in cfg["phases"] if p["id"] == "partner")
        assert "custom_store" in [s["id"] for s in p_partner["steps"]]

    # Dynamic RC-trigger resolution via workflow graph
    orch_auth_reg = Orchestrator(
        CONFIG,
        ReleaseState(release_id="2026-12-09-auth", ccd="2026-12-09", release_kind="monthly", targets=["authenticator"]),
        step_defaults={},
    )
    orch_auth_hf = Orchestrator(
        CONFIG,
        ReleaseState(
            release_id="2026-12-16-auth-hotfix",
            ccd="2026-12-16",
            release_kind="hotfix",
            targets=["authenticator"],
            hotfix={"source_branch": "release/2026/11/11", "branch_date": "2026-12-16"},
        ),
        step_defaults={},
    )
    orch_sdk_reg = Orchestrator(
        CONFIG,
        ReleaseState(release_id="2026-12-09-sdk", ccd="2026-12-09", release_kind="monthly", targets=["sdk"]),
        step_defaults={},
    )
    assert hotfix_cmd._resolve_target(orch_auth_reg)[0] == "build_verify"
    assert hotfix_cmd._resolve_target(orch_auth_hf)[0] == "hotfix_prep"
    with pytest.raises(ValueError, match="does not include"):
        hotfix_cmd._resolve_target(orch_sdk_reg)
