"""Step: `orchestrator_health` — verify the Release Orchestrator is healthy and parked
at the approval gate (Phase 2, build_verify).

Finds the orchestrator run (def 2828) for the release via its self-tag
`AuthenticatorBranch=release-YYYY-MM-*`, confirms the pre-gate stages
(Validate / Create Branches / Trigger RC Testing) all succeeded, and that it is
PARKED at "Remove RC Tags" (a manual approval the owner clears in a LATER phase — this
step never approves it). Reports the RC versions. Read-only (`az`) → `agent` step.

Blocks if run/stage/version evidence is missing, malformed or failed. Pending
Remove RC Tags is expected; an already completed successful park stage is
reported explicitly without claiming that it is still awaiting approval.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.step_context import StepContext

from orchestrator.outcomes import Done, Blocked, InProgress
from orchestrator import schedule
from orchestrator.evidence import ReleaseVersions
from orchestrator.step_context import MISSING
from steps.build_verify import _common as K
from tools.pipelines import (
    ORCHESTRATOR_DEF,
    ORCH_LABEL_TO_STAGE_ID,
    ORCH_PARK_STAGE,
    ORCH_PARK_STAGE_ID,
    ORCH_REQUIRED_STAGES,
    ORCH_REQUIRED_STAGE_IDS,
    ORCH_STAGE_LABELS,
)

from orchestrator.authority import PipelineScope, PipelineSlot, VersionEvidence

EVIDENCE = (PipelineScope(PipelineSlot.ORCHESTRATOR), VersionEvidence())
ID = "orchestrator_health"
KIND = "auto_step"
NAME = 'Verify Release Orchestrator health (parked at Remove RC Tags)'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "orchestrator"


@dataclass(frozen=True)
class BuildParameters:
    run_id: str | None = None


PARAMETERS = {"build": BuildParameters}

CONFIG = {
    "org": K.ORG, "project": K.PROJECT, "def_id": ORCHESTRATOR_DEF,
    "required_stage_ids": ORCH_REQUIRED_STAGE_IDS,
    "park_stage_id": ORCH_PARK_STAGE_ID,
    "required_stages": ORCH_REQUIRED_STAGES,
    "park_stage": ORCH_PARK_STAGE,
}

def build(context: StepContext):
    cfg = CONFIG
    month = context.release.release_id
    from tools import pipelines as P

    param_run_id = getattr(context.parameters, "run_id", None)
    run = MISSING if param_run_id else context.input("run", MISSING)
    if run is MISSING:
        finder = context.services.pipelines.find_orchestrator_run
        checker_orch_id = (context.evidence.pipeline_runs.get("checker") or {}).get("orchestrator_run_id")
        try:
            ok, run, detail = finder(
                cfg["org"], cfg["project"], cfg["def_id"], month,
                ccd=context.release.ccd, orchestrator_run_id=checker_orch_id,
                pinned_run_id=param_run_id,
            )
        except TypeError:
            try:
                ok, run, detail = finder(
                    cfg["org"], cfg["project"], cfg["def_id"], month,
                    ccd=context.release.ccd, orchestrator_run_id=checker_orch_id,
                )
            except TypeError:
                try:
                    ok, run, detail = finder(
                        cfg["org"], cfg["project"], cfg["def_id"], month, ccd=context.release.ccd
                    )
                except TypeError:
                    ok, run, detail = finder(cfg["org"], cfg["project"], cfg["def_id"], month)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(f"orchestrator_health: could not read orchestrator runs ({detail}){hint}.")
    if not run:
        expected_tag = (
            f"AuthenticatorBranch=release-{context.release.ccd}"
            if context.release.ccd
            else f"AuthenticatorBranch=release-{month}-*"
        )
        return Blocked(
            f"No Release Orchestrator run found for {month} (no run tagged "
            f"{expected_tag}). The release may not have started, "
            f"or the run isn't tagged. Check def {cfg['def_id']}.")

    if not isinstance(run, dict) or not K.valid_id(run.get("id")):
        return Blocked("orchestrator_health: run evidence has no valid build identity")
    bid = run["id"]
    tags = run.get("tags") or []
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        return Blocked("orchestrator_health: run tags must be an array of text")
    links = K.links_for(bid, "Release Orchestrator run")
    versions = {k: P._tag_value(tags, f"Next{k}Version")
                for k in ("Common", "Msal", "Broker")}
    vstr = P.format_versions(versions, fallback="versions n/a")
    # Authenticator has no Next*Version tag — its release BRANCH is carried on the
    # AuthenticatorBranch tag as 'release-YYYY-MM-DD'; store it as 'release/YYYY/MM/DD'
    # (the actual app version is resolved later and isn't needed here).
    auth_tag = P._tag_value(tags, "AuthenticatorBranch")
    auth_branch = auth_tag.replace("-", "/") if auth_tag else None

    stages = context.input("stages", MISSING)
    if stages is MISSING:
        ok, stages, detail = context.services.pipelines.get_stages(cfg["org"], cfg["project"], bid)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(f"orchestrator_health: could not read orchestrator stages ({detail}){hint}.", links=links)
    if not isinstance(stages, list) or any(
            not isinstance(stage, dict)
            or (not isinstance(stage.get("identifier"), str) and not isinstance(stage.get("name"), str))
            for stage in stages):
        return Blocked("orchestrator_health: malformed stage evidence", links=links)
    by_id = {}
    relevant_ids = set(cfg["required_stage_ids"]) | {cfg["park_stage_id"]}
    for stage in stages:
        raw_id = stage.get("identifier")
        sid = (raw_id.strip() if isinstance(raw_id, str) and raw_id.strip()
               else ORCH_LABEL_TO_STAGE_ID.get(stage.get("name"), stage.get("name")))
        if sid in relevant_ids and sid in by_id:
            prev_att = by_id[sid].get("attempt")
            cur_att = stage.get("attempt")
            if (
                isinstance(prev_att, int) and not isinstance(prev_att, bool) and prev_att > 0
                and isinstance(cur_att, int) and not isinstance(cur_att, bool) and cur_att > 0
                and prev_att != cur_att
            ):
                if cur_att < prev_att:
                    continue
            else:
                label = ORCH_STAGE_LABELS.get(sid, sid)
                return Blocked(f"orchestrator_health: ambiguous duplicate stage '{label}'", links=links)
        by_id[sid] = stage

    # Required pre-gate stages must all be green; hold InProgress while genuinely still executing.
    for sid in cfg["required_stage_ids"]:
        name = ORCH_STAGE_LABELS.get(sid, sid)
        st = by_id.get(sid)
        if st is None:
            return Blocked(
                f"Release Orchestrator run {bid} is missing the '{name}' stage ({sid}) — "
                f"the run may have aborted early.{K.UNBLOCK_HELP}", links=links)
        if st.get("state") in ("inProgress", "notStarted", "pending") and st.get("result") is None:
            return InProgress(
                f"Release Orchestrator run {bid} is still executing pre-gate stage '{name}' "
                f"(state={st.get('state')}) — release-drainer checks every 2h and will continue "
                f"once parked at '{cfg['park_stage']}'.",
                links=links,
            )
        if st.get("state") != "completed" or st.get("result") != "succeeded":
            return Blocked(
                f"Release Orchestrator stage '{name}' ({sid}) did not succeed "
                f"(state={st.get('state')}, result={st.get('result')}) in run {bid}. "
                f"RC testing can't be trusted until this is green.{K.UNBLOCK_HELP}", links=links)

    # The park stage should be PENDING (waiting for the owner). If it already ran, the
    # gate was approved — surface it (out of the expected Phase-2 state), don't hard-fail.
    park = by_id.get(cfg["park_stage_id"])
    if park is None:
        return Blocked(
            f"Release Orchestrator run {bid} is missing the '{cfg['park_stage']}' stage; "
            "cannot verify that it is parked.", links=links)
    if park.get("state") not in ("pending", "completed"):
        return Blocked(
            f"Release Orchestrator '{cfg['park_stage']}' has unverified park state "
            f"{park.get('state')!r}.", links=links)
    if park.get("state") == "pending" and park.get("result") is not None:
        return Blocked("orchestrator_health: pending park stage has contradictory result evidence",
                       links=links)
    park_done = bool(park is not None and park.get("state") == "completed")
    if park_done and park.get("result") not in ("succeeded", "succeededWithIssues"):
        return Blocked(
            f"Release Orchestrator '{cfg['park_stage']}' completed with result "
            f"{park.get('result')!r}; inspect the run.", links=links)
    required_tags = ("NextCommonVersion", "NextMsalVersion", "NextBrokerVersion", "AuthenticatorBranch")
    for key in required_tags:
        values = [tag[len(key) + 1:] for tag in tags if tag.startswith(key + "=")]
        if len(values) != 1 or not values[0].strip() or values[0] != values[0].strip():
            return Blocked(f"orchestrator_health: missing or ambiguous '{key}' tag", links=links)
    branch_date = schedule.parse_date(auth_tag[len("release-"):]) if auth_tag.startswith("release-") else None
    if branch_date is None or auth_tag != f"release-{branch_date.isoformat()}":
        return Blocked("orchestrator_health: invalid Authenticator release branch tag", links=links)
    pipeline_update = K.stash_orchestrator(context, bid, parked=not park_done)
    # Canonical release payload versions (lowercase keys) — the earliest authoritative point.
    # Later steps (e.g. release_announcement) read state.versions instead of re-discovering.
    updates = (pipeline_update, ReleaseVersions({
        "common": versions.get("Common"), "msal": versions.get("Msal"),
        "broker": versions.get("Broker"), "authenticator": auth_branch}))
    if park_done:
        return Done(
            f"Release Orchestrator run {bid} healthy ({vstr}); NOTE '{cfg['park_stage']}' "
            f"already ran (result={park.get('result')}) — the approval gate was cleared. "
            f"Pre-gate stages all succeeded.", links=links, updates=updates)

    return Done(
        f"Release Orchestrator run {bid} healthy — Validate / Create Branches / "
        f"Trigger RC Testing all succeeded; parked at '{cfg['park_stage']}' awaiting "
        f"owner approval (cleared in a later phase). {vstr}.", links=links, updates=updates)

def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        pr.pop("orchestrator", None)
        pr.pop("rcs", None)
    versions = getattr(state, "versions", None)
    if isinstance(versions, dict):
        versions.clear()


KNOWLEDGE = {'summary': 'Confirm the Release Orchestrator is healthy and parked at the Remove RC Tags '
            'gate.',
 'what': "Finds this release's orchestrator run (def 2828) by its AuthenticatorBranch tag and "
         'confirms the pre-gate stages — Validate Branch and Versions, Create Release '
         "Branches, Trigger RC Testing — all succeeded, and that it is PAUSED at 'Remove RC "
         "Tags' (a manual approval the owner clears in a LATER phase). This step never "
         'approves that gate. Reports the RC versions (Common/MSAL/Broker).\n',
 'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check. If a '
        "pre-gate stage failed, the release engineer fixes and retries the stage in Azure "
        'DevOps, then clicks **Retry Step**. Approving `Remove RC Tags` happens later in Phase 4.\n',
 'where': ['Release Orchestrator (def 2828): '
           'https://identitydivision.visualstudio.com/Engineering/_build?definitionId=2828',
           'Recovery TSG: '
           'https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/release-orchestrator-recovery'],
 'how': "Each stage is descriptive — the failed stage's output explains the root cause and "
        'suggested fix. Follow it, retry the failed stage in Azure DevOps, then click **Retry Step** '
        '(or run **Diagnose with AI**). If unresolved within 2h, escalate to the release Teams chat.\n',
 'faqs': [{'q': "It says 'parked at Remove RC Tags' — is that bad?",
           'a': "No — that's the healthy expected state. The orchestrator pauses at Remove RC "
                'Tags for a human approval that happens in a later phase. Phase 2 only '
                'confirms it got there cleanly; it never approves it.'},
          {'q': 'A pre-gate stage failed — what do I do?',
           'a': 'Open the failed stage; its output describes the root cause + corrective '
                'action. Fix it, click Retry on that stage, then rerun this step. Recovery '
                'steps: the release-orchestrator-recovery TSG. Escalate to the release chat if '
                'stuck > 2h.'}]}
