# Copyright (c) Microsoft Corporation. All rights reserved.
"""Modular workflow, Entry Gate, and top-card block composition by (release_kind, targets)."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from tools.coordinates import coords

CANONICAL_TARGETS: tuple[str, ...] = ("sdk", "authenticator")
VALID_RELEASE_KINDS: frozenset[str] = frozenset({"monthly", "hotfix"})

# Target-specific steps inside `config/phases.yaml` used to dynamically project
# single-target regular releases without duplicating static phase definitions.
_SDK_ONLY_MONTHLY_STEPS: frozenset[tuple[str, str]] = frozenset({
    ("preflight", "notice"),
    ("preflight", "breaking"),
    ("preflight", "oneauth_access"),
    ("preflight", "cron"),
    ("ccd", "final_reminder"),
    ("build_verify", "checker_fired"),
    ("build_verify", "orchestrator_health"),
    ("build_verify", "mrwp_ecs"),
    ("build_verify", "mrwp_local"),
    ("bug_bash", "clone_plans_broker"),
    ("bug_bash", "notify_native_auth"),
    ("bug_bash", "native_auth_signoff"),
})
_AUTH_ONLY_MONTHLY_STEPS: frozenset[tuple[str, str]] = frozenset({
    ("preflight", "cg"),
    ("preflight", "vitals"),
    ("ccd", "localization"),
    ("ccd", "localization_pr"),
    ("build_verify", "auth_ecs"),
    ("build_verify", "auth_ecs_ui"),
    ("build_verify", "telemetry_verify"),
    ("bug_bash", "clone_plans_auth"),
})
_AUTH_ROLLOUT_TAIL_IDS: tuple[str, ...] = ("rollout_start", "monitor", "partner", "cleanup")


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
    return [t for t in CANONICAL_TARGETS if t in raw]


@dataclass(frozen=True)
class ReleaseScope:
    """Canonical, immutable capability model derived from `(release_kind, targets)`.

    Single source of truth for mode-dependent workflow, pipeline, branch, comms,
    and UI capabilities across `ReleaseState`, `ReleaseView`, CLI commands, and steps.
    """
    release_kind: str = "monthly"
    targets: tuple[str, ...] = CANONICAL_TARGETS

    def __post_init__(self) -> None:
        kind = str(self.release_kind or "monthly").strip().lower()
        norm = tuple(normalize_targets(self.targets, release_kind=kind))
        object.__setattr__(self, "release_kind", kind)
        object.__setattr__(self, "targets", norm)

    @classmethod
    def from_release(cls, obj: Any) -> "ReleaseScope":
        """Build a `ReleaseScope` from a `ReleaseScope`, `ReleaseState`, `ReleaseView`, or mapping."""
        if isinstance(obj, cls):
            return obj
        if isinstance(obj, Mapping):
            kind = obj.get("release_kind") or "monthly"
            raw_targets = obj.get("targets")
        else:
            kind = getattr(obj, "release_kind", None) or "monthly"
            raw_targets = getattr(obj, "targets", None)
        return cls(
            release_kind=str(kind).strip().lower() or "monthly",
            targets=tuple(raw_targets) if raw_targets is not None else (
                CANONICAL_TARGETS if str(kind).strip().lower() != "hotfix" else ("authenticator",)
            ),
        )

    @property
    def is_monthly(self) -> bool:
        return self.release_kind == "monthly"

    @property
    def is_hotfix(self) -> bool:
        return self.release_kind == "hotfix"

    @property
    def has_sdk(self) -> bool:
        return "sdk" in self.targets

    @property
    def has_auth(self) -> bool:
        return "authenticator" in self.targets

    @property
    def is_sdk_only(self) -> bool:
        return self.targets == ("sdk",)

    @property
    def is_auth_only(self) -> bool:
        return self.targets == ("authenticator",)

    @property
    def is_combined(self) -> bool:
        return self.targets == CANONICAL_TARGETS

    @property
    def is_auth_only_regular(self) -> bool:
        return self.is_monthly and self.is_auth_only

    @property
    def uses_pipeline_3155(self) -> bool:
        """Only regular releases that include SDKs coordinate with Pipeline 3155 (CCD checker)."""
        return self.is_monthly and self.has_sdk

    @property
    def defers_release_branch(self) -> bool:
        """Authenticator-only regular releases cut `working-release/*` at CCD and defer `release/*` to freeze."""
        return self.is_auth_only_regular

    @property
    def can_change_ccd(self) -> bool:
        return self.is_monthly

    @property
    def has_bug_bash(self) -> bool:
        return self.is_monthly

    @property
    def has_rc_report(self) -> bool:
        return self.is_monthly or self.has_auth

    @property
    def has_auth_rollout(self) -> bool:
        return self.has_auth

    def default_release_id_base(self, anchor_date: str) -> str:
        """Return the canonical base release ID (before collision suffixing) for `anchor_date`."""
        if self.is_monthly:
            if self.is_sdk_only:
                return f"{anchor_date}-sdk"
            if self.is_auth_only:
                return f"{anchor_date}-auth"
            return anchor_date
        if self.is_sdk_only:
            return f"{anchor_date}-sdk-hotfix"
        if self.is_auth_only:
            return f"{anchor_date}-auth-hotfix"
        return f"{anchor_date}-sdk-auth-hotfix"

    def top_card_ids(self) -> tuple[str, ...]:
        """Dynamically compose the ordered top-card IDs from capabilities."""
        cards: list[str] = []
        if self.has_sdk:
            cards.append("orchestrator_pipeline" if self.is_monthly else "sdk_hotfix_pipeline")
            cards.append("mrwp")
        if self.has_auth and (self.is_hotfix or self.is_auth_only_regular):
            cards.append("hotfix_branches")
        if self.has_auth:
            cards.extend(("auth_build_ecs", "auth_ui_testing"))
        if self.has_bug_bash:
            cards.append("bug_bash_suites")
        cards.extend(("sdk_versions", "release_prs"))
        if self.has_auth_rollout:
            cards.append("play_rollout")
        return tuple(cards)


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


def _fallback_auth_rollout_tail_phases() -> list[dict[str, Any]]:
    return [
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
    ]


def _auth_rollout_tail_phases(base_phases_cfg: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Extract Authenticator rollout tail phases dynamically from `base_phases_cfg` (with safe fallback)."""
    by_id = {
        p.get("id"): deepcopy(p)
        for p in ((base_phases_cfg or {}).get("phases") or ())
        if isinstance(p, Mapping) and p.get("id")
    }
    if all(pid in by_id for pid in _AUTH_ROLLOUT_TAIL_IDS):
        return [by_id[pid] for pid in _AUTH_ROLLOUT_TAIL_IDS]
    return _fallback_auth_rollout_tail_phases()


