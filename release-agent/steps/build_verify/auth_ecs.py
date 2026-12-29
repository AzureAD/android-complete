"""Step: `auth_ecs` — verify and capture the Authenticator ECS RC APK build (Phase 2, build_verify).

The orchestrator cuts the auth working-branch; the RC auth-app build (`msazure/One` def
`475778`, `AndroidBuildBroker1ES`) self-triggers off that cut. Once `auth_ecs` confirms the
APK build completed and records `rcs[rc].auth.build`, both `telemetry_verify` (Kusto smoke
check) and `auth_ecs_ui` (post-build Firebase UI tests, def `444678`) unlock immediately.

Like `mrwp_ecs` / `mrwp_local`, this is a DATA-AVAILABILITY check: a completed-but-failed
APK build is captured (`verdict="attention"`, `test=None`) rather than blocking the phase
before `rc_report_notify` can consolidate all legs. This module also hosts the shared
Authenticator URL, evidence-validation, and per-suite >=90% gate helpers reused by
`auth_ecs_ui` and `rc_report`.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.authority import OwnStepData, PipelineScope, PipelineSlot, VersionEvidence
from orchestrator.evidence import PipelineEvidence, ReleaseVersions, StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.build_verify._common import latest_rc, stash_auth, valid_counts, valid_id
from tools import pipelines as P
from tools.pipelines import AUTH_ORG, AUTH_PROJECT, AUTH_UI_PASS_THRESHOLD, AUTH_UI_SUITES

EVIDENCE = (PipelineScope(PipelineSlot.AUTH), VersionEvidence(keys=("broker", "common", "msal"), fallback=True), OwnStepData())
ID = "auth_ecs"
KIND = "auto_step"
NAME = 'Verify Authenticator ECS APK build'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "auth_build"


@dataclass(frozen=True)
class BuildParameters:
    build_id: str | None = None


PARAMETERS = {"build": BuildParameters}


def auth_build_url(build_id):
    return f"{AUTH_ORG}/{AUTH_PROJECT}/_build/results?buildId={build_id}"


def auth_evidence_issues(model):
    auth = model.get("auth") or {}
    build = auth.get("build") or {}
    if (not valid_id(build.get("run_id")) or build.get("complete") is not True
            or build.get("result") not in ("succeeded", "partiallySucceeded", "failed", "canceled")):
        return ["Authenticator ECS: missing completed APK build with a valid id/result"]
    if not valid_id(build.get("rc")) or build.get("rc") != model.get("rc"):
        return ["Authenticator ECS: APK build belongs to a different RC"]
    # A completed failed/canceled APK build is reportable evidence, not a missing test snapshot.
    if build["result"] in ("failed", "canceled"):
        return []
    test = auth.get("test") or {}
    if not valid_id(test.get("run_id")) or test.get("complete") is not True:
        return ["Authenticator ECS: missing completed UI-test run (run auth_ecs_ui)"]
    suites = test.get("suites")
    if not isinstance(suites, dict):
        return ["Authenticator ECS: UI-test results have not been captured (run auth_ecs_ui)"]
    issues = []
    for name in AUTH_UI_SUITES:
        suite = suites.get(name)
        if not isinstance(suite, dict) or type(suite.get("present")) is not bool:
            issues.append(f"Authenticator ECS: missing snapshot for {name}")
        elif suite["present"] and not valid_counts(suite):
            if not all(type(suite.get(k)) is int and suite[k] == 0
                       for k in ("total", "passed", "failed")):
                issues.append(f"Authenticator ECS: invalid counts for {name}")
    ok, _, detail = P.inspect_auth_ui_evidence({"rc": model.get("rc"), "auth": auth})
    if not ok:
        issues.append(detail)
    return issues


def auth_pass_pct(suite):
    if not suite.get("present") or not valid_counts(suite):
        return None
    executed = suite["passed"] + suite["failed"]
    return suite["passed"] * 100.0 / executed if executed else None


def auth_gate(suites) -> dict:
    """The Authenticator ECS UI quality bar — evaluated independently alongside MRWP ECS and
    MRWP Local. Both Firebase device suites (`AUTH_UI_SUITES`) must individually clear
    `AUTH_UI_PASS_THRESHOLD` (>=90% pass rate, using `distinct_tests_pass_any` across retries).

    `suites` is the map from `pipelines.auth_ui_suite_rates`
    (`{name: {present, passed, failed, total, pct}}`). Returns
      `{verdict, blocking, threshold, suites, detail}`
    where verdict is:
      * `'clean'`     — every gated suite present AND `pct >= threshold`: pass.
      * `'attention'` — a suite is missing, has no executed result, or is below threshold: HOLD.
    """
    thr = AUTH_UI_PASS_THRESHOLD
    suites = suites or {}
    lines, failing = [], []
    for name in AUTH_UI_SUITES:
        s = suites.get(name) or {"present": False, "pct": None}
        if not s.get("present"):
            failing.append(name)
            lines.append(f"  \u2022 {name}: no result")
            continue
        pct = auth_pass_pct(s)
        pct_str = "n/a" if pct is None else f"{pct:.1f}%"
        mark = "OK" if (pct is not None and pct >= thr) else "BELOW"
        if pct is None or pct < thr:
            failing.append(name)
        lines.append(f"  \u2022 {name}: {s.get('passed', 0)}/"
                     f"{(s.get('passed', 0) + s.get('failed', 0))} passed"
                     f" ({pct_str}) [{mark}]")
    body = "\n".join(lines)
    if not failing:
        return {"verdict": "clean", "blocking": False, "threshold": thr, "suites": suites,
                "detail": (f"Authenticator ECS UI tests clear the {thr:.0f}% bar in both "
                           f"suites:\n{body}")}
    return {"verdict": "attention", "blocking": True, "threshold": thr, "suites": suites,
            "detail": (f"Authenticator ECS UI gate NOT met (both suites must be >= {thr:.0f}%). "
                       f"Below/missing: {', '.join(failing)}.\n{body}\n"
                       f"\u2192 Investigate the failing Firebase suite(s) in msazure/One def 444678, "
                       f"retry the failed stage/run if transient, then re-run `auth_ecs_ui`.")}


def verify_auth_ecs(context):
    """Body for `auth_ecs` — captures the Authenticator ECS RC APK build (`msazure/One` def
    `475778`) into `rcs[rc].auth.build`. Post-build Firebase UI tests (`444678`) are verified
    separately by `auth_ecs_ui`.

    Configured `step_defaults` inputs: `auth_build` (`{build_id, rc, version, build_number, status, result}`),
    `rc` (override RC number)."""
    label = "Authenticator ECS"

    param_bid = getattr(context.parameters, "build_id", None)
    auth_branch = (getattr(context.release, "versions", None) or {}).get("authenticator")
    if param_bid:
        finder = context.services.pipelines.find_auth_ecs_build
        try:
            ok_p, ab_p, det_p = finder(auth_branch or "", build_id=param_bid)
        except TypeError:
            ok_p, ab_p, det_p = False, None, ""
        if ok_p and isinstance(ab_p, dict) and str(ab_p.get("build_id")) == str(param_bid):
            ab = dict(ab_p)
            if not valid_id(ab.get("rc")):
                ab["rc"] = latest_rc(context).get("rc") or 1
        else:
            ok_b, bstat, bres, bdet = context.services.pipelines.get_build_status(
                AUTH_ORG, AUTH_PROJECT, param_bid
            )
            if not ok_b:
                return Blocked(f"{label}: could not read override build {param_bid} ({det_p or bdet}).")
            ab = {
                "build_id": str(param_bid),
                "rc": latest_rc(context).get("rc") or 1,
                "version": None,
                "build_number": None,
                "status": bstat,
                "result": bres,
            }
    else:
        ab = context.input("auth_build", MISSING)
        if ab is MISSING:
            if not auth_branch:
                return Blocked(f"{label}: no authenticator branch on state.versions yet — run "
                               f"orchestrator_health first.")
            ok, ab, detail = context.services.pipelines.find_auth_ecs_build(auth_branch)
            if not ok:
                hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
                return Blocked(f"{label}: could not query the auth build ({detail}){hint}.")
            if not ab:
                return Blocked(f"{label}: no ECS release-candidate auth build found for this "
                               f"release ({detail}). Verify the auth working-branch was cut.")
    build_id = ab.get("build_id")
    rc_in = context.input("rc", MISSING)
    has_sdk = "sdk" in (getattr(context.release, "targets", None) or ("sdk", "authenticator"))
    if param_bid:
        rc_num = latest_rc(context).get("rc") or ab.get("rc") or 1
    else:
        rc_num = rc_in if rc_in is not MISSING else ab.get("rc")
        if not valid_id(rc_num) and not has_sdk:
            rc_num = latest_rc(context).get("rc") or 1
    links = [{"name": f"{label} build", "url": auth_build_url(build_id)}]

    pinned = ab.get("pinned_versions") if isinstance(ab.get("pinned_versions"), dict) else {}
    cur_versions = getattr(context.release, "versions", None) or {}
    version_updates = {}
    for k in ("broker", "common", "msal"):
        if pinned.get(k) and not cur_versions.get(k):
            version_updates[k] = str(pinned[k]).strip()
    ver_ev = (ReleaseVersions(version_updates),) if version_updates else ()

    status, result = ab.get("status"), ab.get("result")
    if not valid_id(build_id) or not valid_id(rc_num) or status is None:
        return Blocked(f"{label}: missing build id, RC iteration or build status.", links=links)
    if not param_bid and int(rc_num) < int(latest_rc(context).get("rc") or 0):
        return Blocked(f"{label}: build {build_id} belongs to older RC{rc_num}; waiting for "
                       "the current-RC auth build.", links=links)

    prev_auth = latest_rc(context).get("auth")
    invalidated = ()
    if prev_auth:
        runs = thaw(context.evidence.pipeline_runs)
        runs["rcs"][-1].pop("auth", None)
        invalidated = (PipelineEvidence(runs),)
    if status != "completed":
        health_updates = ()
        health_suffix = ""
        try:
            ok_tl, tl_recs, _ = context.services.pipelines.get_timeline(AUTH_ORG, AUTH_PROJECT, build_id)
            if ok_tl and isinstance(tl_recs, list):
                p_health = P.inspect_in_flight_timeline(tl_recs, now_utc=context.clock.now())
                p_health["build_id"] = str(build_id)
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
            f"{label} APK build {build_id} is still running (status: {status}){health_suffix} — release-drainer "
            f"checks every 2h and will unlock Kusto + UI-test verification when it completes.",
            links=links, updates=(*invalidated, *health_updates))

    if result not in ("succeeded", "partiallySucceeded", "failed", "canceled"):
        return Blocked(f"{label}: unknown terminal build result: {result!r}.", links=links, updates=invalidated)
    build_entry = {
        "run_id": str(build_id),
        "rc": rc_num,
        "version": ab.get("version"),
        "build_number": ab.get("build_number"),
        "result": result,
        "complete": True,
    }
    if result in ("failed", "canceled"):
        evidence = stash_auth(context, rc_num, {
            "build": build_entry,
            "test": None,
            "verdict": "attention",
        })
        return Done(
            f"{label} APK build {build_id} completed but did not succeed (result: {result}) — "
            f"recorded for the RC report (no UI-test data). The report decides go/hold.",
            links=links, updates=(evidence, *ver_ev, StepData({"pipeline_health": None})))

    # Preserve an already-captured UI-test snapshot only if it belongs to this exact APK build.
    preserved_test = None
    preserved_verdict = None
    if isinstance(prev_auth, dict) and str((prev_auth.get("build") or {}).get("run_id")) == str(build_id):
        prev_test = prev_auth.get("test")
        if isinstance(prev_test, dict) and str(prev_test.get("apk_build_id") or build_id) == str(build_id):
            preserved_test = thaw(prev_test)
            preserved_verdict = prev_auth.get("verdict")

    evidence = stash_auth(context, rc_num, {
        "build": build_entry,
        "test": preserved_test,
        "verdict": preserved_verdict,
    })
    vtag = ab.get("build_number") or ab.get("version") or f"RC{rc_num}"
    return Done(
        f"{label} APK build {build_id} completed ({result}, {vtag}) — recorded in rcs[RC{rc_num}].auth.build; "
        f"`telemetry_verify` and `auth_ecs_ui` are ready.",
        links=links, updates=(evidence, *ver_ev, StepData({"pipeline_health": None})))


def build(context: StepContext):
    return verify_auth_ecs(context)


def evict_evidence(state) -> None:
    from steps.build_verify._common import prune_empty_rc_tail
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        rcs[-1].pop("auth", None)
        prune_empty_rc_tail(state)


KNOWLEDGE = {
    'summary': 'Verify and capture the Authenticator ECS RC APK build (`msazure/One` def 475778).',
    'what': 'The Authenticator RC app build lives in `msazure/One` (def 475778, `AndroidBuildBroker1ES`) '
            'and self-triggers off `working-<release-branch>` after the Release Orchestrator cuts the '
            'Authenticator branch. This step discovers the current-RC ECS APK build (`adAccountsVersion` '
            'ending in `-RC<N>-ecs`, highest `N`) and captures `rcs[rc].auth.build` so `telemetry_verify` '
            'and `auth_ecs_ui` (post-build Firebase UI tests, def 444678) can proceed independently.\n',
    'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check.\n',
    'where': [
        'Authenticator RC APK build (def 475778): https://msazure.visualstudio.com/One/_build?definitionId=475778',
    ],
    'how': 'Stays waiting while the APK build is running. Blocks if no ECS RC build exists on '
           '`working-<release-branch>` or only an older RC is found. Captures completed builds '
           '(including `failed`/`canceled` with `verdict="attention"`) into `rcs[rc].auth.build`.\n',
    'faqs': [
        {
            'q': 'Why are APK build verification (`auth_ecs`) and UI test verification (`auth_ecs_ui`) separate steps?',
            'a': 'Splitting them lets Kusto telemetry verification (`telemetry_verify`) and Bug Bash plan '
                 'cloning (`clone_plans_auth`) proceed as soon as the APK build finishes, and lets UI-test '
                 'retries re-read Firebase test runs without re-running APK build or Kusto checks.',
        },
    ],
}
