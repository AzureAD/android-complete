# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for `orchestrator/workflow_composer.py` & workflow cache isolation."""
from __future__ import annotations

import os
import yaml
import pytest

from orchestrator import workflow_composer as WC
from orchestrator.engine import Orchestrator
from orchestrator.handlers import HandlerCatalog
from orchestrator.state import ReleaseState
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
    assert WC.normalize_targets(None, release_kind="monthly") == ["sdk", "authenticator"]
    assert WC.normalize_targets(None, release_kind="hotfix") == ["authenticator"]
    with pytest.raises(ValueError):
        WC.normalize_targets([], release_kind="hotfix")
    with pytest.raises(ValueError):
        WC.normalize_targets(["sdk"], release_kind="monthly")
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
        for step in phase.steps:
            assert "required" not in step.raw
            assert catalog.get(phase.id, step.id) is not None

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
    o_auth = Orchestrator(CONFIG, st_auth_hf, step_defaults={})
    o_sdk = Orchestrator(CONFIG, st_sdk_hf, step_defaults={})
    o_monthly_2 = Orchestrator(CONFIG, st_monthly, step_defaults={})

    assert [p.id for p in o_monthly.workflow.phases] == [p.id for p in o_monthly_2.workflow.phases]
    assert len(o_monthly.workflow.phases) == 9
    assert len(o_auth.workflow.phases) == 7
    assert len(o_sdk.workflow.phases) == 4
    assert o_auth.gate.config["items"][0]["checks"][0]["id"] == 475778
    assert len(o_monthly.gate.checklist()["items"]) == 12
    assert len(o_auth.gate.checklist()["items"]) == 9
    assert len(o_sdk.gate.checklist()["items"]) == 6
