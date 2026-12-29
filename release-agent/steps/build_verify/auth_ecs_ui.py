"""Step: `auth_ecs_ui` — verify Authenticator ECS post-build UI tests ran to completion + capture suites
(Phase 2, build_verify).

Modeled directly on `mrwp_local`:
  1. Follows the deterministic `authenticatorBuild` pipeline-resource link from `rcs[-1].auth.build`
     (captured by `auth_ecs`) to its post-build Firebase UI-test run (`msazure/One` def `444678`).
  2. Holds (`InProgress`) while the UI-test run hasn't started yet or is still running.
  3. Enforces the `stage_completion` rule: every stage must have executed (`pending`/`skipped`/`canceled`
     aborts block with recovery instructions; red/yellow stages do NOT block here because failing
     tests are data captured for the RC report).
  4. Captures both Firebase suites (`UIAutomator E2E Tests` and `Monthly UI Tests`) using
     `distinct_tests_pass_any` deduplication across Flank/ADO retry attempts (`Attempt 1`, `Attempt 2`, ...),
     stores `rcs[rc].auth.test` + `rcs[rc].auth.verdict`, and lets `rc_report_gate` enforce the
     per-suite `>=90%` threshold across all 3 UI legs.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.authority import OwnStepData, PipelineScope, PipelineSlot
from orchestrator.evidence import PipelineEvidence, StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.build_verify._common import ESCALATION_CHAT, latest_rc, stash_auth, valid_id
from steps.build_verify.auth_ecs import auth_build_url, auth_evidence_issues, auth_gate
from tools import pipelines as P
from tools.pipelines import AUTH_ORG, AUTH_PROJECT

EVIDENCE = (PipelineScope(PipelineSlot.AUTH_UI), OwnStepData())
ID = "auth_ecs_ui"
KIND = "auto_step"
NAME = 'Verify Authenticator ECS UI tests'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "auth_test"


@dataclass(frozen=True)
class BuildParameters:
    test_build_id: str | None = None


PARAMETERS = {"build": BuildParameters}


def _invalidate_auth_test(context):
    cur = latest_rc(context)
    auth = cur.get("auth")
    if not isinstance(auth, dict) or auth.get("test") is None:
        return ()
    runs = thaw(context.evidence.pipeline_runs)
    auth_mut = runs["rcs"][-1].get("auth")
    if isinstance(auth_mut, dict):
        auth_mut["test"] = None
        auth_mut["verdict"] = None
    return (PipelineEvidence(runs),)


def verify_auth_ecs_ui(context: StepContext):
    """Verify the post-build Firebase UI-test run (`msazure/One` def `444678`) for `rcs[-1].auth.build`."""
    label = "Authenticator ECS UI"
    rc_entry = latest_rc(context)
    auth = rc_entry.get("auth") or {}
    build = auth.get("build") or {}
    build_id = build.get("run_id")
    rc_num = build.get("rc") or rc_entry.get("rc")
    if not valid_id(build_id) or not valid_id(rc_num) or build.get("complete") is not True:
        return Blocked(
            f"{label}: missing completed Authenticator ECS APK build in rcs[-1].auth.build — "
            "run `auth_ecs` first."
        )
    build_id = str(build_id)
    links = [{"name": "Authenticator ECS build", "url": auth_build_url(build_id)}]

    # When the APK build itself failed/canceled, there is no post-build UI run; preserve the
    # reportable failure record so `rc_report_notify` can consolidate all legs and hold.
    if build.get("result") in ("failed", "canceled"):
        evidence = stash_auth(context, rc_num, {
            "build": thaw(build),
            "test": None,
            "verdict": "attention",
        })
        return Done(
            f"Authenticator ECS APK build {build_id} did not succeed (result: {build.get('result')}) — "
            "no post-build UI tests ran; recorded for the RC report.",
            links=links, updates=(evidence,),
        )

    invalidated = _invalidate_auth_test(context)
    param_tbid = getattr(context.parameters, "test_build_id", None)
    tb = str(param_tbid) if param_tbid is not None else context.input("test_build", MISSING)
    if tb is MISSING:
        ok, tb, detail = context.services.pipelines.find_auth_ui_test_build(build_id)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(
                f"{label}: could not query post-build UI tests for APK build {build_id} ({detail}){hint}.",
                links=links, updates=invalidated,
            )
    if not tb:
        return InProgress(
            f"Authenticator ECS APK build {build_id} is green, but its post-build UI-test run "
            f"(def 444678) hasn't appeared yet — release-drainer checks every 2h and will capture "
            f"it once it runs.",
            links=links, updates=invalidated,
        )
    tb = str(tb)
    links.append({"name": "Authenticator ECS UI tests", "url": auth_build_url(tb)})

    suites = context.input("suites", MISSING)
    capture = context.input("capture", MISSING)
    stages = context.input("stages", MISSING)
    test_status = context.input("test_status", MISSING)
    if test_status is MISSING:
        if (suites is not MISSING or capture is not MISSING or stages is not MISSING):
            test_status = "completed"
        else:
            ok, test_status, _, detail = context.services.pipelines.get_build_status(AUTH_ORG, AUTH_PROJECT, tb)
            if not ok or not test_status:
                return Blocked(
                    f"{label}: could not read UI-test build status for {tb} ({detail}).",
                    links=links, updates=invalidated,
                )
    if test_status != "completed":
        health_updates = ()
        health_suffix = ""
        try:
            ok_tl, tl_recs, _ = context.services.pipelines.get_timeline(AUTH_ORG, AUTH_PROJECT, tb)
            if ok_tl and isinstance(tl_recs, list):
                p_health = P.inspect_in_flight_timeline(tl_recs, now_utc=context.clock.now())
                p_health["build_id"] = str(tb)
                p_health["checked_at"] = context.clock.iso()
                health_updates = (StepData({"pipeline_health": p_health}),)
                stuck_cps = p_health.get("stuck_checkpoints") or []
                failed_jobs = p_health.get("failed_jobs") or []
                parts = []
                if stuck_cps:
                    cp_desc = ", ".join(f"{c['name']} ({c['waiting_minutes']}m)" for c in stuck_cps[:2])
                    parts.append(f"⚠️ STUCK on ADO check: {cp_desc}")
                if failed_jobs:
                    fj_desc = ", ".join(j["name"] for j in failed_jobs[:2])
                    parts.append(f"⚠️ job already failed: {fj_desc}")
                if parts:
                    health_suffix = " — " + "; ".join(parts)
        except Exception:  # noqa: BLE001
            pass
        return InProgress(
            f"{label} run {tb} is still running (status: {test_status}){health_suffix} — release-drainer checks "
            f"every 2h and will capture its Firebase results when it completes.",
            links=links, updates=(*invalidated, *health_updates),
        )

    # Stage-completion rule (mirrors `mrwp_local`): every stage must execute; skipped/pending/canceled
    # stages mean the pipeline aborted partway. Red/yellow stages do NOT block here — test pass rates
    # are captured below and gated at `rc_report_gate`.
    stage_meta = {}
    stage_note = ""
    if stages is MISSING and suites is MISSING and capture is MISSING:
        ok_st, stages, det_st = context.services.pipelines.get_stages(AUTH_ORG, AUTH_PROJECT, tb)
        if not ok_st:
            hint = " — run `az login`" if str(det_st).startswith("AUTH") else ""
            return Blocked(
                f"{label}: could not read stages for UI-test run {tb} ({det_st}){hint}.",
                links=links, updates=invalidated,
            )
    if stages is not MISSING and stages is not None:
        comp = P.stage_completion(stages)
        if not comp["complete"]:
            never = ", ".join(n for n in comp["never_ran"] if n) or "(unknown)"
            return Blocked(
                f"{label} run {tb} did NOT run to completion — {len(comp['never_ran'])} stage(s) "
                f"never ran (pending/skipped/canceled): {never}. A stage that never ran means the "
                f"pipeline aborted partway.\n"
                f"\u2192 Inspect the failed/upstream stage in msazure/One build {tb}, click Retry on "
                f"the aborted stage (or queue a new def 444678 run against APK build {build_id}), "
                f"then rerun `auth_ecs_ui`. Escalate if unresolved: {ESCALATION_CHAT}",
                links=links, updates=invalidated,
            )
        stage_meta = {
            "ran": comp["ran"],
            "total": comp["total"],
            "failed_stages": comp["failed"],
            "yellow_stages": comp["yellow"],
            "never_ran": comp["never_ran"],
        }
        extras = []
        if comp["failed"]:
            extras.append(f"{len(comp['failed'])} red")
        if comp["yellow"]:
            extras.append(f"{len(comp['yellow'])} yellow")
        extra = f" ({', '.join(extras)})" if extras else ""
        stage_note = f"{comp['ran']}/{comp['total']} stages ran{extra}; "

    if capture is MISSING:
        ok, capture, detail = context.services.pipelines.collect_auth_ui_evidence(tb, build_id, rc_num)
        if not ok:
            return Blocked(
                f"{label}: could not read UI test results for run {tb} ({detail}).",
                links=links, updates=invalidated,
            )
    if suites is MISSING:
        suites = capture["suites"]
    gate = auth_gate(suites)

    snapshot = {
        "build": thaw(build),
        "test": {
            "run_id": tb,
            "apk_build_id": build_id,
            "complete": True,
            **stage_meta,
            "suites": suites,
            "evidence": capture["evidence"],
        },
        "verdict": gate["verdict"],
    }
    issues = auth_evidence_issues({"rc": rc_num, "auth": snapshot})
    if issues:
        return Blocked(
            "; ".join(issues) + "; retry `auth_ecs_ui` when results are available.",
            links=links,
        )
    evidence = stash_auth(context, rc_num, snapshot)
    bar = "clears the 90% bar in both suites" if gate["verdict"] == "clean" else "is BELOW the 90% bar"
    return Done(
        f"{label} run {tb} (APK {build_id}) captured — {stage_note}{bar}; "
        f"consolidated with MRWP ECS & MRWP Local at the RC quality gate.",
        links=links, updates=(evidence, StepData({"pipeline_health": None})),
    )


def build(context: StepContext):
    return verify_auth_ecs_ui(context)


def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        auth_cur = rcs[-1].get("auth")
        if isinstance(auth_cur, dict):
            auth_cur["test"] = None
            b_res = (auth_cur.get("build") or {}).get("result")
            auth_cur["verdict"] = "attention" if b_res in ("failed", "canceled") else None


KNOWLEDGE = {
    'summary': 'Verify Authenticator ECS post-build Firebase UI tests (`msazure/One` def 444678) ran to completion + capture suites.',
    'what': 'Modeled on `mrwp_local`: follows the `authenticatorBuild` pipeline-resource link from '
            '`rcs[-1].auth.build` to its post-build UI-test run (`msazure/One` def 444678), verifies '
            'every stage executed (`stage_completion`), and captures both Firebase device suites '
            '(`UIAutomator E2E Tests` and `Monthly UI Tests`) using `distinct_tests_pass_any` retry '
            'reconciliation across Flank/ADO attempts.\n',
    'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check.\n',
    'where': [
        'Authenticator Post-Build UI Tests (def 444678): https://msazure.visualstudio.com/One/_build?definitionId=444678',
    ],
    'how': 'Stays waiting while def 444678 has not started or is still running. Blocks if any '
           'pipeline stage never ran (aborted partway) or test results are malformed. When blocked, '
           'use **Queue Auth UI Tests (444678)** to launch a fresh run pinned to your RC APK, or '
           'retry the failed stage in ADO and click **Retry Step**.\n',
    'faqs': [
        {
            'q': 'How do retries work when a Firebase suite has transient lab flakes?',
            'a': 'Retry the failed stage in ADO build 444678 (which produces `Attempt 2`, etc. test runs) '
                 'or click **Queue Auth UI Tests (444678)** in Release Console to launch a fresh run '
                 'pinned to the same RC APK, then click **Retry Step**. Passing a test on any attempt '
                 'credits it via `distinct_tests_pass_any`, matching `mrwp_local`.',
        },
    ],
}
