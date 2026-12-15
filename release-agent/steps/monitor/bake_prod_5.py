# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_prod_5` — monitor 5% Production bake (2 business days + >=20% eligible-pool adoption)."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import BAKE_PARAMETERS, bake_remediation_hint, build_ring_bake
from tools import pipelines as P
from tools.coordinates import coords

ID = "bake_prod_5"
KIND = "auto_step"
NAME = "Monitor 5% Production bake (2 biz days + >=20% adoption)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)
PARAMETERS = BAKE_PARAMETERS

STAGE_ID = P.AUTH_PROD_5_STAGE_ID
STAGE_NAME = P.AUTH_PROD_5_STAGE_NAME
RING_PCT = 5.0
MIN_ADOPTION_PCT = float(coords.monitoring("adoption_gates")["prod_5"])


def build(context: StepContext):
    return build_ring_bake(
        context,
        step_id=ID,
        stage_id=STAGE_ID,
        stage_name=STAGE_NAME,
        previous_step=("monitor", "prod_5_play_store"),
        previous_label="5% Production - Play Store",
        play_track="production",
        ring_pct=RING_PCT,
        min_adoption_pct=MIN_ADOPTION_PCT,
    )


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return bake_remediation_hint(STAGE_NAME, STAGE_ID, reason, connector_error=connector_error)


KNOWLEDGE = {
    "summary": "Monitor 5% Production bake for 2 business days and >=20% eligible-pool adoption.",
    "what": (
        "Verifies `Progress_Prod_5` completed on `AndroidBuildRelease` (397224), tracks 2 business days "
        "of bake time and >=20% eligible-pool adoption in Kusto, checks active Sev 0–2 / release-attributed "
        "IcMs and Google Play vitals/review state, and unlocks `prod_25_play_store` (skipping unused 10%).\n"
    ),
    "who": "Automated by Release Console (Auto-Drain) — immediately holds on any blocking IcM, Play rejection, or ANR spike.\n",
    "where": [
        "Pipeline: msazure/One AndroidBuildRelease (def 397224, stage `Progress_Prod_5`)",
        "Signals: Kusto adoption MV (>=20% of 5% eligible pool), IcM (team 78848), Google Play Console (`production` track; requires MSFT VPN)",
    ],
    "how": (
        "No action needed while baking. If adoption is still below 20% after 2 business days, Auto-Drain "
        "keeps polling (or you can override via **Mark Complete** if approved). If held on an IcM or Play "
        "alert, run `/release-monitoring-report` from AI Assistance, halt in Play Console if customer-impacting, "
        "and click **Retry Step** once cleared.\n"
    ),
}
