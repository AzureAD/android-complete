"""Step: `signoff_start` — start Authenticator Release Sign Off from pipeline 397224."""
from __future__ import annotations

from orchestrator.step_context import StepContext
from steps.rollout_start import release_stage
from tools import pipelines as P

ID = "signoff_start"
KIND = "auto_write"
NAME = 'Start Release Sign Off'
REQUIRED_TOOLS = ('az',)
WRITE_COMMAND = "start-release-signoff"
STAGE_ID = P.AUTH_SIGNOFF_STAGE_ID
STAGE_NAME = P.AUTH_SIGNOFF_STAGE_NAME
AUTOMATION_LABEL = "release-signoff"

stage_started = release_stage.stage_started
stage_failed = release_stage.stage_failed

def resolve_target(context: StepContext):
    return release_stage.resolve_pinned_target(
        context, stage_name=STAGE_NAME, stage_id=STAGE_ID, for_step_id=ID)

def build(context: StepContext):
    return release_stage.build_pinned_stage_action(
        context,
        step_id=ID,
        write_command=WRITE_COMMAND,
        stage_name=STAGE_NAME,
        stage_id=STAGE_ID,
        label=AUTOMATION_LABEL,
    )

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return release_stage.stage_remediation_hint(STAGE_NAME, STAGE_ID, reason, connector_error=connector_error)


KNOWLEDGE = {'summary': 'Start the Authenticator Release Sign Off stage in pipeline 397224.',
 'what': 'Locates the verified AndroidBuildRelease (pipeline 397224) run captured by '
         '`identify_auth_build` (resource-linked to the official `AndroidBuild-1ES` def 355246 '
         "build via `resourcePipelineRunID`) and starts its 'Release Sign Off' stage.\n",
 'who': 'Automated by Release Console (Auto-Drain) — submits a checked ADO stage-start write '
        'against the pinned `397224` run.\n',
 'where': ['signoff pipeline: msazure/One AndroidBuildRelease definition 397224',
           'stage: Release Sign Off (`Sign_Off`)',
           "release branch: state.versions.authenticator ('release/YYYY/MM/DD')",
           'linked build: state.pipeline_runs.final_auth.authenticator_build_id (def 355246)'],
 'how': 'Runs automatically once `identify_auth_build` links the Freeze PR, `AndroidBuild-1ES` '
        '(355246) build, and `AndroidBuildRelease` (397224) run. If blocked, inspect the linked '
        '397224 run in `msazure/One` and click **Retry Step**.\n',
 'consequences': 'A real WRITE to Azure DevOps: starts the Release Sign Off stage on the '
                 'verified pipeline-397224 run.\n',
 'faqs': [{'q': 'How are pipelines 355246 and 397224 linked?',
           'a': '`AndroidBuild-1ES` (355246) builds the signed Play Store APK after the Freeze PR '
                'merges and tags it with the app version (`6.YYYY.xxxx`). `AndroidBuildRelease` '
                '(397224) auto-triggers from that 355246 run and stamps '
                '`resourcePipelineRunID=<355246 build ID>`, which `identify_auth_build` verifies '
                'and pins for all rollout stages.'}]}
