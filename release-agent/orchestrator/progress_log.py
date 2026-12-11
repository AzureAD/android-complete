# Copyright (c) Microsoft Corporation. All rights reserved.
"""Lightweight real-time progress emitter for the Release Console Output Console.

Writes `[progress:<level>] <message>` lines to stderr ONLY when `RELEASE_CONSOLE_PROGRESS=1`
is set by `console/src/release-bridge.mjs`, so CLI scripts and pytest output remain clean.
Using stderr bypasses `redirect_stdout` inside `console_rpc._invoke_cli_json` so progress
streams line-by-line immediately during long-running steps.
"""
from __future__ import annotations

import os
import sys


def emit_progress(message: str, *, level: str = "info") -> None:
    if os.environ.get("RELEASE_CONSOLE_PROGRESS") != "1":
        return
    text = str(message or "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return
    tag = level if level in ("info", "ok", "warn", "error") else "info"
    stream = getattr(sys, "__stderr__", None) or sys.stderr
    try:
        stream.write(f"[progress:{tag}] {text[:400]}\n")
        stream.flush()
    except OSError:
        pass
