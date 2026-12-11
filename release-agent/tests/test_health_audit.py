# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for allowlisted Console unblock actions in AI Assistance."""
from __future__ import annotations

from orchestrator import health_audit as HA


def test_sanitize_unblock_action_enforces_strict_allowlist():
    assert HA.sanitize_unblock_action({"type": "shell", "cmd": "rm -rf /"}) is None
    assert HA.sanitize_unblock_action({"type": "open_url", "url": "javascript:alert(1)"}) is None
    assert HA.sanitize_unblock_action({"type": "rerun_step", "phase": "bug_bash"}) is None

    valid = HA.sanitize_unblock_action({"type": "open_url", "url": "https://dev.azure.com/org/proj"})
    assert valid is not None and valid["type"] == "open_url"

    retry = HA.sanitize_unblock_action({
        "type": "retry_step",
        "phase": "bug_bash",
        "step": "clone_plans_broker",
        "reload_worker_first": True,
    })
    assert retry is not None
    assert retry["type"] == "retry_step"
    assert retry["reload_worker_first"] is True

    restart = HA.sanitize_unblock_action({"type": "restart_worker"})
    assert restart is not None and restart["type"] == "restart_worker"


def test_action_dedupe_key_normalizes_allowlisted_actions():
    k1 = HA.action_dedupe_key({"type": "retry_step", "phase": "bug_bash", "step": "clone_plans_broker"})
    k2 = HA.action_dedupe_key({
        "type": "retry_step",
        "phase": "bug_bash",
        "step": "clone_plans_broker",
        "reload_worker_first": True,
        "label": "Custom label",
    })
    assert k1 == k2
    assert HA.action_dedupe_key({"type": "shell", "cmd": "bad"}) is None


