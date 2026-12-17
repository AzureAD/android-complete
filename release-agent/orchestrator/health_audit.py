# Copyright (c) Microsoft Corporation. All rights reserved.
"""Allowlisted Console unblock action validator for AI Assistance.

Validates and normalizes `console-action` / `POST /api/releases/:id/unblock` payloads
proposed by AI Assistance against the strict orchestrator kernel allowlist.
"""
from __future__ import annotations

from typing import Any

ALLOWED_UNBLOCK_ACTIONS = frozenset({
    "rerun_step",
    "retry_step",
    "verify_readiness",
    "queue_auth_ui_tests",
    "drain",
    "restart_worker",
    "open_url",
})


def sanitize_unblock_action(action: Any) -> dict[str, Any] | None:
    """Validate and normalize an unblock action against the strict allowlist."""
    if not isinstance(action, dict):
        return None
    kind = str(action.get("type") or "").strip()
    if kind not in ALLOWED_UNBLOCK_ACTIONS:
        return None
    label = str(action.get("label") or "").strip()
    description = str(action.get("description") or "").strip()
    reload_first = bool(action.get("reload_worker_first"))
    if kind in ("rerun_step", "retry_step"):
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        out: dict[str, Any] = {
            "type": kind,
            "phase": phase,
            "step": step,
            "label": label or (f"Rerun {step}" if kind == "rerun_step" else f"Retry {step} (Keep Checkpoint)"),
            "description": description or (
                f"Reset and re-run {phase}.{step} through the orchestrator kernel."
                if kind == "rerun_step"
                else f"Retry {phase}.{step} in place without discarding saved checkpoints."
            ),
        }
        if reload_first:
            out["reload_worker_first"] = True
        if kind == "rerun_step":
            if action.get("reason"):
                out["reason"] = str(action["reason"]).strip()[:300]
            if action.get("prior_writer_stopped"):
                out["prior_writer_stopped"] = True
        return out
    if kind == "verify_readiness":
        item = str(action.get("item") or "").strip()
        out = {
            "type": "verify_readiness",
            "label": label or (f"Re-verify {item}" if item else "Re-verify Entry Gate"),
            "description": description or (
                f"Re-run Entry Gate check '{item}' through the orchestrator kernel."
                if item else "Re-run automated Entry Gate checks."
            ),
        }
        if item:
            out["item"] = item
        if reload_first:
            out["reload_worker_first"] = True
        return out
    if kind == "queue_auth_ui_tests":
        out = {
            "type": "queue_auth_ui_tests",
            "label": label or "Queue Auth UI Tests (444678) for RC APK",
            "description": description or (
                "Queue pipeline 444678 pinned to the RC working branch and exact RC APK."
            ),
        }
        if reload_first:
            out["reload_worker_first"] = True
        return out
    if kind == "drain":
        out = {
            "type": "drain",
            "label": label or "Run Drain Now",
            "description": description or (
                "Run an orchestrator drain pass to advance ready automatic steps."
            ),
        }
        if reload_first:
            out["reload_worker_first"] = True
        return out
    if kind == "restart_worker":
        return {
            "type": "restart_worker",
            "label": label or "Reload Python Worker",
            "description": description or (
                "Restarts the warm Python console-rpc worker so updated code/modules take effect immediately."
            ),
        }
    if kind == "open_url":
        url = str(action.get("url") or "").strip()
        if not (url.startswith("https://") or url.startswith("http://")):
            return None
        return {
            "type": "open_url",
            "url": url,
            "label": label or "Open in Browser",
            "description": description or "Inspect the linked external resource.",
        }
    return None


def action_dedupe_key(action: dict[str, Any] | None) -> str | None:
    """Canonical identity key so identical Console buttons are never rendered twice."""
    clean = sanitize_unblock_action(action)
    if not clean:
        return None
    return f"{clean['type']}:{clean.get('phase') or ''}:{clean.get('step') or ''}:{clean.get('url') or ''}"
