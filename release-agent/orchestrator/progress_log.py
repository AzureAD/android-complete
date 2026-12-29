# Copyright (c) Microsoft Corporation. All rights reserved.
"""Re-export `emit_progress` from `tools.progress_log` for orchestrator callers."""
from __future__ import annotations

from tools.progress_log import emit_progress

__all__ = ["emit_progress"]