def _cleanup_phase_from_base(
    base_phases_cfg: Mapping[str, Any] | None,
    *,
    depends_on_phase: str,
    depends_on_step: str,
) -> dict[str, Any]:
    """Clone the `cleanup` phase dynamically from `base_phases_cfg` and rewire its upstream dependency."""
    base_cleanup = next(
        (
            deepcopy(p)
            for p in ((base_phases_cfg or {}).get("phases") or ())
            if isinstance(p, Mapping) and p.get("id") == "cleanup"
        ),
        None,
    )
    if base_cleanup is None:
        return {
            "id": "cleanup",
            "name": "Machine Cleanup & Teardown",
            "depends_on": [depends_on_phase],
            "steps": [
                {
                    "id": "remove_local_autostart",
                    "name": "Remove local auto-start & wake-drain tasks",
                    "kind": "human_action",
                    "depends_on": [depends_on_step],
                },
            ],
        }
    base_cleanup["depends_on"] = [depends_on_phase]
    steps = list(base_cleanup.get("steps") or ())
    if steps:
        steps[0]["depends_on"] = [depends_on_step]
    base_cleanup["steps"] = steps
    return base_cleanup


def _prune_step_deps(
    phase_id: str,
    raw_deps: Iterable[str],
    kept_keys: set[str],
) -> list[str]:
    out: list[str] = []
    for dep in raw_deps or ():
        s = str(dep)
        full = s if "." in s else f"{phase_id}.{s}"
        if full in kept_keys:
            out.append(s)
    return out


