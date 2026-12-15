"""Step: `upload_whats_new` — start Authenticator Upload What's New stage."""
from __future__ import annotations

from steps.rollout_start import release_stage
from tools import pipelines as P

ID = "upload_whats_new"
KIND = "auto_write"
NAME = "Start Upload What's New"
REQUIRED_TOOLS = ('az',)
WRITE_COMMAND = "start-upload-whats-new"
STAGE_ID = P.AUTH_WHATS_NEW_STAGE_ID
STAGE_NAME = P.AUTH_WHATS_NEW_STAGE_NAME
AUTOMATION_LABEL = "upload-whats-new"
PREVIOUS_STEP_ID = "verify_alpha_uploaded"
PREVIOUS_LABEL = "Verify Alpha APK upload"

stage_started = release_stage.stage_started
stage_failed = release_stage.stage_failed
resolve_target, build = release_stage.make_chained_stage_step(
    step_id=ID,
    write_command=WRITE_COMMAND,
    stage_name=STAGE_NAME,
    stage_id=STAGE_ID,
    label=AUTOMATION_LABEL,
    previous_step_id=PREVIOUS_STEP_ID,
    previous_label=PREVIOUS_LABEL,
)

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return release_stage.stage_remediation_hint(STAGE_NAME, STAGE_ID, reason, connector_error=connector_error)


KNOWLEDGE = {'summary': "Start the Upload What's New stage (`Upload_Whats_New`) in pipeline 397224.",
 'what': 'Triggers stage `Upload_Whats_New` (`Upload What\'s New`) on the pinned '
         '`AndroidBuildRelease` (397224) run once `verify_alpha_uploaded` confirms the Alpha APK '
         'upload succeeded.\n',
 'who': 'Automated by Release Console (Auto-Drain) — submits a checked ADO stage-run request '
        '(`state: run`) against the pinned `397224` run.\n',
 'where': ['Pipeline: msazure/One AndroidBuildRelease (def 397224)',
           "Stage: Upload What's New (`Upload_Whats_New`)",
           "Branch: state.versions.authenticator ('release/YYYY/MM/DD')"],
 'how': 'Runs automatically after `verify_alpha_uploaded` succeeds and unlocks `beta_play_store` '
        'for release-owner review. If blocked, inspect the linked 397224 run in Azure DevOps and '
        'click **Retry Step**.\n'}
