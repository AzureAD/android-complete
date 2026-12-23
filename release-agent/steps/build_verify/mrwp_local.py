"""Step: `mrwp_local` — verify the Local Monthly Release Work Pipeline run completed
(Phase 2, build_verify).

Local-flighting counterpart to `mrwp_ecs`: verifies the Local MRWP (def 2519) run "ran
to completion" (every stage executed; skipped/canceled/pending = block) and reports its
Test-tab results. Red/yellow stages and failed tests do NOT block — triaged later. All
logic is shared in `_mrwp.verify_mrwp`.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.step_context import StepContext

from steps.build_verify._mrwp import verify_mrwp

from orchestrator.authority import PipelineScope, PipelineSlot

EVIDENCE = (PipelineScope(PipelineSlot.LOCAL),)
ID = "mrwp_local"
KIND = "auto_step"
NAME = 'Verify MRWP (Local) ran to completion + tests'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "mrwp"


@dataclass(frozen=True)
class BuildParameters:
    run_id: str | None = None
    rc: int | None = None


PARAMETERS = {"build": BuildParameters}

def build(context: StepContext):
    return verify_mrwp(context, "Local")


def evict_evidence(state) -> None:
    from steps.build_verify._common import prune_empty_rc_tail
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        rcs[-1].pop("local", None)
        rcs[-1].pop("ui_evidence", None)
        prune_empty_rc_tail(state)

KNOWLEDGE = {'summary': 'Confirm the Local-flighting MRWP run ran to completion + report its tests.',
 'what': 'Local-flighting counterpart to the ECS check: confirms the Local MRWP (def 2519) run '
         "'ran to completion' (every stage executed; skipped/canceled/pending = block) and "
         'reports its Test-tab results. Red/yellow stages and failed tests do NOT block — '
         'triaged later.\n',
 'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check.\n',
 'where': ['Monthly Release Work Pipeline (def 2519): '
           'https://identitydivision.visualstudio.com/Engineering/_build?definitionId=2519'],
 'how': 'Same as the ECS check: only a stage that never ran (aborted pipeline) blocks. Open '
        'the run in Azure DevOps (or click **Diagnose with AI**), retry the failed stage, then '
        'click **Retry Step**. Failing tests are gated at `rc_report_gate` and triaged in Bug Bash.\n',
 'faqs': [{'q': "What's the difference between the ECS and Local runs?",
           'a': 'The orchestrator triggers MRWP twice with different flight providers — ECS '
                '(server-driven flights) and Local (local flight overrides). Both must run to '
                "completion; they're verified separately."}]}