_MONTHLY_PHASE_NAMES: dict[tuple[str, str], str] = {
    ("sdk", "build_verify"): "RC Builds & Quality Verification (SDK)",
    ("sdk", "bug_bash"): "Bug Bash & Manual Testing (SDK / Broker)",
    ("authenticator", "preflight"): "Pre-flight & Code Complete (Authenticator)",
    ("authenticator", "ccd"): "Code Complete Day (Authenticator)",
    ("authenticator", "build_verify"): "Branch Cut, RC Build & Quality Verification",
    ("authenticator", "bug_bash"): "Bug Bash & Manual Testing (Authenticator)",
    ("authenticator", "finalize"): "Freeze & Integration PRs (Authenticator)",
}


def _monthly_phases(base_phases_cfg: Mapping[str, Any], scope: ReleaseScope) -> list[dict[str, Any]]:
    """Dynamically project `config/phases.yaml` for a single-target regular release.

    Preserves `available` windows, `show_pipeline_runs`, and any newly added shared
    steps directly from `base_phases_cfg` instead of maintaining parallel static copies.
    """
    excluded_steps = (
        _AUTH_ONLY_MONTHLY_STEPS if scope.is_sdk_only else _SDK_ONLY_MONTHLY_STEPS
    )
    excluded_phases = (
        {"rollout_start", "monitor", "partner"} if scope.is_sdk_only else set()
    )
    target_key = scope.targets[0]

    raw_phases = [
        deepcopy(p)
        for p in ((base_phases_cfg or {}).get("phases") or ())
        if isinstance(p, Mapping) and p.get("id") not in excluded_phases
    ]

    # Build filtered phases and record all kept `phase.step` keys first so cross-phase
    # dependencies prune cleanly in one pass.
    projected: list[dict[str, Any]] = []
    kept_keys: set[str] = set()
    for phase in raw_phases:
        pid = str(phase["id"])
        if (target_key, pid) in _MONTHLY_PHASE_NAMES:
            phase["name"] = _MONTHLY_PHASE_NAMES[(target_key, pid)]

        if scope.is_auth_only and pid == "build_verify":
            steps = [
                {"id": "cut_branches", "depends_on": []},
                {"id": "trigger_rc_build", "depends_on": ["cut_branches"]},
            ]
            for st in phase.get("steps") or ():
                sid = str(st["id"])
                if (pid, sid) in excluded_steps:
                    continue
                st_copy = deepcopy(st)
                if sid == "auth_ecs":
                    st_copy["depends_on"] = ["trigger_rc_build"]
                steps.append(st_copy)
            phase["steps"] = steps
        elif scope.is_auth_only and pid == "finalize":
            phase["steps"] = [
                {"id": "cut_ri_branch", "depends_on": ["bug_bash.distribute_tests", "bug_bash.bugbash_updates"]},
                {"id": "integ_prs", "depends_on": ["cut_ri_branch"]},
                {"id": "integ_prs_merged", "depends_on": ["integ_prs"]},
            ]
        elif scope.is_sdk_only and pid == "cleanup":
            phase = _cleanup_phase_from_base(
                base_phases_cfg,
                depends_on_phase="finalize",
                depends_on_step="finalize.final_status_email",
            )
        else:
            phase["steps"] = [
                deepcopy(st)
                for st in (phase.get("steps") or ())
                if (pid, str(st["id"])) not in excluded_steps
            ]

        for st in phase["steps"]:
            kept_keys.add(f"{pid}.{st['id']}")
        projected.append(phase)

    kept_phase_ids = {str(p["id"]) for p in projected}
    for idx, phase in enumerate(projected):
        pid = str(phase["id"])
        phase["depends_on"] = [d for d in (phase.get("depends_on") or ()) if d in kept_phase_ids]
        for st in phase["steps"]:
            st["depends_on"] = _prune_step_deps(pid, st.get("depends_on") or (), kept_keys)
        phase["checklist_phase"] = idx
    return projected


