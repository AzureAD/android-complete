"""Shared verification body for the ECS and Local MRWP steps."""
from __future__ import annotations

from orchestrator.outcomes import Done, Blocked, InProgress
from steps.build_verify._common import (
    ORG, PROJECT, UNBLOCK_HELP, links_for, stash_mrwp, valid_counts,
)
from orchestrator.step_context import MISSING
from tools import pipelines as P
from tools.pipelines import ORCHESTRATOR_DEF
from tools.pipelines.test_evidence import validate_snapshot_tests


def verify_mrwp(context, provider):
    """Shared body for the mrwp_ecs / mrwp_local steps. `provider` is 'ECS' or 'Local'.

    Resolves this release's MRWP (def 2519) run for the provider — from the orchestrator
    run's RC-<provider>=<id> tag, or a log-parse fallback — then applies the release
    stage-completion rule (every stage must have executed; skipped/canceled/pending =
    block) and attaches the Test-tab summary. Uses configured `step_defaults` inputs when present:
      mrwp_id : inject the MRWP build id (skip the orchestrator lookup)
      stages  : inject the stage list [{name,state,result}]
      tests   : inject the test summary {total,passed,failed[,runs]}
    Returns a Done/Blocked outcome.
    """
    label = f"MRWP {provider}"
    # 1) resolve the MRWP build id for this provider (explicit --param run_id wins over step_defaults)
    param_mid = getattr(context.parameters, "run_id", None)
    param_rc = getattr(context.parameters, "rc", None)
    rc_in = context.input("rc", MISSING)
    rc_num = param_rc if param_rc is not None else (rc_in if rc_in is not MISSING else None)
    mid = str(param_mid) if param_mid is not None else context.input("mrwp_id", MISSING)
    if mid is MISSING:
        finder = context.services.pipelines.find_orchestrator_run
        checker_orch_id = (context.evidence.pipeline_runs.get("checker") or {}).get("orchestrator_run_id")
        try:
            ok, run, detail = finder(
                ORG, PROJECT, ORCHESTRATOR_DEF, context.release.release_id,
                ccd=context.release.ccd, orchestrator_run_id=checker_orch_id,
            )
        except TypeError:
            try:
                ok, run, detail = finder(
                    ORG, PROJECT, ORCHESTRATOR_DEF, context.release.release_id, ccd=context.release.ccd
                )
            except TypeError:
                ok, run, detail = finder(ORG, PROJECT, ORCHESTRATOR_DEF, context.release.release_id)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(f"{label}: could not read orchestrator run ({detail}){hint}.")
        if not run:
            return Blocked(
                f"{label}: no orchestrator run found for {context.release.release_id} — can't locate "
                f"the RC-testing runs. Verify the orchestrator first.")
        ok2, ids, detail2, source = context.services.pipelines.mrwp_run_ids(ORG, PROJECT, run)
        if not ok2:
            hint = " — run `az login`" if str(detail2).startswith("AUTH") else ""
            return Blocked(
                f"{label}: could not resolve the MRWP run id ({detail2}){hint}.",
                links=links_for(run.get("id"), "Release Orchestrator run"))
        mid = ids.get(provider)
        rc_num = ids.get("rc")                    # authoritative RC iteration from the tag
        if not mid:
            return Blocked(f"{label}: orchestrator didn't record a {provider} RC-testing run.")

    links = links_for(mid, f"{label} run")

    # 1.5) overall run status — an in-flight run is NOT a failure. If the MRWP run is
    # still notStarted/inProgress, its un-run stages just haven't run YET; hold the step
    # as in-flight and let the 30-min poller re-evaluate when it completes, instead of
    # false-blocking it as an aborted release. `build_status` input drives this in scenarios;
    # when stages are injected (no live call) we assume the run is complete.
    bstatus = context.input("build_status", MISSING)
    if bstatus is MISSING and context.input("stages", MISSING) is MISSING:
        ok_s, bstatus, _bres, _bdetail = context.services.pipelines.get_build_status(ORG, PROJECT, mid)
        if not ok_s:
            return Blocked(f"{label}: could not read build status ({_bdetail}).", links=links)
    if bstatus is None:
        return Blocked(f"{label}: build status is unknown; retry verification.", links=links)
    rc_tag = f"(RC{rc_num}) " if rc_num is not None else ""
    if bstatus not in (MISSING, None) and bstatus != "completed":
        in_flight_ev = stash_mrwp(
            context,
            provider,
            {"run_id": mid, "complete": False, "status": bstatus},
            rc=rc_num,
        )
        return InProgress(
            f"{label} {rc_tag}run {mid} is still running (status: {bstatus}) — release-drainer checks "
            f"every 2h and will re-evaluate the RC when it completes.",
            links=links,
            updates=(in_flight_ev,),
        )

    # 2) stage-completion rule
    stages = context.input("stages", MISSING)
    if stages is MISSING:
        ok, stages, detail = context.services.pipelines.get_stages(ORG, PROJECT, mid)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(f"{label}: could not read stages for run {mid} ({detail}){hint}.", links=links)
    comp = P.stage_completion(stages)
    if not comp["complete"]:
        aborted_ev = stash_mrwp(
            context,
            provider,
            {
                "run_id": mid,
                "complete": False,
                "ran": comp["ran"],
                "total": comp["total"],
                "failed_stages": comp["failed"],
                "yellow_stages": comp["yellow"],
                "never_ran": comp["never_ran"],
            },
            rc=rc_num,
        )
        never = ", ".join(n for n in comp["never_ran"] if n) or "(unknown)"
        return Blocked(
            f"{label} {rc_tag}run {mid} did NOT run to completion — {len(comp['never_ran'])} stage(s) "
            f"never ran (pending/skipped/canceled): {never}. A stage that never ran means the "
            f"pipeline aborted partway.{UNBLOCK_HELP}",
            links=links,
            updates=(aborted_ev,),
        )

    # 3) test summary (missing coverage holds collection; evaluated failures do not)
    tests = context.input("tests", MISSING)
    tests_injected = tests is not MISSING
    tests_error = None
    if not tests_injected:
        ok, tests, detail = context.services.pipelines.get_test_summary(ORG, PROJECT, mid)
        if not ok:
            tests = None
            tests_error = detail or "could not fetch complete test summary"
    tnote = ""
    if tests:
        tnote = f" Tests: {tests['passed']}/{tests['total']} passed, {tests['failed']} failed."
    stage_note = f"{comp['ran']}/{comp['total']} stages ran"
    extras = []
    if comp["failed"]:
        extras.append(f"{len(comp['failed'])} red")
    if comp["yellow"]:
        extras.append(f"{len(comp['yellow'])} yellow")
    extra = f" ({', '.join(extras)} — triaged later)" if extras else ""

    # Full details come from the same read as the counts; never race a second fetch.
    suites = context.input("suites", MISSING)
    if suites is MISSING:
        suites = (tests or {}).get("failed_suites")

    # 5) stash the FULL per-provider snapshot into the RC iteration (authoritative rc from tag).
    captured = {
        "run_id": mid, "complete": comp["complete"], "ran": comp["ran"],
        "total": comp["total"], "failed_stages": comp["failed"],
        "yellow_stages": comp["yellow"], "never_ran": comp["never_ran"],
        "tests": tests, "tests_error": tests_error,
        "failed_suites": suites,
    }
    evidence = stash_mrwp(context, provider, captured, rc=rc_num)
    if tests_error:
        return Blocked(f"{label}: test summary unavailable ({tests_error}); retry verification.",
                       links=links, updates=(evidence,))
    try:
        if isinstance((tests or {}).get("suites"), list):
            validate_snapshot_tests(captured, allow_empty=True, include_all=True)
        ui = P.ui_stress_counts(tests)
    except ValueError as exc:
        return Blocked(f"{label}: invalid UI+Stress results ({exc}); retry verification.",
                       links=links, updates=(evidence,))
    if not valid_counts(ui):
        return Blocked(f"{label}: missing or invalid non-zero UI+Stress results; retry this verification "
                       "after the Test tab is populated. The report cannot evaluate absent data.",
                       links=links, updates=(evidence,))
    return Done(
        f"{label} run {mid} ran to completion — {stage_note}{extra}.{tnote}", links=links,
        updates=(evidence,))
