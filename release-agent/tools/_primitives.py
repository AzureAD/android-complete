# Copyright (c) Microsoft Corporation. All rights reserved.
"""Pure leaf primitives shared across tools and orchestrator (zero internal imports)."""
from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any

import yaml

_RELEASE_AGENT_ROOT = Path(__file__).resolve().parent.parent
_ENV_CONFIG = _RELEASE_AGENT_ROOT / "config" / "environment.yaml"
_ENV_LOCAL_CONFIG = _RELEASE_AGENT_ROOT / "config" / "environment.local.yaml"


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