def _hotfix_phases(base_phases_cfg: Mapping[str, Any], scope: ReleaseScope) -> list[dict[str, Any]]:
    phases: list[dict[str, Any]] = []

    if scope.has_sdk:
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

    if scope.has_auth:
        prep_phase_deps = ["sdk_hotfix_publish"] if scope.has_sdk else []
        cut_step_deps = ["sdk_hotfix_publish.verify_publication"] if scope.has_sdk else []
        prep_steps = [{"id": "cut_branches", "depends_on": cut_step_deps}]
        if scope.has_sdk:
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
            {
                "id": "finalize",
                "name": "Freeze & Integration PRs",
                "depends_on": ["build_verify"],
                "steps": [
                    {"id": "cut_ri_branch", "depends_on": ["build_verify.rc_report_gate"]},
                    {"id": "integ_prs", "depends_on": ["cut_ri_branch"]},
                    {"id": "integ_prs_merged", "depends_on": ["integ_prs"]},
                ],
            },
            *_auth_rollout_tail_phases(base_phases_cfg),
        ])
    else:
        phases.append(
            _cleanup_phase_from_base(
                base_phases_cfg,
                depends_on_phase="sdk_hotfix_publish",
                depends_on_step="sdk_hotfix_publish.verify_publication",
            )
        )

    for idx, phase in enumerate(phases):
        phase["checklist_phase"] = idx
    return phases


def compose_workflow(
    base_phases_cfg: dict[str, Any],
    *,
    release_kind: str = "monthly",
    targets: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Compose raw workflow config for `(release_kind, targets)`.

    Combined monthly (`targets == ['sdk', 'authenticator']`) passes `base_phases_cfg`
    through verbatim so synthetic unit-test fixtures and the production monthly
    `config/phases.yaml` compile unchanged.
    """
    scope = ReleaseScope(release_kind=release_kind, targets=tuple(normalize_targets(targets, release_kind=release_kind)))
    if scope.is_monthly and scope.is_combined:
        return deepcopy(base_phases_cfg)
    out: dict[str, Any] = {}
    if isinstance(base_phases_cfg, dict) and "version" in base_phases_cfg:
        out["version"] = base_phases_cfg["version"]
    out["phases"] = (
        _monthly_phases(base_phases_cfg, scope)
        if scope.is_monthly
        else _hotfix_phases(base_phases_cfg, scope)
    )
    return out


def compose_readiness(
    base_readiness_cfg: dict[str, Any] | None,
    *,
    release_kind: str = "monthly",
    targets: Iterable[str] | None = None,
) -> dict[str, Any] | None:
    """Filter/tailor Entry Gate readiness items for `(release_kind, targets)`."""
    if base_readiness_cfg is None:
        return None
    scope = ReleaseScope(release_kind=release_kind, targets=tuple(normalize_targets(targets, release_kind=release_kind)))
    if scope.is_monthly and scope.is_combined:
        return base_readiness_cfg

    keep_ids: list[str] = ["build_access"]
    if scope.uses_pipeline_3155:
        keep_ids.append("ccd_confirmed")
    keep_ids.extend(["mcp_servers", "m365_access", "teams_notify"])
    if scope.has_auth:
        keep_ids.append("adx_access")
    if scope.is_monthly:
        keep_ids.append("oncall_now")
    if scope.has_auth:
        keep_ids.extend(["play_console_api", "play_console_access"])
    if scope.is_monthly:
        keep_ids.append("oncall_window")
    keep_ids.extend(["saw_ame", "yubikey"])

    checks: list[dict[str, Any]] = []
    if scope.has_sdk:
        if scope.is_monthly:
            checks.extend([
                _ado_build_check("Code Complete Calendar Checker (Engineering #3155)", "checker"),
                _ado_build_check("Auth Client Android (Engineering #2828)", "orchestrator"),
                _ado_build_check("Monthly Release Work Pipeline / MRWP (Engineering #2519)", "mrwp"),
            ])
        else:
            checks.extend([
                _ado_build_check("Hot fix Pipeline (Engineering #3033)", "sdk_hotfix"),
                _ado_build_check("Monthly Release Work Pipeline / MRWP (Engineering #2519)", "mrwp"),
            ])
    if scope.has_auth:
        checks.extend([
            _ado_build_check("AndroidBuildBroker1ES (One #475778)", "auth_build"),
            _ado_build_check("Authenticator Post-Build UI Tests (One #444678)", "auth_test"),
            _ado_build_check("AndroidBuild-1ES (One #355246)", "auth_release_app"),
            _ado_build_check("Android Build Release (One #397224)", "auth_signoff"),
        ])
        if scope.is_monthly:
            checks.append(_ado_build_check("OneLocBuild Localization (One #405133)", "localization"))

    keep_set = set(keep_ids)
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
    scope = ReleaseScope(release_kind=release_kind, targets=tuple(normalize_targets(targets, release_kind=release_kind)))
    return scope.top_card_ids()
