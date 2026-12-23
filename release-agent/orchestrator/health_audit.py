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
    "complete_manually",
    "skip_step",
    "retry_failed_pipeline_stages",
    "verify_readiness",
    "queue_auth_ui_tests",
    "drain",
    "restart_worker",
    "sequence",
    "open_url",
})

# Actions that mutate external ADO/Git state or bypass/override workflow steps —
# require explicit human confirmation with a clear irreversibility warning.
SENSITIVE_UNBLOCK_ACTIONS = frozenset({
    "complete_manually",
    "skip_step",
    "retry_failed_pipeline_stages",
    "queue_auth_ui_tests",
})


def _sanitize_params(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k or "").strip()
        if not ks or len(ks) > 64:
            continue
        if v is None:
            continue
        vs = str(v).strip()
        if vs:
            out[ks] = vs[:300]
    return out


def sanitize_unblock_action(action: Any, *, _depth: int = 0) -> dict[str, Any] | None:
    """Validate and normalize an unblock action against the strict allowlist."""
    if not isinstance(action, dict):
        return None
    kind = str(action.get("type") or "").strip()
    if kind not in ALLOWED_UNBLOCK_ACTIONS:
        return None
    label = str(action.get("label") or "").strip()
    description = str(action.get("description") or "").strip()
    warning = str(action.get("warning") or "").strip()[:400]
    reload_first = bool(action.get("reload_worker_first"))
    explicit_confirm = bool(action.get("requires_confirmation") or action.get("irreversible"))

    if kind == "sequence":
        if _depth > 0:
            return None
        raw_steps = action.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps or len(raw_steps) > 5:
            return None
        clean_steps: list[dict[str, Any]] = []
        any_sensitive = explicit_confirm
        sub_warnings: list[str] = []
        for sub in raw_steps:
            c = sanitize_unblock_action(sub, _depth=_depth + 1)
            if not c or c["type"] in ("sequence", "open_url"):
                return None
            clean_steps.append(c)
            if c.get("requires_confirmation"):
                any_sensitive = True
                if c.get("warning"):
                    sub_warnings.append(c["warning"])
        out: dict[str, Any] = {
            "type": "sequence",
            "steps": clean_steps,
            "label": label or f"Run {len(clean_steps)}-Step Recovery Plan",
            "description": description or " → ".join(s.get("label") or s["type"] for s in clean_steps),
        }
        if reload_first:
            out["reload_worker_first"] = True
        if any_sensitive:
            out["requires_confirmation"] = True
            out["warning"] = warning or (
                sub_warnings[0] if sub_warnings else "This recovery plan performs sensitive actions that cannot be automatically undone."
            )
        return out

    if kind in ("rerun_step", "retry_step"):
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        out = {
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
        if "auto_drain" in action:
            out["auto_drain"] = bool(action.get("auto_drain"))
        if kind == "rerun_step":
            if action.get("reason"):
                out["reason"] = str(action["reason"]).strip()[:300]
            if action.get("prior_writer_stopped"):
                out["prior_writer_stopped"] = True
                explicit_confirm = True
                if not warning:
                    warning = (
                        f"Clears active/uncertain writer ownership on {phase}.{step} before re-running. "
                        "Confirm the previous writer has stopped."
                    )
            clean_params = _sanitize_params(action.get("params"))
            if clean_params:
                out["params"] = clean_params
        if explicit_confirm:
            out["requires_confirmation"] = True
            out["warning"] = warning or "Confirm before re-running this step."
        return out

    if kind == "complete_manually":
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        note = str(action.get("note") or "").strip()[:300] or "Completed manually via AI Assistance"
        out = {
            "type": "complete_manually",
            "phase": phase,
            "step": step,
            "note": note,
            "auto_drain": bool(action.get("auto_drain", True)),
            "requires_confirmation": True,
            "warning": warning or (
                f"Marks {phase}.{step} completed manually without running its automation. "
                "Downstream steps will unlock immediately — confirm this step was genuinely satisfied."
            ),
            "label": label or f"Mark {step} Completed Manually",
            "description": description or f"Record {phase}.{step} as completed manually ({note}).",
        }
        if reload_first:
            out["reload_worker_first"] = True
        return out

    if kind == "skip_step":
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        reason = str(action.get("reason") or "").strip()[:300] or "Skipped via AI Assistance"
        out = {
            "type": "skip_step",
            "phase": phase,
            "step": step,
            "reason": reason,
            "auto_drain": bool(action.get("auto_drain", True)),
            "requires_confirmation": True,
            "warning": warning or (
                f"Skips {phase}.{step} and unlocks downstream steps. "
                "Confirm skipping this check will not compromise release safety."
            ),
            "label": label or f"Skip {step}",
            "description": description or f"Skip {phase}.{step} ({reason}).",
        }
        if reload_first:
            out["reload_worker_first"] = True
        return out

    if kind == "retry_failed_pipeline_stages":
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        out = {
            "type": "retry_failed_pipeline_stages",
            "phase": phase,
            "step": step,
            "requires_confirmation": True,
            "warning": warning or (
                f"Re-triggers failed Azure DevOps pipeline stage(s) for {phase}.{step}. "
                "This starts real external ADO build jobs and cannot be undone once queued."
            ),
            "label": label or f"Retry Failed ADO Stage(s) ({step})",
            "description": description or f"Retry failed Azure DevOps stage(s) for {phase}.{step} and re-poll.",
        }
        if reload_first:
            out["reload_worker_first"] = True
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
            "requires_confirmation": True,
            "warning": warning or (
                "Queues a new Azure DevOps pipeline 444678 (Firebase UI Tests) run in msazure/One. "
                "This external build cannot be undone once started."
            ),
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
