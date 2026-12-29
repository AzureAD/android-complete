"""Step: `upload_alpha` — start Authenticator Upload Alpha - Google Play stage (`Upload_To_Alpha_GPS`)."""
from __future__ import annotations

from steps.rollout_start import release_stage
from tools import pipelines as P

ID = "upload_alpha"
KIND = "auto_write"
NAME = 'Start Upload Alpha - Google Play'
REQUIRED_TOOLS = ('az',)
WRITE_COMMAND = "start-upload-alpha"
STAGE_ID = P.AUTH_ALPHA_STAGE_ID
STAGE_NAME = P.AUTH_ALPHA_STAGE_NAME
AUTOMATION_LABEL = "upload-alpha"
PREVIOUS_STEP_ID = "signoff_start"
PREVIOUS_LABEL = "Release Sign Off"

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


KNOWLEDGE = {'summary': 'Start the Upload Alpha - Google Play stage (`Upload_To_Alpha_GPS`) in pipeline 397224.',
 'what': 'Triggers stage `Upload_To_Alpha_GPS` (`Upload Alpha - Google Play`) on the pinned '
         '`AndroidBuildRelease` (397224) run, uploading the signed production APKs from '
         '`AndroidBuild-1ES` (355246) to the Google Play Alpha track (0% user fraction).\n',
 'who': 'Automated by Release Console (Auto-Drain) — submits a checked ADO stage-run request '
        '(`state: run`) against the pinned `397224` run.\n',
 'where': ['Pipeline: msazure/One AndroidBuildRelease (def 397224)',
           'Stage: Upload Alpha - Google Play (`Upload_To_Alpha_GPS`)',
           "Branch: state.versions.authenticator ('release/YYYY/MM/DD')"],
 'how': 'Runs automatically after `signoff_start`. Once queued, `verify_alpha_uploaded` polls '
        'until the Google Play Alpha upload finishes and succeeds. If blocked, inspect the linked '
        '397224 run in Azure DevOps and click **Retry Step**.\n'}
