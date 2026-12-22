"""Step: `mrwp_ecs` — verify the ECS Monthly Release Work Pipeline run completed
(Phase 2, build_verify).

The orchestrator triggers MRWP (def 2519) twice — once per flight provider. This step
verifies the ECS run "ran to completion" (every stage executed; skipped/canceled/pending
= block) and reports its Test-tab results. Red/yellow stages and failed tests do NOT
block — they're triaged in a later phase. All logic is shared in `_mrwp.verify_mrwp`.
"""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.step_context import StepContext

from steps.build_verify._mrwp import verify_mrwp

from orchestrator.authority import PipelineScope, PipelineSlot

EVIDENCE = (PipelineScope(PipelineSlot.ECS),)
ID = "mrwp_ecs"
KIND = "auto_step"
NAME = 'Verify MRWP (ECS) ran to completion + tests'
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
    return verify_mrwp(context, "ECS")


def evict_evidence(state) -> None:
    from steps.build_verify._common import prune_empty_rc_tail
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        rcs[-1].pop("ecs", None)
        rcs[-1].pop("ui_evidence", None)
        prune_empty_rc_tail(state)

KNOWLEDGE = {'summary': 'Confirm the ECS Monthly Release Work Pipeline run ran to completion + report its '
            'tests.',
 'what': 'The orchestrator triggers MRWP (def 2519) twice — once per flight provider. This '
         "checks the ECS run 'ran to completion': EVERY stage executed (state completed, "
         'result succeeded/succeededWithIssues/failed). Red (failed) and yellow (warnings) '
         "stages are acceptable — they're triaged later. The ONLY blocker is a stage that "
         'never ran (pending, skipped, or canceled — i.e. the pipeline aborted partway). Also '
         'reports the Test-tab results (unit / instrumented / UI-automation totals).\n',
 'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines check.\n',
 'where': ['Monthly Release Work Pipeline (def 2519): '
           'https://identitydivision.visualstudio.com/Engineering/_build?definitionId=2519'],
 'how': 'If it blocks, a stage never ran — the pipeline aborted. Open the run in Azure DevOps '
        '(or click **Diagnose with AI**), retry the failed stage, then click **Retry Step**. '
        "Failing tests do NOT block here; they're gated at `rc_report_gate` and triaged in Bug Bash.\n",
 'faqs': [{'q': 'The run has red stages / failing tests — why did it still pass?',
           'a': 'By design. A run is valid as long as every stage EXECUTED. Red/yellow stages '
                'and failed tests are expected at this checkpoint and triaged later. Only a '
                'stage that never ran (aborted pipeline) blocks.'},
          {'q': 'How is the ECS run identified?',
           'a': "From the orchestrator run's RC<N>-ECS=<build id> tag for the current RC "
                'iteration N (the highest N that has both an ECS and a Local id; a re-trigger '
                'adds a higher-numbered RC<N+1>-* set). If those tags are missing it falls '
                "back to the orchestrator's trigger-task log. The run is then read directly by "
                'build id.'}]}
