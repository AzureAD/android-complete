"""Step: `checker_fired` — verify the Code Complete Calendar Checker fired the release
(Phase 2, build_verify).

The checker (def 3155) runs DAILY as a cron. Every run has a "Trigger Monthly Release"
job, but it is SKIPPED on ordinary days and only runs (succeeds) on the actual Code
Complete Day — when it launches the Release Orchestrator. This step scans the month's
checker runs (newest first) and confirms one has a SUCCEEDED "Trigger Monthly Release"
job. Read-only (`az`) → an `agent` step. Blocks if none triggered (expected before Code
Complete Day; investigate after); auth failures block with a `run az login` hint.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.step_context import StepContext

from orchestrator.outcomes import Done, Blocked
from orchestrator.step_context import MISSING
from steps.build_verify import _common as K
from tools.pipelines import CHECKER_DEF, TRIGGER_JOB, TRIGGER_JOB_ID

from orchestrator.authority import PipelineScope, PipelineSlot

EVIDENCE = (PipelineScope(PipelineSlot.CHECKER),)
ID = "checker_fired"
KIND = "auto_step"
NAME = 'Verify Code Complete Checker fired the release'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True


@dataclass(frozen=True)
class BuildParameters:
    run_id: str | None = None


PARAMETERS = {"build": BuildParameters}

CONFIG = {
    "org": K.ORG, "project": K.PROJECT, "def_id": CHECKER_DEF,
    # Canonical YAML job identifier in code-complete-calendar-checker.yml; display label kept for messages.
    "trigger_job_id": TRIGGER_JOB_ID,
    "trigger_job": TRIGGER_JOB,
    "max_scan": 25,                              # cap timeline reads (daily cron)
}

def build(context: StepContext):
    cfg = CONFIG
    month = context.release.release_id
    job = cfg["trigger_job"]
    from tools import pipelines as P

    param_run_id = getattr(context.parameters, "run_id", None)
    injected = context.input("triggering", MISSING)
    if param_run_id is None and injected is not MISSING:
        if not injected:
            return Blocked(
                f"No Code Complete Checker run triggered the release in {month} "
                f"(no run with a succeeded '{job}' job).")
        if not isinstance(injected, dict):
            return Blocked("checker_fired: invalid trigger evidence — expected an object")
        return _verdict(context, injected.get("run") or {}, injected.get("result"), job)

    finder = context.services.pipelines.find_checker_runs
    try:
        ok, runs, detail = finder(
            cfg["org"], cfg["project"], cfg["def_id"], month,
            ccd=context.release.ccd, timezone_name=context.release.timezone,
            pinned_run_id=param_run_id,
        )
    except TypeError:
        try:
            ok, runs, detail = finder(
                cfg["org"], cfg["project"], cfg["def_id"], month,
                ccd=context.release.ccd, timezone_name=context.release.timezone,
            )
        except TypeError:
            ok, runs, detail = finder(cfg["org"], cfg["project"], cfg["def_id"], month)
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"checker_fired: could not read checker runs ({detail}){hint}.")
    if not isinstance(runs, list) or any(
            not isinstance(run, dict) or not K.valid_id(run.get("id")) for run in runs):
        return Blocked("checker_fired: malformed checker run collection or missing run identity")
    if not runs:
        return Blocked(
            f"Code Complete Checker (def {cfg['def_id']}) has no run in {month} — the "
            f"release may not have been kicked off. Check the checker's schedule.")

    # Scan newest-first: the trigger job is 'skipped' most days, 'succeeded' on the CCD.
    # Also remember any non-skipped failed/canceled trigger attempt so we report the real
    # failure + build link instead of claiming "not triggered yet".
    last = None
    read_err = None
    failed_match = None
    for run in runs[:cfg["max_scan"]]:
        ok2, recs, detail2 = context.services.pipelines.get_timeline(cfg["org"], cfg["project"], run.get("id"))
        if not ok2:
            read_err = detail2            # remember why a read failed
            continue
        if not isinstance(recs, list) or any(not isinstance(row, dict) for row in recs):
            read_err = f"malformed timeline for checker run {run['id']}"
            continue
        rec = P.named_record(recs, cfg["trigger_job_id"], aliases=(job,))
        if rec is not None:
            res = rec.get("result")
            if res == "succeeded":
                return _verdict(context, run, "succeeded", job)
            if failed_match is None and res not in (None, "skipped"):
                failed_match = (run, res)
        last = run
    if failed_match is not None:
        return _verdict(context, failed_match[0], failed_match[1], job)
    # If we matched nothing AND some timeline read failed, don't misdiagnose as
    # "not triggered" — surface the read failure (with the az-login hint on auth).
    if read_err is not None:
        hint = " — run `az login`" if str(read_err).startswith("AUTH") else ""
        return Blocked(f"checker_fired: could not read checker run timelines ({read_err}){hint}.")
    ref = (f" (latest checked: run {last.get('id')} "
           f"{(last.get('queueTime') or '')[:16]})") if last else ""
    return Blocked(
        f"No Code Complete Checker run in {month} has a succeeded '{job}' job — the "
        f"release doesn't appear to have been triggered yet{ref}. If Code Complete Day "
        f"hasn't arrived this is expected; otherwise investigate the checker.")

def _verdict(context, run, result, job):
    if not isinstance(run, dict) or not K.valid_id(run.get("id")):
        return Blocked("checker_fired: trigger evidence has no valid run identity")
    bid = run["id"]
    queued = run.get("queueTime")
    if queued is not None and not isinstance(queued, str):
        return Blocked("checker_fired: trigger evidence has invalid queueTime")
    when = (queued or "")[:16]
    links = K.links_for(bid, "Code Complete Checker run")
    if result != "succeeded":
        return Blocked(
            f"Code Complete Checker '{job}' did not succeed (result={result}) in run "
            f"{bid} ({when}) — the orchestrator was not launched.{K.UNBLOCK_HELP}", links=links)
    from tools import pipelines as P
    raw_orch_id = P._tag_value(run.get("tags") or [], "ReleaseOrchestratorRunId")
    orch_run_id = str(raw_orch_id).strip() if K.valid_id(raw_orch_id) else None
    orch_note = f" (orchestrator run {orch_run_id})" if orch_run_id else ""
    return Done(
        f"Code Complete Checker fired the release — run {bid} ({when}), '{job}' succeeded{orch_note}.",
        links=links,
        updates=(K.stash_checker(context, bid, when, orchestrator_run_id=orch_run_id),),
    )

def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        pr.pop("checker", None)


KNOWLEDGE = {'summary': 'Confirm the Code Complete Calendar Checker fired the release on the CCD.',
 'what': "The checker (def 3155) runs daily; its 'Trigger Monthly Release' job is SKIPPED on "
         'ordinary days and only runs (succeeds) on the actual Code Complete Day, when it '
         "launches the Release Orchestrator. This step scans the month's checker runs for the "
         "one whose 'Trigger Monthly Release' job succeeded.\n",
 'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check.\n',
 'where': ['Code Complete Calendar Checker (def 3155): '
           'https://identitydivision.visualstudio.com/Engineering/_build?definitionId=3155'],
 'how': 'If it blocks: before Code Complete Day this is EXPECTED (nothing has triggered yet). '
        "After the CCD, a missing/failed 'Trigger Monthly Release' means the release wasn't "
        "kicked off — inspect the checker's latest run and its schedule in Azure DevOps, fix "
        'it, and click **Retry Step**.\n',
 'faqs': [{'q': "It's blocked but the CCD hasn't arrived — is that a problem?",
           'a': "No. The trigger job only runs on Code Complete Day; before then there's "
                'nothing to confirm. It clears once the checker fires the release.'}]}
