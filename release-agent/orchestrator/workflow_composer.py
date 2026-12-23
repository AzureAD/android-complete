# Copyright (c) Microsoft Corporation. All rights reserved.
"""Modular workflow, Entry Gate, and top-card block composition by (release_kind, targets)."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable

from tools.coordinates import coords

CANONICAL_TARGETS: tuple[str, ...] = ("sdk", "authenticator")
VALID_RELEASE_KINDS: frozenset[str] = frozenset({"monthly", "hotfix"})


def normalize_targets(targets: Iterable[str] | None, *, release_kind: str = "monthly") -> list[str]:
    """Validate and canonically order a target subset of ('sdk', 'authenticator')."""
    if release_kind not in VALID_RELEASE_KINDS:
        raise ValueError(f"Unsupported release_kind {release_kind!r}; expected one of: monthly, hotfix")
    if targets is None:
        return list(CANONICAL_TARGETS) if release_kind == "monthly" else ["authenticator"]
    raw = [str(t).strip().lower() for t in targets if str(t).strip()]
    if not raw:
        raise ValueError("Release targets must be a non-empty subset of ['sdk', 'authenticator']")
    unknown = [t for t in raw if t not in CANONICAL_TARGETS]
    if unknown:
        raise ValueError(f"Unknown release target(s): {', '.join(unknown)}")
    ordered = [t for t in CANONICAL_TARGETS if t in raw]
    if release_kind == "monthly" and ordered != list(CANONICAL_TARGETS):
        raise ValueError("Monthly releases must target both 'sdk' and 'authenticator'")
    return ordered


def _ado_build_check(name: str, pipeline_key: str) -> dict[str, Any]:
    p = coords.pipeline(pipeline_key)
    org = p["org"].rstrip("/")
    proj = p["project"]
    pid = p["def"]
    return {
        "type": "ado_build_def",
        "name": name,
        "org": f"{org}/",
        "project": proj,
        "id": pid,
        "url": f"{org}/{proj}/_build?definitionId={pid}",
    }


def _hotfix_phases(targets: list[str], *, source_branch: str | None = None) -> list[dict[str, Any]]:
    has_sdk = "sdk" in targets
    has_auth = "authenticator" in targets
    norm_source = str(source_branch or "").strip().removeprefix("refs/heads/")
    include_auth_bug_bash = has_auth and not has_sdk and norm_source == "working"
    phases: list[dict[str, Any]] = []

    if has_sdk:
        phases.extend([
            {
                "id": "sdk_hotfix_prep",
                "name": "SDK Hotfix Setup & Branches",
                "depends_on": [],
                "steps": [
                    {"id": "trigger_pipeline", "depends_on": []},
                    {"id": "branch_setup", "depends_on": ["trigger_pipeline"]},
                    {"id": "commit_changes", "depends_on": ["branch_setup"]},
                ],
            },
            {
                "id": "sdk_hotfix_rc",
                "name": "SDK Hotfix RC Validation",
                "depends_on": ["sdk_hotfix_prep"],
                "show_pipeline_runs": True,
                "steps": [
                    {"id": "approve_rc_testing", "depends_on": ["sdk_hotfix_prep.commit_changes"]},
                    {"id": "mrwp_ecs", "depends_on": ["approve_rc_testing"]},
                    {"id": "mrwp_local", "depends_on": ["approve_rc_testing"]},
                    {"id": "rc_gate", "depends_on": ["mrwp_ecs", "mrwp_local"]},
                ],
            },
            {
                "id": "sdk_hotfix_publish",
                "name": "SDK Hotfix Publish & PRs",
                "depends_on": ["sdk_hotfix_rc"],
                "steps": [
                    {"id": "approve_publish", "depends_on": ["sdk_hotfix_rc.rc_gate"]},
                    {"id": "publish_and_branches", "depends_on": ["approve_publish"]},
                    {"id": "release_prs", "depends_on": ["publish_and_branches"]},
                    {"id": "release_prs_merged", "depends_on": ["release_prs"]},
                    {"id": "approve_release_notes", "depends_on": ["release_prs_merged"]},
                    {"id": "verify_publication", "depends_on": ["approve_release_notes"]},
                ],
            },
        ])

    if has_auth:
        prep_phase_deps = ["sdk_hotfix_publish"] if has_sdk else []
        cut_step_deps = ["sdk_hotfix_publish.verify_publication"] if has_sdk else []
        prep_steps = [{"id": "cut_branches", "depends_on": cut_step_deps}]
        if has_sdk:
            prep_steps.append({"id": "update_sdk_versions", "depends_on": ["cut_branches"]})
            prep_steps.append({"id": "commit_changes", "depends_on": ["update_sdk_versions"]})
        else:
            prep_steps.append({"id": "commit_changes", "depends_on": ["cut_branches"]})
        prep_steps.append({"id": "trigger_rc_build", "depends_on": ["commit_changes"]})
        phases.extend([
            {
                "id": "hotfix_prep",
                "name": "Hotfix Branch Setup & RC Trigger",
                "depends_on": prep_phase_deps,
                "steps": prep_steps,
            },
            {
                "id": "build_verify",
                "name": "RC Build & Test Verification",
                "depends_on": ["hotfix_prep"],
                "show_pipeline_runs": True,
                "steps": [
                    {"id": "auth_ecs", "depends_on": ["hotfix_prep.trigger_rc_build"]},
                    {"id": "telemetry_verify", "depends_on": ["auth_ecs"]},
                    {"id": "auth_ecs_ui", "depends_on": ["auth_ecs"]},
                    {"id": "rc_report_generate", "depends_on": ["auth_ecs", "telemetry_verify", "auth_ecs_ui"]},
                    {"id": "rc_report_notify", "depends_on": ["rc_report_generate"]},
                    {"id": "rc_report_gate", "depends_on": ["rc_report_generate"]},
                ],
            },
            *(
                [
                    {
                        "id": "bug_bash",
                        "name": "Bug Bash (Authenticator)",
                        "depends_on": ["build_verify"],
                        "steps": [
                            {"id": "clone_plans_auth", "depends_on": ["build_verify.rc_report_gate"]},
                            {"id": "ui_test_status", "depends_on": ["clone_plans_auth"]},
                            {
                                "id": "ui_failures",
                                "name": "Investigate & resolve UI automation failures",
                                "kind": "human_action",
                                "depends_on": ["ui_test_status"],
                            },
                            {"id": "distribute_tests", "depends_on": ["ui_test_status"]},
                            {"id": "send_invite", "depends_on": ["clone_plans_auth"]},
                            {"id": "activate_chat", "depends_on": ["send_invite"]},
                            {"id": "bugbash_updates", "depends_on": ["ui_test_status", "distribute_tests", "activate_chat"]},
                        ],
                    }
                ]
                if include_auth_bug_bash
                else []
            ),
            {
                "id": "finalize",
                "name": "Freeze & Integration PRs",
                "depends_on": ["bug_bash"] if include_auth_bug_bash else ["build_verify"],
                "steps": [
                    {
                        "id": "cut_ri_branch",
                        "depends_on": (
                            ["bug_bash.bugbash_updates", "bug_bash.ui_failures"]
                            if include_auth_bug_bash
                            else ["build_verify.rc_report_gate"]
                        ),
                    },
                    {"id": "integ_prs", "depends_on": ["cut_ri_branch"]},
                    {"id": "integ_prs_merged", "depends_on": ["integ_prs"]},
                ],
            },
            {
                "id": "rollout_start",
                "name": "Authenticator Rollout Start",
                "depends_on": ["finalize"],
                "steps": [
                    {"id": "identify_auth_build", "depends_on": ["finalize.integ_prs_merged"]},
                    {"id": "tag_authenticator", "depends_on": ["identify_auth_build"]},
                    {"id": "wiki_payload", "depends_on": ["identify_auth_build"]},
                    {"id": "signoff_start", "depends_on": ["identify_auth_build"]},
                    {"id": "upload_alpha", "depends_on": ["signoff_start"]},
                    {"id": "verify_alpha_uploaded", "depends_on": ["upload_alpha"]},
                    {"id": "upload_whats_new", "depends_on": ["verify_alpha_uploaded"]},
                    {"id": "beta_play_store", "depends_on": ["upload_whats_new"]},
                ],
            },
            {
                "id": "monitor",
                "name": "Monitoring & Ring Advancement",
                "depends_on": ["rollout_start"],
                "steps": [
                    {"id": "bake_beta", "depends_on": ["rollout_start.beta_play_store"]},
                    {"id": "prod_5_play_store", "depends_on": ["bake_beta"]},
                    {"id": "bake_prod_5", "depends_on": ["prod_5_play_store"]},
                    {"id": "prod_25_play_store", "depends_on": ["bake_prod_5"]},
                    {"id": "bake_prod_25", "depends_on": ["prod_25_play_store"]},
                    {"id": "prod_50_play_store", "depends_on": ["bake_prod_25"]},
                    {"id": "bake_prod_50", "depends_on": ["prod_50_play_store"]},
                    {"id": "prod_100_play_store", "depends_on": ["bake_prod_50"]},
                    {"id": "bake_prod_100", "depends_on": ["prod_100_play_store"]},
                ],
            },
            {
                "id": "partner",
                "name": "Partner Stores",
                "depends_on": ["monitor"],
                "steps": [
                    {"id": "china", "depends_on": ["monitor.bake_prod_100"]},
                    {"id": "samsung", "depends_on": ["monitor.bake_prod_100"]},
                    {"id": "ngms", "depends_on": ["monitor.bake_prod_100"]},
                    {"id": "teams_dev", "depends_on": ["ngms"]},
                    {"id": "approvals", "depends_on": ["china", "samsung", "ngms", "teams_dev"]},
                    {"id": "final_notice", "depends_on": ["approvals"]},
                ],
            },
            {
                "id": "cleanup",
                "name": "Machine Cleanup & Teardown",
                "depends_on": ["partner"],
                "steps": [
                    {
                        "id": "remove_local_autostart",
                        "name": "Remove local auto-start & wake-drain tasks",
                        "kind": "human_action",
                        "depends_on": ["partner.final_notice"],
                    },
                ],
            },
        ])
    else:
        phases.append({
            "id": "cleanup",
            "name": "Machine Cleanup & Teardown",
            "depends_on": ["sdk_hotfix_publish"],
            "steps": [
                {
                    "id": "remove_local_autostart",
                    "name": "Remove local auto-start & wake-drain tasks",
                    "kind": "human_action",
                    "depends_on": ["sdk_hotfix_publish.verify_publication"],
                },
            ],
        })

    for idx, phase in enumerate(phases):
        phase["checklist_phase"] = idx
    return phases


def compose_workflow(
    base_phases_cfg: dict[str, Any],
    *,
    release_kind: str = "monthly",
    targets: Iterable[str] | None = None,
    source_branch: str | None = None,
) -> dict[str, Any]:
    """Compose raw workflow config for `(release_kind, targets, source_branch)`.

    Monthly passes `base_phases_cfg` through verbatim so synthetic unit-test
    fixtures and the production monthly `config/phases.yaml` compile unchanged.
    """
    if release_kind == "monthly":
        return deepcopy(base_phases_cfg)
    norm_targets = normalize_targets(targets, release_kind=release_kind)
    out: dict[str, Any] = {}
    if isinstance(base_phases_cfg, dict) and "version" in base_phases_cfg:
        out["version"] = base_phases_cfg["version"]
    out["phases"] = _hotfix_phases(norm_targets, source_branch=source_branch)
    return out


def compose_readiness(
    base_readiness_cfg: dict[str, Any] | None,
    *,
    release_kind: str = "monthly",
    targets: Iterable[str] | None = None,
) -> dict[str, Any] | None:
    """Filter/tailor Entry Gate readiness items for `(release_kind, targets)`."""
    if base_readiness_cfg is None or release_kind == "monthly":
        return base_readiness_cfg
    norm_targets = normalize_targets(targets, release_kind=release_kind)
    has_sdk = "sdk" in norm_targets
    has_auth = "authenticator" in norm_targets

    keep_ids: list[str] = ["build_access", "mcp_servers", "m365_access", "teams_notify"]
    if has_auth:
        keep_ids.extend(["adx_access", "play_console_api", "play_console_access"])
    keep_ids.extend(["saw_ame", "yubikey"])
    keep_set = set(keep_ids)

    checks: list[dict[str, Any]] = []
    if has_sdk:
        checks.extend([
            _ado_build_check("Hot fix Pipeline (Engineering #3033)", "sdk_hotfix"),
            _ado_build_check("Monthly Release Work Pipeline / MRWP (Engineering #2519)", "mrwp"),
        ])
    if has_auth:
        checks.extend([
            _ado_build_check("AndroidBuildBroker1ES (One #475778)", "auth_build"),
            _ado_build_check("Authenticator Post-Build UI Tests (One #444678)", "auth_test"),
            _ado_build_check("AndroidBuild-1ES (One #355246)", "auth_release_app"),
            _ado_build_check("AndroidBuildRelease (One #397224)", "auth_signoff"),
        ])

    cfg = deepcopy(base_readiness_cfg)
    filtered: list[dict[str, Any]] = []
    for item in cfg.get("items") or []:
        if not isinstance(item, dict) or item.get("id") not in keep_set:
            continue
        item_copy = deepcopy(item)
        if item_copy["id"] == "build_access":
            item_copy["checks"] = checks
        filtered.append(item_copy)
    cfg["items"] = filtered
    return cfg


def top_card_ids_for(release_kind: str, targets: Iterable[str] | None = None) -> tuple[str, ...]:
    """Return the ordered top-card ids for `(release_kind, targets)`."""
    if release_kind == "monthly":
        return (
            "orchestrator_pipeline",
            "mrwp",
            "auth_build_ecs",
            "auth_ui_testing",
            "bug_bash_suites",
            "sdk_versions",
            "release_prs",
            "play_rollout",
        )
    norm_targets = normalize_targets(targets, release_kind=release_kind)
    if norm_targets == ["authenticator"]:
        return (
            "hotfix_branches",
            "auth_build_ecs",
            "auth_ui_testing",
            "sdk_versions",
            "release_prs",
            "play_rollout",
        )
    if norm_targets == ["sdk"]:
        return (
            "sdk_hotfix_pipeline",
            "mrwp",
            "sdk_versions",
            "release_prs",
        )
    return (
        "sdk_hotfix_pipeline",
        "mrwp",
        "hotfix_branches",
        "auth_build_ecs",
        "auth_ui_testing",
        "sdk_versions",
        "release_prs",
        "play_rollout",
    )
