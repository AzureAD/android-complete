# Copyright (c) Microsoft Corporation. All rights reserved.
"""Pure leaf primitives shared across tools and orchestrator (zero internal imports)."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any

import yaml

_RELEASE_AGENT_ROOT = Path(__file__).resolve().parent.parent
_ENV_CONFIG = _RELEASE_AGENT_ROOT / "config" / "environment.yaml"
_ENV_LOCAL_CONFIG = _RELEASE_AGENT_ROOT / "config" / "environment.local.yaml"
_SCOPED_RELEASE_PROFILE: ContextVar[str | None] = ContextVar("scoped_release_profile", default=None)


def get_scoped_release_profile() -> str | None:
    """Return the active per-release profile bound to the current execution context, if any."""
    val = _SCOPED_RELEASE_PROFILE.get()
    return str(val).strip() if isinstance(val, str) and str(val).strip() else None


@contextmanager
def scoped_release_profile(profile: str | None):
    """Bind `profile` (e.g. `'test'` or `'prod'`, or `None` for config default) for this call tree."""
    clean = str(profile).strip() if isinstance(profile, str) and str(profile).strip() else None
    token = _SCOPED_RELEASE_PROFILE.set(clean)
    try:
        yield
    finally:
        _SCOPED_RELEASE_PROFILE.reset(token)


def thaw(value: Any) -> Any:
    """Recursively convert read-only mappings/tuples into plain mutable dicts/lists."""
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(v) for v in value]
    return value


def fingerprint(value: Any) -> str:
    """Canonical SHA-256 hex digest of a JSON-serializable payload."""
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def artifact_prefix(key: str, *, config_path: str | None = None) -> str:
    """Read an `artifacts.<key>` prefix for the active profile in `config/environment.yaml`."""
    path = Path(config_path) if config_path else _ENV_CONFIG
    if not path.is_file():
        return ""
    try:
        base = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    local_path = path.with_name("environment.local.yaml") if config_path else _ENV_LOCAL_CONFIG
    local = {}
    if local_path.is_file():
        try:
            local = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            local = {}
    profile_name = (
        os.environ.get("RELEASE_AGENT_PROFILE", "").strip()
        or (get_scoped_release_profile() or "")
        or str(local.get("active_profile") or "").strip()
        or str(base.get("active_profile") or "test").strip()
    )
    profiles = base.get("profiles") or {}
    prof = profiles.get(profile_name) or {}
    artifacts = prof.get("artifacts") or {}
    if profile_name != "prod":
        local_prof = (local.get("profiles") or {}).get(profile_name) or {}
        if isinstance(local_prof.get("artifacts"), dict):
            artifacts = {**artifacts, **local_prof["artifacts"]}
    return str(artifacts.get(key) or "")
