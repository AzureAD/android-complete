# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_rc.mrwp_local` — monitor `HF<N>-Local` MRWP (#2519) run triggered by #3033 Stage 4."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.lib import sdk_hotfix_helpers as H

ID = "mrwp_local"
KIND = "auto_step"
NAME = "Monitor MRWP HF-Local validation (#2519)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "mrwp"
EVIDENCE = (OwnStepData(),)


def build(context: StepContext):
    return H.check_sdk_mrwp_provider(context, "Local")


KNOWLEDGE = {
    "summary": "Poll the `HF<N>-Local` MRWP (#2519) run triggered by #3033 Stage 4 (`TriggerRCTesting`).",
    "what": (
        "Resolves the highest `HF<N>-Local=<id>` build triggered by the pinned SDK Hotfix `#3033` run, "
        "monitors build completion and stuck checkpoints, and summarizes test pass rates.\n"
    ),
    "who": "Automated by Release Console (`auto_step`).\n",
}
