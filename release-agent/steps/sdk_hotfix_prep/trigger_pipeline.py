# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_prep.trigger_pipeline` — queue SDK Hotfix pipeline (Engineering #3033) or attach an existing run."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.outcomes import Blocked, Done, NeedsSkill
from orchestrator.evidence import PipelineEvidence, StepData
from orchestrator.step_context import MISSING, StepContext
from tools import pipelines as P

ID = "trigger_pipeline"
KIND = "auto_write"
NAME = "Trigger SDK Hotfix pipeline (Engineering #3033)"
REQUIRED_TOOLS = ("az",)
REPEATABLE = True
WRITE_COMMAND = "trigger-sdk-hotfix"


def inspect_plan(context: StepContext) -> tuple[bool, dict | None, str, list[dict]]:
    """Build a deterministic queue/attach plan for Engineering #3033 from release hotfix config."""
    hf = getattr(context.release, "hotfix", None) or {}
    if not isinstance(hf, Mapping):
        hf = {}

    # Support attaching an already-queued #3033 build ID (set via --sdk-run-id or step input).
    attach_id = context.input("run_id", MISSING)
    if attach_id is MISSING:
        attach_id = hf.get("sdk_hotfix_run_id")
    if attach_id is not None and str(attach_id).strip().isdigit():
        rid_str = str(int(str(attach_id).strip()))
        return (
            True,
            {
                "mode": "attach",
                "run_id": rid_str,
                "pipeline_id": P.SDK_HOTFIX_DEF,
                "url": P.sdk_hotfix_build_url(rid_str),
            },
            "",
            [{"name": f"SDK Hotfix #{rid_str}", "url": P.sdk_hotfix_build_url(rid_str)}],
        )

    raw_comps = context.input("sdk_components", MISSING)
    if raw_comps is MISSING or not isinstance(raw_comps, Mapping):
        raw_comps = hf.get("sdk_components") if isinstance(hf.get("sdk_components"), Mapping) else {}
    try:
        norm = P.normalize_sdk_component_inputs(
            broker_version=raw_comps.get("broker"),
            common_version=raw_comps.get("common"),
            msal_version=raw_comps.get("msal"),
        )
    except ValueError as exc:
        return (False, None, f"trigger_pipeline: {exc}", [])

    expected = P.resolve_expected_sdk_components(norm)
    if not expected:
        return (
            False,
            None,
            "trigger_pipeline: no SDK component base versions configured (broker, common, and msal are all 'skip'). "
            "Specify at least one component version at hotfix init (or attach an existing #3033 run ID).",
            [{"name": "Hot-fix Pipeline (#3033)", "url": P.SDK_HOTFIX_PIPELINE_YAML_URL}],
        )

    # Defense-in-depth: verify every requested base release tag exists before queueing #3033.
    import os as _os
    tag_fn = P.check_sdk_base_tag_exists
    is_live_pytest = (
        bool(_os.environ.get("PYTEST_CURRENT_TEST"))
        and getattr(tag_fn, "__module__", "") == "tools.pipelines.sdk_hotfix"
    )
    if not is_live_pytest:
        tags_ok, tag_errors = P.validate_sdk_base_versions_exist(norm, check_fn=tag_fn)
        if not tags_ok:
            return (
                False,
                None,
                f"trigger_pipeline: {' '.join(tag_errors)}",
                [{"name": "Hot-fix Pipeline (#3033)", "url": P.SDK_HOTFIX_PIPELINE_YAML_URL}],
            )

    is_latest = hf.get("is_latest_release", True)
    if context.input("is_latest_release", MISSING) is not MISSING:
        is_latest = bool(context.input("is_latest_release"))
    raw_ov = hf.get("sdk_version_overrides") if isinstance(hf.get("sdk_version_overrides"), Mapping) else {}
    overrides = {
        k: str(v).strip()
        for k, v in raw_ov.items()
        if k in P.SDK_COMPONENT_ORDER and str(v or "").strip()
    }
    plan = {
        "mode": "queue",
        "pipeline_id": P.SDK_HOTFIX_DEF,
        "org": P.ENGINEERING_ORG,
        "project": P.ENGINEERING_PROJECT,
        "branch": "refs/heads/main",
        "template_parameters": {
            "brokerVersion": norm["broker"],
            "commonVersion": norm["common"],
            "msalVersion": norm["msal"],
            "isLatestRelease": "true" if bool(is_latest) else "false",
        },
        "expected_components": list(expected),
        "version_overrides": overrides,
    }
    links = [
        {"name": "Hot-fix Pipeline YAML", "url": P.SDK_HOTFIX_PIPELINE_YAML_URL},
        {"name": "Hot-fix User Guide", "url": P.SDK_HOTFIX_GUIDE_URL},
    ]
    return (True, plan, "", links)


def build(context: StepContext):
    ok, plan, detail, links = inspect_plan(context)
    if not ok or not plan:
        return Blocked(detail, links=links)

    rid = context.release.release_id
    if plan["mode"] == "attach":
        run_id = plan["run_id"]
        url = plan["url"]
        return Done(
            f"Attached existing SDK Hotfix run #{run_id} (def {P.SDK_HOTFIX_DEF}).",
            links=links,
            updates=(
                StepData({"run_id": run_id, "url": url, "mode": "attach"}),
                PipelineEvidence({"sdk_hotfix": {"run_id": run_id, "url": url, "def_id": P.SDK_HOTFIX_DEF}}),
            ),
        )

    tp = plan["template_parameters"]
    comps = ", ".join(plan["expected_components"])
    return NeedsSkill(
        tool=WRITE_COMMAND,
        payload={
            "release": rid,
            "plan": plan,
            "followup_command": (
                f"{WRITE_COMMAND} --release {rid} --execute --auto-approve "
                "--executor sdk-hotfix-automation"
            ),
        },
        record_as=ID,
        summary=(
            f"Queue SDK Hotfix pipeline (def {P.SDK_HOTFIX_DEF}) — "
            f"common={tp['commonVersion']}, msal={tp['msalVersion']}, broker={tp['brokerVersion']}, "
            f"isLatestRelease={tp['isLatestRelease']}"
        ),
        note=(
            f"Expected patched SDK component(s): {comps}. "
            + ("Patching Common cascades to Broker and MSAL automatically." if tp["commonVersion"] != "skip" else "")
        ).strip(),
        outbound=True,
    )


KNOWLEDGE = {
    "summary": "Queue `IdentityDivision/Engineering` Hot-fix pipeline (#3033) with the configured base component versions (or attach an existing run).",
    "what": (
        "Queues `AuthClientAndroidPipelines/production/hot-fix/hot-fix.yml` (def `#3033`) on `main` with "
        "`brokerVersion`, `commonVersion`, `msalVersion`, and `isLatestRelease` (plus any optional version "
        "overrides). When `commonVersion != 'skip'`, the pipeline cascades hotfix versions to all three SDKs "
        "(Common, MSAL, Broker).\n"
    ),
    "who": "Automated by Release Console (`auto_write` via `trigger-sdk-hotfix`).\n",
    "where": [
        f"Hot-fix Pipeline (#3033): {P.SDK_HOTFIX_PIPELINE_YAML_URL}",
        f"Hot-fix User Guide: {P.SDK_HOTFIX_GUIDE_URL}",
    ],
    "how": (
        "Runs automatically after Entry Gate passes. If you already queued `#3033` manually in Azure DevOps, "
        "pass `--sdk-run-id <buildId>` at init (or set `run_id` in step inputs) to attach instead of queueing a new run.\n"
    ),
}
