# Copyright (c) Microsoft Corporation. All rights reserved.
"""Deterministic pipeline & RC test failure evidence collector and AI diagnosis store.

Python remains 100% authoritative over `Done` / `InProgress` / `Blocked` verdicts and
gate rules. Whenever a release step blocks (pipeline/stage failure, 0-row Kusto check,
localization PR conflict, etc.) or Phase 2 RC suites contain test failures (`failed > 0`),
this module:

  1. Computes a stable `failure_signature` bound to the current build IDs / failure state
     so AI diagnosis runs AT MOST ONCE per distinct failure episode.
  2. Extracts bounded, zero-hallucination evidence from ADO timelines, failing task logs,
     externalized RC test results (`errorMessage` + `stackTrace` clusters + ECS/Local
     overlap), and local `1ES-Pipelines/` YAML coordinates.
  3. Builds a factual `deterministic_brief` fallback immediately so CTA emails, Release
     Console alerts, RC reports, and `/release-agent status` ALWAYS surface concrete root-cause
     evidence even before (or without) an AI pass.
  4. Stores/reads enriched AI root-cause briefs (`ai_diagnosis`) written via
     `record-diagnosis` before `release-drainer` finalizes CTA delivery.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from html import escape
import hashlib
import json
import os
import re
from typing import Any, Optional

from orchestrator import cli_common as C
from orchestrator import evidence_store, schedule
from tools import pipelines as P
from tools.coordinates import coords


DIAGNOSIS_SCHEMA_VERSION = 2

# Local workspace paths (`AuthClientAndroidPipelines/` + `.github/skills/`) mapped by logical pipeline key.
PIPELINE_WORKSPACE_MAP: dict[str, dict[str, Any]] = {
    "checker": {
        "org_key": "engineering",
        "def_key": "checker",
        "yaml": "AuthClientAndroidPipelines/production/release/code-complete-calendar-checker.yml",
        "scripts": ["AuthClientAndroidPipelines/scripts/"],
        "skills": ["release-helper"],
    },
    "orchestrator": {
        "org_key": "engineering",
        "def_key": "orchestrator",
        "yaml": "AuthClientAndroidPipelines/production/monthly-release/release-orchestrator.yml",
        "scripts": [
            "AuthClientAndroidPipelines/templates/release/validate-branches-and-versions.yml",
            "AuthClientAndroidPipelines/templates/release/create-branches.yml",
            "AuthClientAndroidPipelines/templates/release/trigger-rc-pipelines.yml",
            "AuthClientAndroidPipelines/scripts/get_next_version.py",
        ],
        "skills": ["release-helper", "codebase-researcher"],
    },
    "mrwp": {
        "org_key": "engineering",
        "def_key": "mrwp",
        "yaml": "AuthClientAndroidPipelines/production/monthly-release/monthly-release.yml",
        "scripts": [
            "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-auth-android-libs.yml",
            "AuthClientAndroidPipelines/templates/build/utilities/build-and-publish-utilities.yml",
            "AuthClientAndroidPipelines/templates/runTests/run-monthly-ui-automation.yml",
            "AuthClientAndroidPipelines/scripts/queue-build.ps1",
        ],
        "skills": ["release-helper", "codebase-researcher", "kusto-analyst"],
    },
    "auth_build": {
        "org_key": "one",
        "def_key": "auth_build",
        "yaml": "authenticator/.pipelines/AndroidBuildUnified.yml",
        "scripts": ["AuthClientAndroidPipelines/templates/build/brokerApps/build-authenticator.yml"],
        "skills": ["release-helper", "codebase-researcher"],
    },
    "auth_test": {
        "org_key": "one",
        "def_key": "auth_test",
        "yaml": "authenticator/.pipelines/run-authenticator-post-build-tests.yml",
        "scripts": [],
        "skills": ["release-helper", "codebase-researcher", "kusto-analyst"],
    },
    "auth_signoff": {
        "org_key": "one",
        "def_key": "auth_signoff",
        "yaml": "authenticator/.pipelines/AndroidRelease.yml",
        "scripts": [],
        "skills": ["release-helper"],
    },
    "localization": {
        "org_key": "one",
        "def_key": "localization",
        "yaml": "authenticator/.pipelines/OneLoc.yml",
        "scripts": [],
        "skills": ["release-helper"],
    },
}

# Stage displayName / identifier substring -> exact `AuthClientAndroidPipelines` template YAML.
STAGE_TEMPLATE_HINTS: tuple[tuple[str, str], ...] = (
    ("utility", "AuthClientAndroidPipelines/templates/build/utilities/build-and-publish-utilities.yml"),
    ("publishcommonutilities", "AuthClientAndroidPipelines/templates/build/utilities/build-and-publish-utilities.yml"),
    ("flight", "AuthClientAndroidPipelines/templates/verification/flight-verification-for-official-release.yml"),
    ("common4j", "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-common4j.yml"),
    ("broker4j", "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-broker4j.yml"),
    ("aadauthenticator", "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-broker.yml"),
    ("msal", "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-msal.yml"),
    ("common", "AuthClientAndroidPipelines/templates/build/libraries/build-and-publish-common.yml"),
    ("promote", "AuthClientAndroidPipelines/scripts/promote-packages.ps1"),
    ("instrumented", "AuthClientAndroidPipelines/templates/runTests/run-instrumented-tests-for-all-libraries.yml"),
    ("native auth", "AuthClientAndroidPipelines/templates/runTests/run-native-auth-e2e-tests.yml"),
    ("authenticator broker apk", "AuthClientAndroidPipelines/templates/build/brokerApps/build-authenticator.yml"),
    ("company portal", "AuthClientAndroidPipelines/templates/build/brokerApps/build-companyportal.yml"),
    ("link to windows", "AuthClientAndroidPipelines/templates/build/brokerApps/build-ltw.yml"),
    ("generate test apps", "AuthClientAndroidPipelines/templates/build/testApps/build-test-apps.yml"),
    ("oneauthtestapp", "AuthClientAndroidPipelines/templates/build/testApps/build-one-auth-test-app.yml"),
    ("pre-ui", "AuthClientAndroidPipelines/templates/runTests/run-pre-ui-validation.yml"),
    ("ui automation", "AuthClientAndroidPipelines/templates/runTests/run-monthly-ui-automation.yml"),
    ("validate branch", "AuthClientAndroidPipelines/templates/release/validate-branches-and-versions.yml"),
    ("create release branch", "AuthClientAndroidPipelines/templates/release/create-branches.yml"),
    ("trigger rc", "AuthClientAndroidPipelines/templates/release/trigger-rc-pipelines.yml"),
)

_BUILD_URL_RE = re.compile(
    r"(https?://[^\s\"'<>]+?)/([^/\s\"'<>]+)/_build(?:/results)?\?[^\s\"'<>]*?\bbuildId=(\d+)",
    re.IGNORECASE,
)
_ARTIFACT_TOOL_BUILD_RE = re.compile(
    r"--service['\",\s]+(https?://[^\s'\",]+)['\",\s]+.*?--project['\",\s]+([^\s'\",]+)['\",\s]+.*?--pipeline-id['\",\s]+(\d+)",
    re.IGNORECASE,
)
_CONSEQUENCE_STAGE_TOKENS = (
    "aria telemetry",
    "validateariatraffic",
    "telemetry traffic validation",
)
_GENERIC_ERROR_PREFIXES = (
    "script failed with exit code",
    "bash exited with code",
    "powershell exited with code",
    "subprocess.calledprocesserror",
    "gradle execution for task(s)",
    "the process '",
)


def _is_consequence_stage(name: str | None, identifier: str | None = None) -> bool:
    blob = f"{name or ''} {identifier or ''}".lower()
    return any(tok in blob for tok in _CONSEQUENCE_STAGE_TOKENS)


def _best_task_error(task: dict[str, Any], fallback: str = "Task failed.") -> str:
    """Return the most informative error line for a failed task instead of generic exit-code wrappers."""
    issues = [str(x).strip() for x in (task.get("issues") or []) if str(x).strip()]
    excerpt = [str(x).strip() for x in (task.get("log_excerpt") or []) if str(x).strip()]
    primary_issue = issues[0] if issues else ""
    is_generic = bool(primary_issue) and any(
        primary_issue.lower().startswith(p) for p in _GENERIC_ERROR_PREFIXES
    )
    if primary_issue and not is_generic:
        return primary_issue

    # Prefer concrete Gradle/compiler/artifact/error lines from the task log excerpt
    specific_patterns = (
        re.compile(r"more than the supported number of non-deleted versions", re.IGNORECASE),
        re.compile(r"Received status code (?:4\d\d|5\d\d) from server:\s+\S+", re.IGNORECASE),
        re.compile(r"Could not (?:resolve|GET)\s+\S+", re.IGNORECASE),
        re.compile(r"Execution failed for task\s+'[^']+'", re.IGNORECASE),
        re.compile(r">\s*Task\s+:\S+\s+FAILED", re.IGNORECASE),
        re.compile(r"ERROR:\s+The specified art[fi]+fact name was not found", re.IGNORECASE),
        re.compile(r"(?:^|\b)ERROR:\s+\S+", re.IGNORECASE),
        re.compile(r"(?:Exception|AssertionError|NullPointerException|OutOfMemoryError):", re.IGNORECASE),
    )
    for pat in specific_patterns:
        for ln in reversed(excerpt):
            low = ln.lower()
            if any(low.startswith(p) or f"##[error]{p}" in low for p in _GENERIC_ERROR_PREFIXES):
                continue
            if pat.search(ln):
                return re.sub(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s*", "", ln).strip()
    return primary_issue or (excerpt[-1] if excerpt else fallback)
_NOTE_RUN_ID_RE = re.compile(r"\b(?:run|build)\s+#?(\d{5,})\b", re.IGNORECASE)

_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]{4,}\b|@[0-9a-fA-F]{5,}\b")
_NUM_TOKEN_RE = re.compile(r"\b\d{4,}\b")
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?")
_ERROR_LINE_RE = re.compile(
    r"(##\[error\]|exception|error\b|failed\b|fatal\b|conflict|denied|timeout|timed out|aborted|"
    r"status code (?:4\d\d|5\d\d)|bad request|more than the supported number|could not (?:resolve|get))",
    re.IGNORECASE,
)


def _canonical_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()[:24]}"


def normalize_error_signature(error_message: str, stack_trace: str = "") -> str:
    """Normalize dynamic tokens out of an error/exception line so identical root causes group together."""
    raw = (error_message or "").strip()
    if not raw and stack_trace:
        raw = next((ln.strip() for ln in stack_trace.splitlines() if ln.strip()), "")
    if not raw:
        return "Unspecified test failure (no errorMessage recorded)"
    first_line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), raw)
    cleaned = _ISO_TS_RE.sub("<ts>", first_line)
    cleaned = _UUID_RE.sub("<uuid>", cleaned)
    cleaned = _HEX_RE.sub("<hex>", cleaned)
    cleaned = _NUM_TOKEN_RE.sub("<id>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:180]


def classify_cluster_hint(signature: str, sample_error: str = "", sample_stack: str = "") -> str:
    """Deterministic bucket hint for a test failure signature."""
    blob = f"{signature}\n{sample_error}\n{sample_stack}".lower()
    if any(tok in blob for tok in ("labapi", "labuser", "keyvault", "secret", "password", "throttl", "429", "lab ")):
        return "lab_or_test_account_infra"
    if any(tok in blob for tok in ("firebase", "ftl", "instrumentation run failed", "process crashed", "device offline", "adb")):
        return "device_or_ftl_infra"
    if any(tok in blob for tok in ("uiautomator", "uiobjectnotfound", "nosuchview", "waittimeout", "timed out waiting", "compose")):
        return "ui_selector_or_timeout"
    if any(tok in blob for tok in ("broker", "ipc", "ests", "invalid_grant", "aadsts", "serviceexception", "clientexception")):
        return "auth_or_broker_flow"
    return "assertion_or_product_regression"


_DETERMINISTIC_BLOCKER_TOKENS: tuple[str, ...] = (
    "intune_mam_sdk",
    "mam sdk",
    "403 forbidden",
    "401 unauthorized",
    "permission denied",
    "protected branch",
    "already exists",
    "compilation error",
    "compiledebug",
    "compilerelease",
    "checkreleaseaarmetadata",
    "mergereleasenativelibs",
    "execution failed for task",
    "more than the supported number of non-deleted versions",
    "lintvital",
    "spotbugs",
    "checkstyle",
    "ktlint",
    "unresolved reference",
    "cannot find symbol",
    "nosuchmethoderror",
    "classnotfoundexception",
    "syntaxerror",
    "merge conflict",
    "missing secret",
    "aadsts",
)

_TRANSIENT_INFRA_TOKENS: tuple[str, ...] = (
    "unable to use git.exe init",
    "git init failed",
    "-1073741502",
    "failed with exit code -1",
    "exit code -1",
    "daemon disappeared",
    "gradle build daemon disappeared",
    "connection reset",
    "econnreset",
    "etimedout",
    "socket timeout",
    "read timed out",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway timeout",
    "429 too many requests",
    "agent lost communication",
    "shutting down",
    "device offline",
    "instrumentation run failed",
    "value cannot be null. (parameter 'gitversion')",
    "outofmemoryerror",
    "java heap space",
    "transient",
    "intermittent",
    "flakiness",
    "flaky",
)

# Late-stage MRWP stages (downstream of library publishing) that frequently hit transient
# Gradle/1ES/device/artifact blips and are safe to retry in-place without bumping RC<N>.
_MRWP_RETRY_FRIENDLY_STAGES: tuple[str, ...] = (
    "generate test apps",
    "pull broker apks",
    "authenticator broker apk",
    "company portal broker apk",
    "link to windows",
    "oneauthtestapp",
    "pre-ui validation",
    "ui automation",
    "stress tests",
    "native auth e2e",
    "instrumented tests",
)


def classify_pipeline_failure_nature(
    text: str,
    *,
    task_name: str = "",
    stage_name: str = "",
) -> str:
    """Classify a pipeline/task failure as `'deterministic_blocker'`, `'transient_infra'`, or `'unknown'`.

    Deterministic config/compile/permission/version blockers take precedence over transient
    keywords so genuine build defects are never dismissed as mere flakiness.
    """
    blob = f"{stage_name}\n{task_name}\n{text or ''}".lower()
    if any(tok in blob for tok in _DETERMINISTIC_BLOCKER_TOKENS):
        return "deterministic_blocker"
    if any(tok in blob for tok in _TRANSIENT_INFRA_TOKENS):
        return "transient_infra"
    return "unknown"


def resolve_rc_context(state) -> dict[str, Any]:
    """Resolve current Release Orchestrator run ID and active/next RC iteration numbers (`RC<N>` -> `RC<N+1>`)."""
    if isinstance(state, dict):
        pr = state.get("pipeline_runs") or {}
        orch_done = False
    else:
        pr = getattr(state, "pipeline_runs", None) or {}
        orch_done = bool(hasattr(state, "is_done") and state.is_done("build_verify", "orchestrator_health"))
    orch_id = (
        (pr.get("orchestrator") or {}).get("run_id")
        or (pr.get("checker") or {}).get("orchestrator_run_id")
    )
    rc_entry = _latest_rc_entry(pr)
    raw_rc = rc_entry.get("rc")
    try:
        current_rc = int(raw_rc) if raw_rc is not None else 1
    except (TypeError, ValueError):
        current_rc = 1
    if not orch_id and not orch_done and raw_rc is None:
        current_rc = 1
    current_rc = max(1, current_rc)
    eng_org = coords.org_url("engineering").rstrip("/")
    eng_proj = coords.project("engineering")
    orch_url = f"{eng_org}/{eng_proj}/_build/results?buildId={orch_id}" if orch_id else None
    return {
        "orchestrator_run_id": str(orch_id) if orch_id else None,
        "orchestrator_url": orch_url,
        "current_rc": current_rc,
        "next_rc": current_rc + 1,
    }


def _latest_rc_entry(pipeline_runs: dict[str, Any]) -> dict[str, Any]:
    rcs = (pipeline_runs or {}).get("rcs") or []
    return rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}


def _numeric_build_id(value: Any) -> Optional[int]:
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        number = int(value)
        return number if number > 0 else None
    return None


def _default_pipeline_key(phase_id: str, step_id: str) -> str:
    if phase_id == "build_verify":
        if step_id == "checker_fired":
            return "checker"
        if step_id == "orchestrator_health":
            return "orchestrator"
        if step_id in ("mrwp_ecs", "mrwp_local"):
            return "mrwp"
        if step_id == "auth_ecs":
            return "auth_build"
        if step_id == "auth_ecs_ui":
            return "auth_test"
    if phase_id == "ccd" and step_id in ("localization", "localization_pr"):
        return "localization"
    if phase_id == "rollout_start" and step_id in (
        "signoff_start", "upload_alpha", "verify_alpha_uploaded", "upload_whats_new", "beta_play_store"
    ):
        return "auth_signoff"
    return "auth_build" if phase_id in ("ccd", "rollout_start", "sign_off", "play_store") else "orchestrator"


def _resolve_build_targets_for_step(
    state,
    phase_id: str,
    step_id: str,
    step_data: dict[str, Any],
    step_links: Optional[list[dict[str, str]]] = None,
    step_note: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Identify `(label, pipeline_key, org_url, project, build_id)` tuples from data, `pipeline_runs`, `links`, and `note`."""
    pr = state.pipeline_runs or {}
    rc = _latest_rc_entry(pr)
    targets: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, int]] = set()

    def _add(label: str, pkey: str, bid: Any, *, org_override: Optional[str] = None, project_override: Optional[str] = None) -> None:
        num = _numeric_build_id(bid)
        if num is None:
            return
        meta = PIPELINE_WORKSPACE_MAP.get(pkey, {})
        org_key = meta.get("org_key", "engineering")
        org_url = (org_override or coords.org_url(org_key)).rstrip("/")
        project = project_override or coords.project(org_key)
        dedup_key = (project.lower(), num)
        if dedup_key in seen_ids:
            return
        seen_ids.add(dedup_key)
        targets.append({
            "label": label,
            "pipeline_key": pkey,
            "org": org_url,
            "project": project,
            "build_id": num,
            "build_url": f"{org_url}/{project}/_build/results?buildId={num}",
            "yaml_path": meta.get("yaml"),
            "scripts": list(meta.get("scripts") or []),
            "skills": list(meta.get("skills") or ["release-helper"]),
        })

    if phase_id == "build_verify" and step_id == "checker_fired":
        _add("Code Complete Checker", "checker", step_data.get("run_id") or (pr.get("checker") or {}).get("run_id"))
    elif phase_id == "build_verify" and step_id == "orchestrator_health":
        _add("Release Orchestrator", "orchestrator", step_data.get("run_id") or (pr.get("orchestrator") or {}).get("run_id"))
    elif phase_id == "build_verify" and step_id == "mrwp_ecs":
        _add("MRWP ECS", "mrwp", step_data.get("run_id") or ((rc.get("ecs") or {}).get("run_id")))
    elif phase_id == "build_verify" and step_id == "mrwp_local":
        _add("MRWP Local", "mrwp", step_data.get("run_id") or ((rc.get("local") or {}).get("run_id")))
    elif phase_id == "build_verify" and step_id == "auth_ecs":
        auth = rc.get("auth") or {}
        _add("Authenticator ECS Build", "auth_build", step_data.get("build_id") or ((auth.get("build") or {}).get("run_id")))
    elif phase_id == "build_verify" and step_id == "auth_ecs_ui":
        auth = rc.get("auth") or {}
        _add("Authenticator ECS UI Tests", "auth_test", step_data.get("test_build_id") or ((auth.get("test") or {}).get("run_id")))
        _add("Authenticator ECS Build", "auth_build", (auth.get("build") or {}).get("run_id"))
    elif phase_id == "ccd" and step_id in ("localization", "localization_pr"):
        _add("OneLocBuild Localization", "localization", step_data.get("build_id") or step_data.get("run_id"))
    elif phase_id == "finalize" and step_id == "orchestrator_finalization":
        final_runs = pr.get("final") or {}
        _add("Release Orchestrator", "orchestrator", step_data.get("run_id") or final_runs.get("orchestrator_run_id") or (pr.get("orchestrator") or {}).get("run_id"))
        _add("Final1 MRWP", "mrwp", step_data.get("mrwp_run_id") or final_runs.get("mrwp_run_id"))
    elif phase_id == "finalize" and step_id == "verify_pub":
        final_runs = pr.get("final") or {}
        _add("Release Orchestrator", "orchestrator", step_data.get("run_id") or final_runs.get("orchestrator_run_id") or (pr.get("orchestrator") or {}).get("run_id"))
    else:
        for key_name in ("build_id", "run_id", "test_build_id"):
            if step_data.get(key_name):
                _add(f"{phase_id}.{step_id} ({key_name})", _default_pipeline_key(phase_id, step_id), step_data.get(key_name))

    # Extract build IDs from `rec.links` (where Blocked steps like `mrwp_ecs` / `mrwp_local` record their run URLs!).
    default_pkey = _default_pipeline_key(phase_id, step_id)
    for lnk in step_links or []:
        if not isinstance(lnk, dict):
            continue
        url = str(lnk.get("url") or "")
        lnk_name = str(lnk.get("name") or f"{phase_id}.{step_id} run")
        if "view=logs" in url.lower() or "child build" in lnk_name.lower():
            continue
        m = _BUILD_URL_RE.search(url)
        if not m:
            continue
        host_part, proj_part, bid_str = m.group(1), m.group(2), m.group(3)
        pkey = "auth_test" if "ui test" in lnk_name.lower() else default_pkey
        _add(lnk_name, pkey, bid_str, org_override=host_part, project_override=proj_part)

    # Final fallback: parse `run <id>` / `build #<id>` from `step_note` if still empty.
    if not targets and step_note:
        m_note = _NOTE_RUN_ID_RE.search(step_note)
        if m_note:
            _add(f"{phase_id}.{step_id}", default_pkey, m_note.group(1))

    return targets


def _extract_log_tail(log_text: str, max_lines: int = 60) -> list[str]:
    """Return compact high-signal error lines + tail from an ADO task log."""
    if not log_text:
        return []
    raw_lines = [ln.rstrip() for ln in log_text.splitlines() if ln.strip()]
    if not raw_lines:
        return []
    # Strip leading ADO timestamps (`2026-11-20T08:12:34.1234567Z `) to keep snippets concise.
    cleaned = [re.sub(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z\s?", "", ln) for ln in raw_lines]
    err_indices = [idx for idx, ln in enumerate(cleaned) if _ERROR_LINE_RE.search(ln)]
    if not err_indices:
        return cleaned[-min(25, max_lines):]
    picked: list[str] = []
    seen_idx: set[int] = set()
    for center in err_indices[-8:]:
        for idx in range(max(0, center - 1), min(len(cleaned), center + 3)):
            if idx not in seen_idx:
                seen_idx.add(idx)
                picked.append(cleaned[idx][:480])
                if len(picked) >= max_lines:
                    return picked
    for idx in range(max(0, len(cleaned) - 12), len(cleaned)):
        if idx not in seen_idx and len(picked) < max_lines:
            seen_idx.add(idx)
            picked.append(cleaned[idx][:480])
    return picked


def _stage_template_paths_and_snippets(stage_names: list[str], repo_root: str) -> tuple[list[str], dict[str, str]]:
    """Map failed stage names to exact `AuthClientAndroidPipelines` YAML templates and read compact snippets."""
    matched_paths: list[str] = []
    snippets: dict[str, str] = {}
    for sname in stage_names:
        low = (sname or "").lower()
        for token, rel_path in STAGE_TEMPLATE_HINTS:
            if token in low and rel_path not in matched_paths:
                matched_paths.append(rel_path)
                abs_p = os.path.join(repo_root, rel_path.replace("/", os.sep))
                if os.path.isfile(abs_p) and len(snippets) < 3:
                    try:
                        with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                            lines = [ln.rstrip() for ln in fh.readlines()[:75]]
                        snippets[rel_path] = "\n".join(lines)
                    except OSError:
                        pass
                break
    return matched_paths, snippets


def collect_pipeline_timeline_evidence(
    target: dict[str, Any],
    *,
    fetch_live_logs: bool = True,
    max_failed_tasks: int = 4,
    timeout: int = 90,
    depth: int = 0,
    max_depth: int = 1,
) -> dict[str, Any]:
    """Fetch ADO `/timeline` + failing task log snippets + recursive child pipeline failures (`queue-build.ps1`)."""
    out: dict[str, Any] = {
        "label": target["label"],
        "pipeline_key": target["pipeline_key"],
        "org": target["org"],
        "project": target["project"],
        "build_id": target["build_id"],
        "build_url": target["build_url"],
        "yaml_path": target.get("yaml_path"),
        "scripts": target.get("scripts") or [],
        "timeline_fetched": False,
        "succeeded_stages": [],
        "root_failed_stages": [],
        "consequence_failed_stages": [],
        "failed_stages": [],
        "skipped_downstream_stages": [],
        "failed_tasks": [],
        "child_builds": [],
        "timeline_error": None,
    }
    if not fetch_live_logs:
        return out
    try:
        ok, records, detail = P.get_timeline(target["org"], target["project"], target["build_id"], timeout=timeout)
    except Exception as exc:  # pragma: no cover - defensive guard
        out["timeline_error"] = str(exc)
        return out
    if not ok or not isinstance(records, list):
        out["timeline_error"] = detail or "timeline unavailable"
        return out

    out["timeline_fetched"] = True
    by_id = {r.get("id"): r for r in records if isinstance(r, dict) and r.get("id")}

    def _ancestor_name(rec: dict[str, Any], rec_type: str) -> Optional[str]:
        cur = rec
        visited: set[str] = set()
        while isinstance(cur, dict):
            pid = cur.get("parentId")
            if not pid or pid in visited:
                break
            visited.add(pid)
            parent = by_id.get(pid)
            if not isinstance(parent, dict):
                break
            if parent.get("type") == rec_type:
                return parent.get("name")
            cur = parent
        return None

    def _ancestor_id(rec: dict[str, Any], rec_type: str) -> Optional[str]:
        cur = rec
        visited: set[str] = set()
        while isinstance(cur, dict):
            pid = cur.get("parentId")
            if not pid or pid in visited:
                break
            visited.add(pid)
            parent = by_id.get(pid)
            if not isinstance(parent, dict):
                break
            if parent.get("type") == rec_type:
                return parent.get("id")
            cur = parent
        return None

    stage_records = sorted(
        (r for r in records if r.get("type") == "Stage"),
        key=lambda r: r.get("order") or 0,
    )
    stage_order_by_id: dict[str, int] = {}
    stage_consequence_by_id: dict[str, bool] = {}
    non_consequence_failed_stages: list[dict[str, Any]] = []
    consequence_failed_stages: list[dict[str, Any]] = []

    for idx_s, rec in enumerate(stage_records):
        st_id = rec.get("id")
        st_name = rec.get("name") or rec.get("identifier") or "stage"
        st_ident = rec.get("identifier")
        is_conseq = _is_consequence_stage(st_name, st_ident)
        if st_id:
            stage_order_by_id[st_id] = rec.get("order") if rec.get("order") is not None else idx_s
            stage_consequence_by_id[st_id] = is_conseq
        res = rec.get("result")
        state_val = rec.get("state")
        issues = [
            iss.get("message", "").strip()
            for iss in (rec.get("issues") or [])
            if isinstance(iss, dict) and iss.get("message")
        ]
        if res in ("succeeded", "succeededWithIssues"):
            out["succeeded_stages"].append(st_name)
        elif res in ("failed", "abandoned"):
            entry = {
                "name": st_name,
                "identifier": st_ident,
                "order": rec.get("order") or idx_s,
                "state": state_val,
                "result": res,
                "issues": issues[:5],
                "is_consequence": is_conseq,
            }
            out["failed_stages"].append(entry)
            if is_conseq:
                consequence_failed_stages.append(entry)
            else:
                non_consequence_failed_stages.append(entry)
        elif state_val == "pending" or res == "skipped":
            out["skipped_downstream_stages"].append(st_name)
        elif res == "canceled":
            entry = {"name": st_name, "identifier": st_ident, "order": rec.get("order") or idx_s, "state": state_val, "result": res, "issues": issues[:5]}
            out["failed_stages"].append(entry)

    # Demote consequence stages (e.g. Aria Telemetry Traffic Validation) when an earlier stage failed or skipped.
    if non_consequence_failed_stages or out["skipped_downstream_stages"]:
        out["root_failed_stages"] = non_consequence_failed_stages or consequence_failed_stages
        out["consequence_failed_stages"] = consequence_failed_stages if non_consequence_failed_stages else []
    else:
        out["root_failed_stages"] = consequence_failed_stages

    # Sort failed tasks by: (1) non-consequence stage first, (2) earliest stage execution order,
    # (3) failed before canceled, (4) non-housekeeping within the same stage, (5) local task order.
    housekeeping = {"Initialize job", "Finalize Job", "Post-job: Checkout"}

    def _is_housekeeping_task(tname: str) -> bool:
        return tname in housekeeping or tname.startswith("Post-job: Checkout") or tname.startswith("On Failure:")

    task_candidates = [
        rec for rec in records
        if rec.get("type") == "Task"
        and (
            rec.get("result") in ("failed", "abandoned")
            or (rec.get("result") == "canceled" and not _is_housekeeping_task(str(rec.get("name") or "")))
        )
    ]

    def _task_sort_key(r: dict[str, Any]) -> tuple[int, int, int, int, int]:
        sid = _ancestor_id(r, "Stage")
        st_order = stage_order_by_id.get(sid, 9999) if sid else 9999
        is_conseq = bool(stage_consequence_by_id.get(sid, False)) if sid else False
        tname = str(r.get("name") or "")
        return (
            1 if (is_conseq and (non_consequence_failed_stages or out["skipped_downstream_stages"])) else 0,
            st_order,
            0 if r.get("result") == "failed" else 1,
            1 if _is_housekeeping_task(tname) else 0,
            r.get("order") or 0,
        )

    task_candidates.sort(key=_task_sort_key)

    base = target["org"].rstrip("/")
    proj = target["project"]
    bid = target["build_id"]
    discovered_children: list[dict[str, Any]] = []
    seen_child_ids: set[tuple[str, int]] = {(proj.lower(), int(bid))}

    for trec in task_candidates[:max_failed_tasks]:
        tid = trec.get("id")
        jid = _ancestor_id(trec, "Job")
        stage_name = _ancestor_name(trec, "Stage")
        job_name = _ancestor_name(trec, "Job")
        log_id = (trec.get("log") or {}).get("id") if isinstance(trec.get("log"), dict) else None
        issues = [
            iss.get("message", "").strip()
            for iss in (trec.get("issues") or [])
            if isinstance(iss, dict) and iss.get("message")
        ]
        deep_url = f"{base}/{proj}/_build/results?buildId={bid}&view=logs"
        if jid and tid:
            deep_url += f"&j={jid}&t={tid}"
        elif jid:
            deep_url += f"&j={jid}"

        log_excerpt: list[str] = []
        raw_log = ""
        if log_id is not None:
            log_url = f"{base}/{proj}/_apis/build/builds/{bid}/logs/{log_id}?api-version=7.1"
            try:
                ok_log, txt, _ = P._ado_rest_get_text(log_url, timeout=timeout)
                if ok_log and txt:
                    raw_log = txt
                    log_excerpt = _extract_log_tail(txt, max_lines=50)
            except Exception:
                log_excerpt = []

        # Follow child ADO builds queued by `queue-build.ps1` / `trigger-external-pipeline.ps1`
        # OR referenced by cross-org `artifacttool pipelineartifact download --service ... --project ... --pipeline-id ...`!
        if depth < max_depth and raw_log:
            child_matches: list[tuple[str, str, str]] = []
            for cm in _BUILD_URL_RE.finditer(raw_log):
                child_matches.append((cm.group(1), cm.group(2), cm.group(3)))
            for am in _ARTIFACT_TOOL_BUILD_RE.finditer(raw_log):
                child_matches.append((am.group(1), am.group(2), am.group(3)))
            for raw_host, c_proj, c_bid_s in child_matches:
                c_host = raw_host.rstrip("/")
                c_bid = _numeric_build_id(c_bid_s)
                if c_bid is None or (c_proj.lower(), c_bid) in seen_child_ids:
                    continue
                seen_child_ids.add((c_proj.lower(), c_bid))
                discovered_children.append({
                    "label": f"{c_proj} child build" if c_proj.lower() != proj.lower() else "child build",
                    "pipeline_key": target["pipeline_key"],
                    "org": c_host,
                    "project": c_proj,
                    "build_id": c_bid,
                    "build_url": f"{c_host}/{c_proj}/_build/results?buildId={c_bid}",
                    "yaml_path": None,
                    "scripts": [],
                })

        sid = _ancestor_id(trec, "Stage")
        out["failed_tasks"].append({
            "task_name": trec.get("name"),
            "stage_name": stage_name,
            "job_name": job_name,
            "result": trec.get("result"),
            "is_consequence": bool(stage_consequence_by_id.get(sid, False)) if sid else False,
            "log_id": log_id,
            "task_log_url": deep_url,
            "issues": issues[:6],
            "log_excerpt": log_excerpt,
        })

    for child_target in discovered_children[:2]:
        out["child_builds"].append(
            collect_pipeline_timeline_evidence(
                child_target,
                fetch_live_logs=fetch_live_logs,
                max_failed_tasks=3,
                timeout=timeout,
                depth=depth + 1,
                max_depth=max_depth,
            )
        )
    return out


def collect_rc_test_clusters(
    runs_root: str,
    release_id: str,
    state,
) -> dict[str, Any]:
    """Cluster failed tests + cross-provider ECS/Local overlap from stored RC evidence."""
    try:
        pr = evidence_store.hydrate(
            state.pipeline_runs, release_id, os.path.join(runs_root, release_id)
        )
    except Exception:
        pr = state.pipeline_runs or {}
    rc_entry = _latest_rc_entry(pr)
    rc_num = rc_entry.get("rc")

    raw_failures: list[dict[str, Any]] = []
    recovered_flaky: list[dict[str, str]] = []
    leg_totals: dict[str, dict[str, Any]] = {}
    ecs_failed_titles: set[str] = set()
    local_failed_titles: set[str] = set()

    for slot, leg_label in (("ecs", "MRWP ECS"), ("local", "MRWP Local")):
        snap = rc_entry.get(slot) or {}
        if (
            isinstance(snap, dict)
            and isinstance((snap.get("tests") or {}).get("suites"), list)
            and (snap.get("tests") or {}).get("category_basis") != P.TEST_CATEGORY_BASIS
        ):
            try:
                from tools.pipelines.test_evidence import report_snapshot
                snap = report_snapshot(snap)
            except ValueError:
                pass
        tests_obj = snap.get("tests") if isinstance(snap, dict) else None
        if not isinstance(tests_obj, dict):
            continue
        bid = snap.get("run_id")
        cat_rates = P.category_pass_rates(tests_obj)
        ui_rate = (cat_rates.get("ui") or {}).get("pass_pct")
        leg_totals[leg_label] = {
            "build_id": bid,
            "passed": tests_obj.get("passed", 0),
            "failed": tests_obj.get("failed", 0),
            "total": tests_obj.get("total", 0),
            "ui_pass_pct": ui_rate,
            "categories": cat_rates,
            "failed_stages": list(snap.get("failed_stages") or []),
        }
        for suite in tests_obj.get("suites") or []:
            if not isinstance(suite, dict):
                continue
            sname = suite.get("name") or "suite"
            cat = suite.get("category") or P.classify_test_run(sname)
            for tr in suite.get("test_results") or []:
                if not isinstance(tr, dict):
                    continue
                title = str(tr.get("title") or "").strip()
                if tr.get("recovered"):
                    recovered_flaky.append({"leg": leg_label, "suite": sname, "title": title})
                if tr.get("verdict") != "Failed":
                    continue
                if slot == "ecs":
                    ecs_failed_titles.add(title)
                else:
                    local_failed_titles.add(title)
                attempts = tr.get("attempts") or []
                last_err = next(
                    (a.get("errorMessage") for a in reversed(attempts) if isinstance(a, dict) and a.get("errorMessage")),
                    "",
                )
                last_stack = next(
                    (a.get("stackTrace") for a in reversed(attempts) if isinstance(a, dict) and a.get("stackTrace")),
                    "",
                )
                raw_failures.append({
                    "leg": leg_label,
                    "suite": sname,
                    "category": cat,
                    "title": title,
                    "error_message": str(last_err or "")[:500],
                    "stack_trace": "\n".join(str(last_stack or "").splitlines()[:6])[:600],
                })

    auth = rc_entry.get("auth") or {}
    auth_ev = ((auth.get("test") or {}).get("evidence") or {}) if isinstance(auth, dict) else {}
    auth_summary = auth_ev.get("summary") if isinstance(auth_ev, dict) else None
    if isinstance(auth_summary, dict):
        auth_suites_meta = (auth.get("test") or {}).get("suites") or {}
        leg_totals["Authenticator ECS"] = {
            "build_id": (auth.get("test") or {}).get("run_id"),
            "apk_build_id": (auth.get("build") or {}).get("run_id"),
            "apk_build_result": (auth.get("build") or {}).get("result"),
            "passed": auth_summary.get("passed", 0),
            "failed": auth_summary.get("failed", 0),
            "total": auth_summary.get("total", 0),
            "suites": {
                name: {
                    "present": bool(s.get("present")),
                    "passed": s.get("passed", 0),
                    "failed": s.get("failed", 0),
                    "total": (s.get("passed", 0) or 0) + (s.get("failed", 0) or 0),
                }
                for name, s in auth_suites_meta.items()
                if isinstance(s, dict)
            },
        }
        for suite in auth_summary.get("suites") or []:
            if not isinstance(suite, dict):
                continue
            sname = suite.get("name") or "Authenticator UI"
            for tr in suite.get("test_results") or []:
                if not isinstance(tr, dict):
                    continue
                title = str(tr.get("title") or "").strip()
                if tr.get("recovered"):
                    recovered_flaky.append({"leg": "Authenticator ECS", "suite": sname, "title": title})
                if tr.get("verdict") != "Failed":
                    continue
                attempts = tr.get("attempts") or []
                last_err = next(
                    (a.get("errorMessage") for a in reversed(attempts) if isinstance(a, dict) and a.get("errorMessage")),
                    "",
                )
                last_stack = next(
                    (a.get("stackTrace") for a in reversed(attempts) if isinstance(a, dict) and a.get("stackTrace")),
                    "",
                )
                raw_failures.append({
                    "leg": "Authenticator ECS",
                    "suite": sname,
                    "category": "ui",
                    "title": title,
                    "error_message": str(last_err or "")[:500],
                    "stack_trace": "\n".join(str(last_stack or "").splitlines()[:6])[:600],
                })

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in raw_failures:
        sig = normalize_error_signature(item["error_message"], item["stack_trace"])
        grouped.setdefault(sig, []).append(item)

    clusters: list[dict[str, Any]] = []
    for sig, rows in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        first = rows[0]
        legs = sorted({r["leg"] for r in rows})
        cats = sorted({r["category"] for r in rows})
        suites = sorted({r["suite"] for r in rows})
        clusters.append({
            "signature": sig,
            "count": len(rows),
            "hint": classify_cluster_hint(sig, first["error_message"], first["stack_trace"]),
            "legs": legs,
            "categories": cats,
            "suites": suites[:5],
            "sample_tests": [r["title"] for r in rows[:5]],
            "sample_error": first["error_message"],
            "sample_stack": first["stack_trace"],
        })

    both = sorted(ecs_failed_titles & local_failed_titles)
    ecs_only = sorted(ecs_failed_titles - local_failed_titles)
    local_only = sorted(local_failed_titles - ecs_failed_titles)

    failures_by_leg: dict[str, list[dict[str, Any]]] = {"local": [], "ecs": [], "authenticator": []}
    leg_key_map = {"MRWP Local": "local", "MRWP ECS": "ecs", "Authenticator ECS": "authenticator"}
    for item in raw_failures:
        lk = leg_key_map.get(item["leg"])
        if lk:
            failures_by_leg[lk].append({
                "suite": item["suite"],
                "category": item["category"],
                "title": item["title"],
                "error_message": item["error_message"][:260],
            })

    return {
        "rc": rc_num,
        "total_failed_tests": len(raw_failures),
        "leg_totals": leg_totals,
        "clusters": clusters[:25],
        "cluster_count": len(clusters),
        "failures_by_leg": failures_by_leg,
        "provider_overlap": {
            "both_ecs_and_local_count": len(both),
            "both_ecs_and_local_samples": both[:6],
            "ecs_only_count": len(ecs_only),
            "ecs_only_samples": ecs_only[:6],
            "local_only_count": len(local_only),
            "local_only_samples": local_only[:6],
        },
        "flaky_recovered_count": len(recovered_flaky),
        "flaky_recovered_samples": recovered_flaky[:6],
    }


def compute_step_failure_signature(
    orch,
    runs_root: str,
    phase_id: str,
    step_id: str,
) -> Optional[str]:
    """Return a canonical `sha256:...` signature if `(phase_id, step_id)` currently warrants diagnosis."""
    rec = orch.state.get_step(phase_id, step_id)
    if phase_id == "build_verify" and step_id in ("rc_report_generate", "rc_report_notify", "rc_report_gate"):
        # RC test-failure synthesis applies once the active test legs for this release's targets are done.
        targets = getattr(orch.state, "targets", None) or ("sdk", "authenticator")
        req_steps_list: list[str] = []
        if "sdk" in targets:
            req_steps_list.extend(["mrwp_ecs", "mrwp_local"])
        if "authenticator" in targets:
            req_steps_list.extend(["auth_ecs", "auth_ecs_ui"])
        for req_step in req_steps_list:
            if orch.state.get_step("build_verify", req_step).status not in ("done", "skipped"):
                return None
        clusters = collect_rc_test_clusters(runs_root, orch.state.release_id, orch.state)
        if clusters["total_failed_tests"] <= 0:
            return None
        return _canonical_hash({
            "schema": DIAGNOSIS_SCHEMA_VERSION,
            "kind": "rc_test_failures",
            "rc": clusters["rc"],
            "leg_totals": clusters["leg_totals"],
            "top_signatures": [(c["signature"], c["count"]) for c in clusters["clusters"][:5]],
        })

    if rec.status != "blocked":
        return None
    data = rec.data or {}
    targets = _resolve_build_targets_for_step(
        orch.state,
        phase_id,
        step_id,
        data,
        step_links=list(rec.links or []),
        step_note=rec.note,
    )
    # Only trigger pipeline/test/telemetry AI diagnosis on steps with build/pipeline/telemetry surfaces.
    if not targets and phase_id not in ("build_verify", "ccd", "sign_off", "play_store", "publish"):
        return None
    return _canonical_hash({
        "schema": DIAGNOSIS_SCHEMA_VERSION,
        "kind": "blocked_step",
        "step": f"{phase_id}.{step_id}",
        "note": (rec.note or "")[:240],
        "builds": [(t["pipeline_key"], t["build_id"]) for t in targets],
        "rows": data.get("rows"),
        "version": data.get("version"),
        "pr_id": data.get("pr_id"),
    })


def stored_diagnosis(state, phase_id: str, step_id: str, expected_signature: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Read `ai_diagnosis` from the canonical step record (`rc_report_gate` owns shared RC test diagnosis)."""
    target_step = "rc_report_gate" if (phase_id == "build_verify" and step_id == "rc_report_notify") else step_id
    rec = state.get_step(phase_id, target_step)
    diag = (rec.data or {}).get("ai_diagnosis")
    if not isinstance(diag, dict) or not diag.get("headline"):
        return None
    if expected_signature and diag.get("signature") != expected_signature:
        return None
    return diag


def build_deterministic_brief(evidence: dict[str, Any]) -> dict[str, Any]:
    """Synthesize a zero-hallucination deterministic diagnosis brief from collected evidence."""
    step_key = evidence["step"]
    kind = evidence["diagnosis_kind"]
    links: list[dict[str, str]] = []
    bullets: list[str] = []
    actions: list[str] = []

    if kind == "rc_test_failures":
        tc = evidence["test_clusters"]
        total_fail = tc["total_failed_tests"]
        clusters = tc["clusters"]
        ov = tc["provider_overlap"]
        top = clusters[0] if clusters else None
        hint_labels = {
            "lab_or_test_account_infra": "Lab / test-account infrastructure",
            "device_or_ftl_infra": "Firebase / emulator device infrastructure",
            "ui_selector_or_timeout": "UI selector / timeout flake",
            "auth_or_broker_flow": "Broker / eSTS auth flow failure",
            "assertion_or_product_regression": "Product assertion / potential regression",
        }
        if top:
            h_lbl = hint_labels.get(top["hint"], top["hint"])
            headline = (
                f"{total_fail} failed test(s) across {tc['cluster_count']} root-cause cluster(s) "
                f"(top: {top['count']}x {h_lbl})"
            )
            root_cause = (
                f"Top cluster ({top['count']}/{total_fail} failures in {', '.join(top['legs'])}): "
                f"`{top['signature']}`."
            )
        else:
            headline = f"{total_fail} failed RC test(s) recorded across Phase 2 suites"
            root_cause = "Failing test cases were recorded; inspect suite results in ADO."

        for cl in clusters[:3]:
            samples = ", ".join(cl["sample_tests"][:2])
            bullets.append(
                f"{cl['count']}x [{', '.join(cl['legs'])}] `{cl['signature']}` (e.g. {samples})"
            )
        if ov["both_ecs_and_local_count"]:
            bullets.append(
                f"Cross-provider overlap: {ov['both_ecs_and_local_count']} test(s) failed in BOTH MRWP ECS and Local "
                f"(points to shared code or lab account issue, not an ECS flight)."
            )
        elif ov["ecs_only_count"] and not ov["local_only_count"]:
            bullets.append(
                f"ECS-only signal: {ov['ecs_only_count']} Broker test(s) failed ONLY in MRWP ECS (Local passed) — "
                f"inspect active ECS flights/configs."
            )
        if tc["flaky_recovered_count"]:
            bullets.append(
                f"{tc['flaky_recovered_count']} additional test(s) failed once and recovered on retry (flaky)."
            )

        if top and top["hint"] == "lab_or_test_account_infra":
            actions.append(f"Check Lab User health ({coords.link('test_accounts')}) for locked/expired test accounts, then rerun failing suites.")
        elif ov["ecs_only_count"] and not ov["local_only_count"]:
            actions.append("Compare failing ECS test cases against MRWP Local and verify recent ECS flight rollouts before approving.")
        else:
            actions.append("Inspect the top exception cluster above against recent release-branch commits; cherry-pick + run `rerun --phase build_verify --step orchestrator_health --reason \"...\"` if a product regression is confirmed.")
        actions.append("If failures are confirmed lab/infra noise and pass thresholds are acceptable, approve `rc_report_gate` with rationale.")
        return {
            "source": "deterministic",
            "confidence": "medium",
            "headline": headline,
            "root_cause": root_cause,
            "evidence": bullets[:5],
            "recommended_actions": actions[:4],
            "links": links,
        }

    if step_key == "build_verify.telemetry_verify":
        tv = evidence.get("telemetry") or {}
        ver = tv.get("apk_version") or "current RC APK"
        mins = tv.get("minutes_since_auth_ecs")
        wait_phrase = f" ({mins}m elapsed since `auth_ecs` completed)" if mins is not None else ""
        return {
            "source": "deterministic",
            "confidence": "medium",
            "headline": f"0 Kusto rows in `loadaccountsoperations` for Authenticator `{ver}`{wait_phrase}",
            "root_cause": (
                f"No events with `AppInfo_Version == \"{ver}\"` have landed in `android_auth` over the 30d window yet. "
                "Most common causes right after `auth_ecs` are ADX ingestion delay (15–90m) or zero dogfood installs yet."
            ),
            "evidence": [
                f"Queried `{tv.get('cluster')}` / `{tv.get('database')}` for `AppInfo_Version == \"{ver}\"` -> `0` rows.",
                *([f"Diagnostic KQL to check latest ingested versions: `{tv['diagnostic_kql']}`"] if tv.get("diagnostic_kql") else []),
            ],
            "recommended_actions": [
                "Allow the 2h `release-drainer` to re-query automatically if `auth_ecs` finished recently.",
                "Run the diagnostic KQL via `kusto-analyst` to verify whether `loadaccountsoperations` ingestion is healthy and whether the RC version string has a suffix mismatch.",
            ],
            "links": links,
        }

    # Pipeline / build block evidence (including recursive child pipelines queued via `queue-build.ps1`)
    builds = evidence.get("builds") or []
    failed_tasks = [
        (b, t, None)
        for b in builds
        for t in (b.get("failed_tasks") or [])
    ]
    child_failed_tasks = [
        (b, t, cb)
        for b in builds
        for cb in (b.get("child_builds") or [])
        for t in (cb.get("failed_tasks") or [])
    ]
    root_stages = [
        (b, s)
        for b in builds
        for s in (b.get("root_failed_stages") or b.get("failed_stages") or [])
    ]

    rc_ctx = evidence.get("rc_context") or {}
    cur_rc = rc_ctx.get("current_rc", 1)
    next_rc = rc_ctx.get("next_rc", cur_rc + 1)
    orch_id = rc_ctx.get("orchestrator_run_id")
    rel_id = evidence.get("release") or "<release>"
    sib_ctx = evidence.get("sibling_context") or {}
    det_siblings = [
        s.get("step_name") or s.get("step")
        for s in (sib_ctx.get("blocked_siblings") or [])
        if s.get("failure_nature") == "deterministic_blocker"
    ]
    other_blocked_siblings = [
        s.get("step_name") or s.get("step")
        for s in (sib_ctx.get("blocked_siblings") or [])
        if s.get("failure_nature") != "deterministic_blocker"
    ]
    is_mrwp_step = step_key in ("build_verify.mrwp_ecs", "build_verify.mrwp_local")
    orch_ref = f"Release Orchestrator #{orch_id}" if orch_id else "the Release Orchestrator"

    def _append_mrwp_recovery_actions(
        nature: str,
        *,
        parent_label: str,
        parent_bid: Any,
        stage_lbl: str,
        task_lbl: str,
        error_text: str = "",
    ) -> None:
        low_err = (error_text or "").lower()
        low_stage = (stage_lbl or "").lower()
        retry_friendly_stage = any(tok in low_stage for tok in _MRWP_RETRY_FRIENDLY_STAGES)

        # 1. Specific known MRWP playbooks (concrete, plain-English ADO actions — zero raw CLI jargon)
        if "more than the supported number of non-deleted versions" in low_err:
            actions.append(
                "Azure Artifacts hit the 5,000 non-deleted version limit for the package shown above. "
                "Delete old nightly `-1ESdev` / `-dev` versions in `IdentityDivision / AndroidADAL` "
                "(and ask the `office / OneAuth` feed owner to prune cached versions if still over 5,000)."
            )
            actions.append(
                f"Once the version count is below 5,000, click **Retry stage** on `{stage_lbl}` in "
                f"{parent_label} #{parent_bid} in Azure DevOps (no code change or new RC needed)."
            )
            return

        if "409 conflict" in low_err or "already exists" in low_err:
            actions.append(
                f"An `-rc{cur_rc}-*` package or branch already exists and cannot be overwritten in place. "
                f"Re-run Stage `Trigger RC Testing` on {orch_ref} in Azure DevOps so BOTH `RC{next_rc}-ECS` "
                f"and `RC{next_rc}-Local` advance together to `RC{next_rc}`."
            )
            return

        if "403 forbidden" in low_err or "401 unauthorized" in low_err or "access denied" in low_err:
            actions.append(
                f"Check service-connection / Azure Artifacts feed permissions for `{task_lbl}` "
                "(e.g., expired PAT, Key Vault secret, or feed Contributor role)."
            )
            actions.append(
                f"Once permissions are restored, click **Retry stage** on `{stage_lbl}` in "
                f"{parent_label} #{parent_bid} in Azure DevOps."
            )
            return

        # 2. Transient / Gradle daemon kill / checkout / agent flakes -> Retry stage FIRST
        if nature == "transient_infra":
            actions.append(
                f"**Try a simple retry first:** click **Retry stage** on `{stage_lbl}` in "
                f"{parent_label} #{parent_bid} in Azure DevOps. This looks like a transient 1ES/Gradle/agent "
                f"flake (hosted workspaces like `D:\\a\\1\\s` are ephemeral) — retrying in place is fast, safe, "
                f"and keeps both legs on `RC{cur_rc}`."
            )
            if det_siblings:
                actions.append(
                    f"Resolve the non-transient blocker in {', '.join(det_siblings)} FIRST before re-running RC, "
                    f"so `RC{next_rc}` does not hit that unresolved issue."
                )
            elif other_blocked_siblings:
                actions.append(
                    f"Also check {', '.join(other_blocked_siblings)} — if both legs are just flaky, retry each failed stage in ADO."
                )
            actions.append(
                f"Only if retrying `{stage_lbl}` fails again with a real code/config fix needed: commit the fix to "
                f"`working/release/*` and re-run Stage `Trigger RC Testing` on {orch_ref} in Azure DevOps so "
                f"BOTH `RC{next_rc}-ECS` and `RC{next_rc}-Local` advance together (never queue a single-leg MRWP run)."
            )
            return

        # 3. Late-stage test-app / APK / UI stages with unknown exit codes -> Retry stage FIRST
        if nature == "unknown" and retry_friendly_stage:
            actions.append(
                f"**Try clicking Retry stage first** on `{stage_lbl}` in {parent_label} #{parent_bid} in Azure DevOps "
                f"— `{stage_lbl}` runs after library publishing and frequently hits intermittent Gradle/1ES/download blips "
                f"that clear on retry without needing `RC{next_rc}`."
            )
            actions.append(
                f"If the retry fails with the same error in `{task_lbl}`, open the direct log link below to diagnose the "
                f"root cause. If a branch/code fix is required, commit it and re-run Stage `Trigger RC Testing` on "
                f"{orch_ref} in Azure DevOps so both `RC{next_rc}-ECS` and `RC{next_rc}-Local` stay in sync."
            )
            return

        # 4. Deterministic code/config/compile blocker (or early library stage unknown failure)
        coord = (
            f" (and coordinate with {', '.join(det_siblings + other_blocked_siblings)})"
            if (det_siblings or other_blocked_siblings) else ""
        )
        actions.append(
            f"Open the direct log link for `{task_lbl}` to fix the underlying error{coord}."
        )
        actions.append(
            f"If no code/branch commits changed (e.g., feed/infra fix only), click **Retry stage** on `{stage_lbl}` "
            f"in {parent_label} #{parent_bid} in Azure DevOps. If your fix changes any branch, submodule, or version, "
            f"re-run Stage `Trigger RC Testing` on {orch_ref} in Azure DevOps so BOTH `RC{next_rc}-ECS` and "
            f"`RC{next_rc}-Local` advance together to `RC{next_rc}`."
        )

    failure_nature = "unknown"
    if child_failed_tasks:
        parent_b, child_t, child_b = child_failed_tasks[0]
        parent_stage = (
            failed_tasks[0][1].get("stage_name")
            if failed_tasks else (root_stages[0][1]["name"] if root_stages else "parent stage")
        )
        child_issue = _best_task_error(child_t, fallback="child task failed")
        failure_nature = classify_pipeline_failure_nature(
            "\n".join([child_issue, *(child_t.get("log_excerpt") or [])]),
            task_name=str(child_t.get("task_name") or ""),
            stage_name=str(child_t.get("stage_name") or parent_stage or ""),
        )
        child_lbl = child_b.get("label") or f"child build"
        headline = (
            f"{parent_b['label']} #{parent_b['build_id']} stage '{parent_stage}' failed in "
            f"{child_lbl} #{child_b['build_id']} at task '{child_t['task_name']}'"
        )
        root_cause = (
            f"Stage `{parent_stage}` depended on {child_lbl} #{child_b['build_id']}, which failed in "
            f"`{child_t.get('stage_name') or 'job'} / {child_t['task_name']}`: {child_issue[:420]}"
        )
        bullets.append(
            f"[{child_lbl} #{child_b['build_id']}] `{child_t.get('stage_name') or '?'} / {child_t['task_name']}`: {child_issue[:380]}"
        )
        if failed_tasks:
            parent_err = _best_task_error(failed_tasks[0][1])
            bullets.append(
                f"[{parent_b['label']} #{parent_b['build_id']}] `{parent_stage} / {failed_tasks[0][1]['task_name']}`: {parent_err[:220]}"
            )
        conseq_names = [s["name"] for s in (parent_b.get("consequence_failed_stages") or []) if s.get("name")]
        if conseq_names:
            bullets.append(
                f"Downstream consequence stage(s) ignored as secondary: {', '.join(conseq_names)} (upstream stages skipped)"
            )
        if child_t.get("task_log_url"):
            links.append({"name": f"{child_lbl} #{child_b['build_id']} — {child_t['task_name']} log", "url": child_t["task_log_url"]})
        if failed_tasks and failed_tasks[0][1].get("task_log_url"):
            links.append({"name": f"{parent_b['label']} — {failed_tasks[0][1]['task_name']} log", "url": failed_tasks[0][1]["task_log_url"]})
        for ym in (evidence.get("matched_yaml_files") or [])[:2]:
            bullets.append(f"Pipeline template: `{ym}`")
        if is_mrwp_step:
            _append_mrwp_recovery_actions(
                failure_nature,
                parent_label=parent_b["label"],
                parent_bid=parent_b["build_id"],
                stage_lbl=parent_stage,
                task_lbl=f"{child_lbl} #{child_b['build_id']} (`{child_t['task_name']}`)",
                error_text=child_issue,
            )
        else:
            actions.append(
                f"Inspect & fix the root error in {child_lbl} #{child_b['build_id']} (`{child_t['task_name']}`), "
                f"then click 'Retry stage' on `{parent_stage}` in {parent_b['label']} #{parent_b['build_id']} "
                f"(retrying `{parent_stage}` queues a fresh child build automatically)."
            )
    elif failed_tasks:
        b0, t0, _ = failed_tasks[0]
        stage_part = f" in stage '{t0['stage_name']}'" if t0.get("stage_name") else ""
        headline = f"{b0['label']} #{b0['build_id']} failed at task '{t0['task_name']}'{stage_part}"
        first_issue = _best_task_error(t0, fallback=evidence.get("step_note") or "Task failed.")
        failure_nature = classify_pipeline_failure_nature(
            "\n".join([first_issue, *(t0.get("log_excerpt") or [])]),
            task_name=str(t0.get("task_name") or ""),
            stage_name=str(t0.get("stage_name") or ""),
        )
        root_cause = f"ADO task `{t0['task_name']}`{stage_part} reported: {first_issue[:420]}"
        if b0.get("succeeded_stages"):
            bullets.append(
                f"Stages succeeded before failure ({len(b0['succeeded_stages'])}): {', '.join(b0['succeeded_stages'][:6])}"
            )
        primary_tasks = [(b, t) for b, t, _ in failed_tasks if not t.get("is_consequence")] or [
            (b, t) for b, t, _ in failed_tasks
        ]
        for b, t in primary_tasks[:3]:
            msg = _best_task_error(t, fallback=str(t.get("result") or "failed"))
            bullets.append(f"[{b['label']} #{b['build_id']}] `{t.get('stage_name') or '?'} / {t['task_name']}`: {msg[:220]}")
            if t.get("task_log_url"):
                links.append({"name": f"{b['label']} — {t['task_name']} log", "url": t["task_log_url"]})
        conseq_names = [s["name"] for s in (b0.get("consequence_failed_stages") or []) if s.get("name")]
        if conseq_names:
            bullets.append(
                f"Downstream consequence stage(s) ignored as secondary: {', '.join(conseq_names)} (upstream stages skipped)"
            )
        matched_yamls = evidence.get("matched_yaml_files") or ([b0["yaml_path"]] if b0.get("yaml_path") else [])
        for ym in matched_yamls[:2]:
            bullets.append(f"Pipeline definition source: `{ym}`")
        stage_retry_lbl = t0.get("stage_name") or "the failed stage"
        if is_mrwp_step:
            _append_mrwp_recovery_actions(
                failure_nature,
                parent_label=b0["label"],
                parent_bid=b0["build_id"],
                stage_lbl=stage_retry_lbl,
                task_lbl=str(t0["task_name"]),
                error_text=first_issue,
            )
        else:
            actions.append(f"Open the failing task log (`{t0['task_name']}`) to verify whether the failure is transient or a branch/version/feed issue.")
            actions.append(f"Once resolved (or if transient 1ES/network blip), click 'Retry stage' on `{stage_retry_lbl}` in ADO #{b0['build_id']}.")
    elif root_stages:
        b0, s0 = root_stages[0]
        headline = f"{b0['label']} #{b0['build_id']} failed at root stage '{s0['name']}' ({s0['result']})"
        issue = s0["issues"][0] if s0.get("issues") else "Stage failed before downstream stages could run."
        failure_nature = classify_pipeline_failure_nature(issue, stage_name=str(s0.get("name") or ""))
        root_cause = f"Upstream stage `{s0['name']}` ended with `{s0['result']}` ({issue[:240]}), causing {len(b0.get('skipped_downstream_stages') or [])} downstream stage(s) to be skipped."
        bullets.append(f"[{b0['label']} #{b0['build_id']}] Root failed stage: `{s0['name']}` -> `{s0['result']}`")
        links.append({"name": f"{b0['label']} #{b0['build_id']}", "url": b0["build_url"]})
        if is_mrwp_step:
            _append_mrwp_recovery_actions(
                failure_nature,
                parent_label=b0["label"],
                parent_bid=b0["build_id"],
                stage_lbl=s0["name"],
                task_lbl=f"stage `{s0['name']}`",
            )
        else:
            actions.append(f"Open stage `{s0['name']}` in ADO #{b0['build_id']} ({b0['build_url']}), apply corrective action, and click 'Retry stage'.")
    else:
        return {
            "source": "deterministic",
            "confidence": "low",
            "failure_nature": "unknown",
            "is_redundant_fallback": True,
            "headline": f"{evidence.get('step_name') or step_key} is blocked",
            "root_cause": (evidence.get("step_note") or "Step blocked; inspect linked artifacts.").strip(),
            "evidence": [],
            "recommended_actions": [],
            "links": [{"name": f"{b['label']} #{b['build_id']}", "url": b["build_url"]} for b in builds[:2]],
        }

    return {
        "source": "deterministic",
        "confidence": "high" if child_failed_tasks else ("medium" if failed_tasks else "low"),
        "failure_nature": failure_nature,
        "headline": headline,
        "root_cause": root_cause,
        "evidence": bullets[:5],
        "recommended_actions": actions[:4],
        "links": links[:4],
    }


def collect_step_evidence(
    orch,
    runs_root: str,
    config_path: str,
    phase_id: str,
    step_id: str,
    *,
    fetch_live_logs: bool = True,
) -> dict[str, Any]:
    """Collect complete deterministic diagnostic evidence + AI prompt instructions for `(phase_id, step_id)`."""
    target_step = "rc_report_gate" if (phase_id == "build_verify" and step_id == "rc_report_notify") else step_id
    step_def = orch.workflow.step(phase_id, target_step)
    rec = orch.state.get_step(phase_id, target_step)
    data = dict(rec.data or {})
    sig = compute_step_failure_signature(orch, runs_root, phase_id, target_step)
    existing = stored_diagnosis(orch.state, phase_id, target_step, expected_signature=sig)

    is_rc_failures = phase_id == "build_verify" and target_step == "rc_report_gate"
    diagnosis_kind = "rc_test_failures" if is_rc_failures else "blocked_step"

    builds_evidence: list[dict[str, Any]] = []
    skill_Set: list[str] = []
    local_files: list[str] = []
    matched_yaml_files: list[str] = []
    matched_yaml_snippets: dict[str, str] = {}
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(config_path)))
    if os.path.basename(repo_root).lower() == "release-agent":
        repo_root = os.path.dirname(repo_root)

    if is_rc_failures and fetch_live_logs:
        def _rc_bid(val):
            s = str(val or "").strip()
            return int(s) if s.isdigit() and int(s) > 0 else None

        rc_entry = _latest_rc_entry(orch.state.pipeline_runs)
        rel_targets = getattr(orch.state, "targets", None) or ("sdk", "authenticator")
        has_sdk = "sdk" in rel_targets
        has_auth = "authenticator" in rel_targets
        rc_targets: list[dict[str, Any]] = []
        local_id = _rc_bid(((rc_entry.get("local") or {}).get("run_id"))) if has_sdk else None
        ecs_id = _rc_bid(((rc_entry.get("ecs") or {}).get("run_id"))) if has_sdk else None
        auth_ui_id = _rc_bid((((rc_entry.get("auth") or {}).get("test") or {}).get("run_id"))) if has_auth else None
        eng_org = coords.org_url("engineering").rstrip("/")
        eng_proj = coords.project("engineering")
        one_org = coords.org_url("one").rstrip("/")
        one_proj = coords.project("one")
        if local_id:
            rc_targets.append({
                "pipeline_key": "mrwp_local",
                "label": "MRWP Local",
                "org": eng_org,
                "project": eng_proj,
                "build_id": local_id,
                "build_url": f"{eng_org}/{eng_proj}/_build/results?buildId={local_id}",
            })
        if ecs_id:
            rc_targets.append({
                "pipeline_key": "mrwp_ecs",
                "label": "MRWP ECS",
                "org": eng_org,
                "project": eng_proj,
                "build_id": ecs_id,
                "build_url": f"{eng_org}/{eng_proj}/_build/results?buildId={ecs_id}",
            })
        if auth_ui_id:
            rc_targets.append({
                "pipeline_key": "auth_ecs_ui",
                "label": "Authenticator ECS UI",
                "org": one_org,
                "project": one_proj,
                "build_id": auth_ui_id,
                "build_url": f"{one_org}/{one_proj}/_build/results?buildId={auth_ui_id}",
            })
        for target in rc_targets:
            b_ev = collect_pipeline_timeline_evidence(target, fetch_live_logs=True, max_failed_tasks=4)
            builds_evidence.append(b_ev)

    if not is_rc_failures:
        for target in _resolve_build_targets_for_step(
            orch.state,
            phase_id,
            target_step,
            data,
            step_links=list(rec.links or []),
            step_note=rec.note,
        ):
            b_ev = collect_pipeline_timeline_evidence(target, fetch_live_logs=fetch_live_logs)
            builds_evidence.append(b_ev)
            for sk in target.get("skills") or []:
                if sk not in skill_Set:
                    skill_Set.append(sk)
            if target.get("yaml_path") and target["yaml_path"] not in local_files:
                local_files.append(target["yaml_path"])
            for sp in target.get("scripts") or []:
                if sp not in local_files:
                    local_files.append(sp)
            failed_stage_names = [
                s["name"] for s in (b_ev.get("root_failed_stages") or b_ev.get("failed_stages") or []) if s.get("name")
            ] + [
                t["stage_name"] for t in (b_ev.get("failed_tasks") or []) if t.get("stage_name")
            ]
            st_paths, st_snips = _stage_template_paths_and_snippets(failed_stage_names, repo_root)
            for pth in st_paths:
                if pth not in matched_yaml_files:
                    matched_yaml_files.append(pth)
                if pth not in local_files:
                    local_files.insert(0, pth)
            matched_yaml_snippets.update(st_snips)

    rc_context = resolve_rc_context(orch.state) if phase_id == "build_verify" else None
    sibling_context = None
    if phase_id == "build_verify" and target_step in ("mrwp_ecs", "mrwp_local", "auth_ecs", "auth_ecs_ui"):
        blocked_siblings: list[dict[str, Any]] = []
        for cand in ("mrwp_ecs", "mrwp_local", "auth_ecs", "auth_ecs_ui"):
            if cand == target_step:
                continue
            cand_rec = orch.state.get_step("build_verify", cand)
            if cand_rec.status != "blocked":
                continue
            cand_def = orch.workflow.step("build_verify", cand)
            cand_diag = (cand_rec.data or {}).get("ai_diagnosis")
            diag_blob = ""
            cand_nature = "unknown"
            if isinstance(cand_diag, dict):
                diag_blob = f"{cand_diag.get('headline') or ''}\n{cand_diag.get('root_cause') or ''}\n{' '.join(cand_diag.get('evidence') or [])}"
                cand_nature = cand_diag.get("failure_nature") or classify_pipeline_failure_nature(diag_blob)
            else:
                cand_nature = classify_pipeline_failure_nature(str(cand_rec.note or ""))
            blocked_siblings.append({
                "step": f"build_verify.{cand}",
                "step_name": cand_def.name if cand_def else f"build_verify.{cand}",
                "status": "blocked",
                "failure_nature": cand_nature,
                "headline": (cand_diag.get("headline") if isinstance(cand_diag, dict) else None),
                "links": list(cand_rec.links or []),
            })
        if blocked_siblings:
            primary_sib = blocked_siblings[0]
            cur_rc_n = (rc_context or {}).get("current_rc", 1)
            next_rc_n = (rc_context or {}).get("next_rc", 2)
            sibling_context = {
                "sibling_step": primary_sib["step"],
                "sibling_status": "blocked",
                "sibling_links": primary_sib["links"],
                "blocked_siblings": blocked_siblings,
                "has_deterministic_sibling_blocker": any(
                    s["failure_nature"] == "deterministic_blocker" for s in blocked_siblings
                ),
                "hint": (
                    f"Both `build_verify.{target_step}` and "
                    + ", ".join(f"`{s['step']}`" for s in blocked_siblings)
                    + " are blocked concurrently. Check whether both failed in the same shared upstream stage "
                    "vs different stages! If one leg looks like a transient flake (e.g. `git init`) while the "
                    "other has a deterministic blocker (e.g. missing SDK/env/compile error), instruct the user "
                    f"to resolve the deterministic blocker FIRST, then re-run `RC{next_rc_n}` via "
                    f"`retrigger-rc --release {orch.state.release_id}` (Stage `Trigger RC Testing` on the Release "
                    f"Orchestrator) so BOTH `RC{next_rc_n}-ECS` and `RC{next_rc_n}-Local` run together with "
                    f"strict RC-number parity (never queue a standalone MRWP run for one leg, which causes RC disparity vs `RC{cur_rc_n}`)."
                ),
            }

    test_clusters = (
        collect_rc_test_clusters(runs_root, orch.state.release_id, orch.state)
        if (is_rc_failures or (phase_id == "build_verify" and target_step in ("mrwp_ecs", "mrwp_local", "auth_ecs", "auth_ecs_ui")))
        else None
    )
    if is_rc_failures:
        skill_Set = ["release-helper", "codebase-researcher", "kusto-analyst"]
        local_files = [
            "AuthClientAndroidPipelines/production/monthly-release/monthly-release.yml",
            "AuthClientAndroidPipelines/templates/runTests/run-monthly-ui-automation.yml",
        ]

    telemetry_info = None
    if phase_id == "build_verify" and target_step == "telemetry_verify":
        skill_Set = ["kusto-analyst", "release-helper"]
        auth_done_at = schedule.parse_iso_utc(orch.state.get_step("build_verify", "auth_ecs").completed_at)
        now_utc = orch.now_local.astimezone(timezone.utc) if orch.now_local.tzinfo else datetime.now(timezone.utc)
        mins_since = (
            max(0, int((now_utc - auth_done_at).total_seconds() // 60))
            if auth_done_at is not None else None
        )
        apk_ver = data.get("version") or ""
        telemetry_info = {
            "apk_version": apk_ver,
            "rows": data.get("rows"),
            "minutes_since_auth_ecs": mins_since,
            "cluster": "https://idshareduser.westus2.kusto.windows.net",
            "database": "android_auth",
            "diagnostic_kql": (
                "loadaccountsoperations | where TIMESTAMP > ago(6h) "
                "| summarize rows=count(), latest=max(TIMESTAMP) by tostring(AppInfo_Version) "
                "| top 15 by latest desc"
            ),
        }

    rel_targets_final = getattr(orch.state, "targets", None) or ("sdk", "authenticator")
    active_legs = []
    if "sdk" in rel_targets_final:
        active_legs.extend(["local", "ecs"])
    if "authenticator" in rel_targets_final:
        active_legs.append("authenticator")
    evidence: dict[str, Any] = {
        "release": orch.state.release_id,
        "phase": phase_id,
        "step_id": target_step,
        "step": f"{phase_id}.{target_step}",
        "step_name": step_def.name if step_def else f"{phase_id}.{target_step}",
        "diagnosis_kind": diagnosis_kind,
        "active_legs": active_legs,
        "failure_signature": sig,
        "step_status": rec.status,
        "step_note": rec.note,
        "step_links": list(rec.links or []),
        "builds": builds_evidence,
        "matched_yaml_files": matched_yaml_files,
        "matched_yaml_snippets": matched_yaml_snippets,
        "rc_context": rc_context,
        "sibling_context": sibling_context,
        "test_clusters": test_clusters,
        "telemetry": telemetry_info,
        "skill_hints": {
            "recommended_skills": skill_Set,
            "workspace_files_to_inspect": local_files,
            "ado_mcp_fallback": (
                "If any entry in `builds` has `timeline_fetched: false` or lacks log lines, IMMEDIATELY query "
                "ADO directly using ADO MCP (`pipelines_build` action='get_status' + `pipelines_build_log` "
                "action='list'/'get_content' for `project` + `build_id`, including any queued child build IDs!) "
                "so you read the actual failing stage and task log before calling `record-diagnosis`."
            ),
            "anti_redundancy_rule": (
                "FORBIDDEN: NEVER restate `step_note` (e.g. '<Step> is blocked' or '15 stages never ran — review "
                "failed stage outputs per TSG'). You MUST identify the EXACT upstream stage + task (and child "
                "pipeline build if queued via `queue-build.ps1`) that failed, quote the specific error/exception/HTTP "
                "code from its log, cross-check `AuthClientAndroidPipelines/` YAML or branch commits if relevant, "
                "and give the concrete remediation."
            ),
            "rc_parity_and_1es_rule": (
                "STRICT RC-NUMBER PARITY & 1ES RULES: "
                "(1) Hosted 1ES workspaces (`D:\\a\\1\\s`) are ephemeral — NEVER instruct the user to 'repair D:\\a\\1\\s' "
                "or manually rerun a `queue-build.ps1` child build before retrying its parent stage (retrying the parent "
                "stage spawns a fresh child build on a clean VM). "
                "(2) NEVER recommend queuing a standalone single-provider MRWP (def 2519) or Authenticator (def 475778) "
                "run — ECS, Local, and Authenticator MUST keep identical `RC<N>` numbers (`auth_ecs` rejects mismatched RC numbers). "
                "(3) When an MRWP failure appears transient/flaky (e.g. `git init` exit -1073741502 or network timeout), "
                "recommend investigating to confirm intermittent flakiness, resolving any outstanding deterministic blocker "
                "on the sibling leg FIRST, and then re-running the next RC (`RC<next_rc>` via `retrigger-rc --release <id>` / "
                "Stage `Trigger RC Testing` on the Release Orchestrator), noting that this runs BOTH ECS and Local on `RC<next_rc>` "
                "together to maintain RC-number parity (whereas in-place 'Retry stage' is only valid when zero commits changed "
                "and both legs stay on `RC<current_rc>`)."
            ),
            "read_only_rule": (
                "Strictly READ-ONLY diagnosis: NEVER retry builds, mutate git branches, or approve gates during diagnosis."
            ),
        },
    }
    evidence["deterministic_brief"] = build_deterministic_brief(evidence)
    evidence["existing_diagnosis"] = existing
    if sig:
        det_links = (evidence["deterministic_brief"] or {}).get("links") or []
        link_flags = "".join(
            f" --link \"{lnk['name']}={lnk['url']}\""
            for lnk in det_links[:3]
            if lnk.get("name") and lnk.get("url")
        )
        evidence["record_command"] = (
            f"python -m orchestrator.cli --scheduled record-diagnosis --release {orch.state.release_id} "
            f"--phase {phase_id} --step {target_step} --signature \"{sig}\" "
            "--confidence <high|medium|low> --headline \"<concise what failed>\" "
            "--root-cause \"<evidence-backed why it failed>\" "
            f"--evidence \"<key log/cluster fact 1>\" --action \"<concrete next step 1>\"{link_flags} --json"
        )
    return evidence


def pending_diagnosis_targets(
    orch,
    runs_root: str,
    config_path: str,
) -> list[dict[str, Any]]:
    """Return active frontier targets that lack a recorded AI diagnosis for their current `failure_signature`."""
    if orch.state.halt or orch.state.cancellation or not orch.gate.signed:
        return []
    selection = orch.scheduling()
    frontier = selection.frontier
    if frontier is None or not selection.phase(frontier.id).due:
        return []

    targets: list[dict[str, Any]] = []
    seen: set[str] = set()

    for s_ready in selection.steps:
        step = s_ready.definition
        if step.phase_id != frontier.id or s_ready.complete or not s_ready.prerequisites_met:
            continue
        rec = orch.state.get_step(step.phase_id, step.id)
        check_step_id = "rc_report_gate" if (step.phase_id == "build_verify" and step.id == "rc_report_notify") else step.id
        canonical_key = f"{step.phase_id}.{check_step_id}"
        if canonical_key in seen:
            continue
        if check_step_id == "rc_report_gate" and step.phase_id == "build_verify":
            sig = compute_step_failure_signature(orch, runs_root, "build_verify", "rc_report_gate")
        elif rec.status == "blocked":
            # An open localization PR waiting for owner merge is an expected human action, not a build failure.
            if (
                step.phase_id == "ccd"
                and step.id == "localization_pr"
                and isinstance(rec.data, dict)
                and rec.data.get("pr_id")
                and str(rec.data.get("pr_status") or "").strip().lower() in ("active", "open")
            ):
                sig = None
            else:
                sig = compute_step_failure_signature(orch, runs_root, step.phase_id, step.id)
        else:
            sig = None
        if not sig:
            continue
        seen.add(canonical_key)
        step_def = orch.workflow.step(step.phase_id, check_step_id)
        sname = step_def.name if step_def else canonical_key
        existing = stored_diagnosis(orch.state, step.phase_id, check_step_id, expected_signature=sig)
        if (
            existing
            and existing.get("source") == "ai"
            and not is_parroted_diagnosis(existing.get("headline", ""), existing.get("root_cause", ""), sname)
        ):
            continue
        targets.append({
            "scope": "ai_diagnosis",
            "step": canonical_key,
            "phase": step.phase_id,
            "step_id": check_step_id,
            "name": f"Diagnose failure — {sname}",
            "failure_signature": sig,
            "requires_approval": False,
            "instructions": (
                "DEEP ROOT-CAUSE INVESTIGATION (READ-ONLY — NEVER PARROT `step_note`!): "
                "1) Run `diagnose_command` to pull the ADO `/timeline` (`root_failed_stages`, `failed_tasks`, "
                "`log_excerpt`), recursive child builds (`child_builds` from `queue-build.ps1`), `rc_context`, "
                "`sibling_context`, and matching `AuthClientAndroidPipelines/` YAML snippets. "
                "2) If `timeline_fetched` is false or logs need deeper lines, query ADO directly via ADO MCP "
                "(`pipelines_build` action='get_status' + `pipelines_build_log` action='list'/'get_content' on "
                "`project` + `build_id`, following any child build IDs!). "
                "3) Follow `skill_hints.rc_parity_and_1es_rule`: NEVER tell the user to repair `D:\\a\\1\\s` on "
                "ephemeral 1ES VMs or manually rerun `queue-build.ps1` child builds before retrying the parent "
                "stage, and NEVER recommend standalone single-leg MRWP runs (causes RC-number disparity!). When "
                "an MRWP failure looks transient/flaky, recommend investigating to confirm intermittent flakiness, "
                "resolving any sibling deterministic blocker FIRST, and re-running `RC<next_rc>` via `retrigger-rc` "
                "(Stage `Trigger RC Testing` on the Release Orchestrator) so BOTH ECS and Local run `RC<next_rc>` together. "
                "4) Persist via `record_command`: `--headline` MUST name the exact failed stage/task/child-build or "
                "exception, `--root-cause` MUST explain WHY it failed from the log error, and `--action` MUST give "
                "the concrete parity-safe remediation (`record-diagnosis` rejects generic '<Step> is blocked' / 'N stages never ran' text)."
            ),
            "diagnose_command": (
                f"python -m orchestrator.cli diagnose --release {orch.state.release_id} "
                f"--phase {step.phase_id} --step {check_step_id} --json"
            ),
            "command": (
                f"python -m orchestrator.cli diagnose --release {orch.state.release_id} "
                f"--phase {step.phase_id} --step {check_step_id} --json"
            ),
            "record_command": (
                f"python -m orchestrator.cli --scheduled record-diagnosis --release {orch.state.release_id} "
                f"--phase {step.phase_id} --step {check_step_id} --signature \"{sig}\" "
                "--confidence <high|medium|low> --headline \"<concise what failed>\" "
                "--root-cause \"<evidence-backed why it failed>\" "
                "--evidence \"<key log/cluster fact>\" --action \"<concrete next step>\" --json"
            ),
        })
    return targets


def is_parroted_diagnosis(headline: str, root_cause: str, step_name: str = "") -> bool:
    """Detect shallow diagnoses that merely repeat '<Step> is blocked' or 'N stages never ran'."""
    h = (headline or "").strip().lower()
    rc = (root_cause or "").strip().lower()
    sname = (step_name or "").strip().lower()
    if not h or h.endswith(" is blocked") or (sname and h == f"{sname} is blocked"):
        return True
    if ("downstream stages ran" in rc or "stages never ran" in rc) and not any(
        tok in rc for tok in ("task", "stage '", "stage `", "exception", "error", "child", "http", "gradle", "timeout")
    ):
        return True
    return False


def effective_diagnosis_for_step(
    orch,
    runs_root: str,
    config_path: str,
    phase_id: str,
    step_id: str,
    *,
    fetch_live_logs: bool = False,
) -> Optional[dict[str, Any]]:
    """Return ONLY the stored AI diagnosis (`source: 'ai'` or `'ai_unavailable'`).

    Never silently substitutes a deterministic fallback brief — if AI did not run,
    returns `None` (or the explicit `ai_unavailable` notice) so AI issues are never masked.
    """
    target_step = "rc_report_gate" if (phase_id == "build_verify" and step_id == "rc_report_notify") else step_id
    sig = compute_step_failure_signature(orch, runs_root, phase_id, target_step)
    if not sig:
        return None
    step_def = orch.workflow.step(phase_id, target_step)
    sname = step_def.name if step_def else ""
    stored = stored_diagnosis(orch.state, phase_id, target_step, expected_signature=sig)
    if stored is not None and (
        stored.get("source") == "ai_unavailable"
        or not is_parroted_diagnosis(stored.get("headline", ""), stored.get("root_cause", ""), sname)
    ):
        return stored
    return None


def record_step_diagnosis(
    runs_root: str,
    release_id: str,
    config_path: str,
    *,
    phase_id: str,
    step_id: str,
    signature: Optional[str],
    headline: str,
    root_cause: str,
    confidence: str = "medium",
    failure_nature: Optional[str] = None,
    evidence_bullets: Optional[list[str]] = None,
    recommended_actions: Optional[list[str]] = None,
    skills_used: Optional[list[str]] = None,
    links: Optional[list[dict[str, str]]] = None,
    sections: Optional[dict[str, Any]] = None,
    doc_links: Optional[list[dict[str, str]]] = None,
    source: str = "ai",
) -> dict[str, Any]:
    """Persist an AI (or deterministic) root-cause diagnosis on `step_rec.data['ai_diagnosis']`."""
    st, orch = C.load_orch(runs_root, release_id, config_path)
    target_step = "rc_report_gate" if (phase_id == "build_verify" and step_id == "rc_report_notify") else step_id
    step_def = orch.workflow.step(phase_id, target_step)
    if step_def is None:
        raise ValueError(f"Unknown workflow step: {phase_id}.{target_step}")
    if source == "ai" and is_parroted_diagnosis(headline, root_cause, step_def.name):
        raise ValueError(
            "Rejected redundant/parroted AI diagnosis: headline/root_cause cannot merely restate "
            "'<Step> is blocked' or 'N stages never ran'. Inspect the ADO build timeline/logs "
            "(via `diagnose` or ADO MCP `pipelines_build` / `pipelines_build_log`) and cite the "
            "actual failed stage, task, child build, or error message."
        )
    live_sig = compute_step_failure_signature(orch, runs_root, phase_id, target_step)
    eff_sig = signature or live_sig
    if not eff_sig:
        raise ValueError(
            f"Step {phase_id}.{target_step} has no active blocked state or RC test failures to diagnose."
        )
    if live_sig and signature and signature != live_sig:
        raise ValueError(
            f"Stale diagnosis signature for {phase_id}.{target_step}: expected {live_sig}, got {signature}."
        )
    conf = confidence.lower().strip() if confidence else "medium"
    if conf not in ("high", "medium", "low"):
        conf = "medium"

    valid_natures = ("transient_infra", "deterministic_blocker", "unknown")
    norm_nature = (failure_nature or "").strip().lower()
    if norm_nature not in valid_natures:
        norm_nature = classify_pipeline_failure_nature(
            "\n".join([headline, root_cause, *(evidence_bullets or [])])
        )

    # Carry forward deterministic deep links (e.g. failing task log URL) when caller omits links.
    merged_links = list(links or [])
    if not merged_links:
        det = collect_step_evidence(
            orch, runs_root, config_path, phase_id, target_step, fetch_live_logs=False
        ).get("deterministic_brief") or {}
        merged_links = list(det.get("links") or [])

    norm_sections: dict[str, dict[str, Any]] = {}
    if isinstance(sections, dict):
        for sec_key in ("local", "ecs", "authenticator"):
            sec = sections.get(sec_key)
            if not isinstance(sec, dict):
                continue
            norm_sections[sec_key] = {
                "status": str(sec.get("status") or "attention").strip().lower(),
                "summary": str(sec.get("summary") or "").strip(),
                "likely_cause": str(sec.get("likely_cause") or "").strip(),
                "evidence": [str(x).strip() for x in (sec.get("evidence") or []) if str(x).strip()][:5],
                "recommended_actions": [
                    str(x).strip() for x in (sec.get("recommended_actions") or []) if str(x).strip()
                ][:4],
            }

    payload = {
        "signature": eff_sig,
        "source": source,
        "confidence": conf,
        "failure_nature": norm_nature,
        "headline": headline.strip(),
        "root_cause": root_cause.strip(),
        "evidence": [str(x).strip() for x in (evidence_bullets or []) if str(x).strip()][:6],
        "recommended_actions": [str(x).strip() for x in (recommended_actions or []) if str(x).strip()][:5],
        "skills_used": [str(x).strip() for x in (skills_used or []) if str(x).strip()],
        "links": merged_links[:6],
        "diagnosed_at": datetime.now(timezone.utc).isoformat(),
    }
    if norm_sections:
        payload["sections"] = norm_sections
    if doc_links:
        payload["doc_links"] = [
            {"name": str(d["name"]), "url": str(d["url"])}
            for d in doc_links
            if isinstance(d, dict) and d.get("name") and d.get("url")
        ][:6]
    rec = st.get_step(phase_id, target_step)
    rec.data = {**(rec.data or {}), "ai_diagnosis": payload}
    # Merge any new task-log deep links onto blocked step links for one-click access.
    if rec.status == "blocked" and merged_links:
        existing_urls = {lnk.get("url") for lnk in (rec.links or []) if isinstance(lnk, dict)}
        for lnk in merged_links:
            if lnk.get("url") and lnk["url"] not in existing_urls:
                rec.links = list(rec.links or []) + [lnk]
                existing_urls.add(lnk["url"])
    st.set_step(phase_id, target_step, rec)
    C.save_state(st, runs_root, release_id)
    C.elog(runs_root, release_id).log(
        "step_diagnosis_recorded",
        phase=phase_id,
        step=target_step,
        source=source,
        confidence=conf,
        headline=payload["headline"],
    )
    return {
        "status": "recorded",
        "release": release_id,
        "phase": phase_id,
        "step": target_step,
        "diagnosis": payload,
    }


def record_bake_ai_triage(
    runs_root: str,
    release_id: str,
    config_path: str,
    *,
    step_id: str,
    verdict: str = "WATCH",
    summary: str = "",
    causal_findings: list[str] | None = None,
    code_attributions: list[dict[str, Any]] | None = None,
    suspect_prs: list[dict[str, Any]] | None = None,
    recommended_actions: list[str] | None = None,
    source: str = "ai",
    trigger: str = "manual",
    alert_signature: str | None = None,
    error: str | None = None,
    report_path: str | None = None,
    report_url: str | None = None,
) -> dict[str, Any]:
    """Persist Tier 2 AI Rollout Causal Synthesis metadata onto `monitor.<step_id>.data`."""
    from orchestrator import schedule as sched_mod

    now_utc = datetime.now(timezone.utc)
    st, _ = C.load_orch(runs_root, release_id, config_path)
    rec = st.get_step("monitor", step_id)
    data = dict(rec.data or {}) if isinstance(rec.data, dict) else {}
    tz = sched_mod.get_tz(st.timezone)
    local_today = now_utc.astimezone(tz).date().isoformat() if tz else now_utc.date().isoformat()
    norm_attrs = [x for x in (code_attributions or ()) if isinstance(x, dict)][:6]
    ai_record = {
        "source": str(source or "ai"),
        "trigger": str(trigger or "manual"),
        "generated_at": now_utc.isoformat(),
        "generated_date": local_today,
        "alert_signature": alert_signature or data.get("alert_signature"),
        "verdict": str(verdict or "WATCH").upper(),
        "summary": str(summary or "").strip(),
        "causal_findings": [str(x) for x in (causal_findings or ()) if x][:8],
        "code_attributions": norm_attrs,
        "suspect_prs": [x for x in (suspect_prs or ()) if isinstance(x, dict)][:6],
        "recommended_actions": [str(x) for x in (recommended_actions or ()) if x][:6],
        **({"error": str(error)} if error else {}),
    }
    data["ai_triage"] = {
        "source": ai_record["source"],
        "trigger": ai_record["trigger"],
        "generated_at": ai_record["generated_at"],
        "generated_date": ai_record["generated_date"],
        "alert_signature": ai_record["alert_signature"],
        "verdict": ai_record["verdict"],
        "summary": ai_record["summary"][:400],
        "code_attribution_count": len(norm_attrs),
        "recommended_actions": ai_record["recommended_actions"][:4],
        **({"error": ai_record["error"]} if "error" in ai_record else {}),
    }
    if report_path:
        data["report_path"] = report_path
    if report_url:
        data["report_url"] = report_url
    rec.data = data
    st.set_step("monitor", step_id, rec)
    C.save_state(st, runs_root, release_id)
    C.elog(runs_root, release_id).log(
        "bake_ai_triage_recorded",
        step=step_id,
        source=ai_record["source"],
        trigger=ai_record["trigger"],
        verdict=ai_record["verdict"],
    )
    return ai_record


def record_rc_report_artifact(
    runs_root: str,
    release_id: str,
    config_path: str,
    *,
    rc_num: int | None,
    subject: str,
    report_path: str,
    report_url: str,
    lineage: dict[str, Any],
) -> None:
    """Persist refreshed RC HTML report metadata onto `build_verify.rc_report_generate` without invalidating downstream gates."""
    st, _ = C.load_orch(runs_root, release_id, config_path)
    gen_rec = st.get_step("build_verify", "rc_report_generate")
    if gen_rec.status != "done":
        return
    rc_label = f"RC{rc_num}" if rc_num is not None else "RC"
    generated_at = datetime.now(timezone.utc).isoformat()
    prev_list = list(((gen_rec.data or {}).get("rc_reports") or []))
    entry = {
        "rc": rc_num,
        "label": f"{rc_label} Verification Report",
        "subject": subject,
        "path": report_path,
        "url": report_url,
        "generated_at": generated_at,
        "content_sha256": lineage["content_sha256"],
    }
    rc_reports = [r for r in prev_list if isinstance(r, dict) and r.get("rc") != rc_num]
    rc_reports.insert(0, entry)
    gen_rec.data = {
        **(gen_rec.data or {}),
        "rc": rc_num,
        "subject": subject,
        "report_path": report_path,
        "report_url": report_url,
        "generated_at": generated_at,
        "report_lineage": lineage,
        "rc_reports": rc_reports,
    }
    st.set_step("build_verify", "rc_report_generate", gen_rec)
    C.save_state(st, runs_root, release_id)


def format_diagnosis_markdown(diag: dict[str, Any], *, indent: str = "  ") -> list[str]:
    """Render a compact Markdown triage sub-block for Release Console / `/release-agent status`."""
    if not isinstance(diag, dict) or not diag.get("headline"):
        return []
    src = diag.get("source")
    if src == "ai_unavailable":
        lines = [
            f"{indent}- **⚠️ AI Root-Cause Triage Unavailable:** {diag['headline']}",
            f"{indent}  - **Reason:** {diag.get('root_cause') or 'Copilot/Agency AI analysis failed.'}",
        ]
        actions = diag.get("recommended_actions") or []
        if actions:
            lines.append(f"{indent}  - **What to check:** {' -> '.join(actions[:3])}")
        links = [
            f"[{lnk['name']}]({lnk['url']})"
            for lnk in (diag.get("links") or [])
            if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
        ]
        if links:
            lines.append(f"{indent}  - **Direct logs:** {' · '.join(links)}")
        return lines
    src_badge = "🤖 AI Triage" if src == "ai" else "🔍 Auto-Triage"
    conf = str(diag.get("confidence") or "medium").upper()
    lines = [
        f"{indent}- **{src_badge} ({conf} confidence):** {diag['headline']}",
        f"{indent}  - **Why it failed:** {diag.get('root_cause') or 'See evidence below.'}",
    ]
    for ev in (diag.get("evidence") or [])[:3]:
        lines.append(f"{indent}  - **Evidence:** {ev}")
    actions = diag.get("recommended_actions") or []
    if actions:
        lines.append(f"{indent}  - **What to check/do:** {' -> '.join(actions[:3])}")
    links = [
        f"[{lnk['name']}]({lnk['url']})"
        for lnk in (diag.get("links") or [])
        if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
    ]
    if links:
        lines.append(f"{indent}  - **Logs:** {' · '.join(links)}")
    return lines


def format_diagnosis_html(diag: dict[str, Any], *, title_prefix: str = "") -> str:
    """Render an Outlook-safe HTML callout card for CTA emails and the RC Verification email."""
    if not isinstance(diag, dict) or not diag.get("headline"):
        return ""
    src = diag.get("source")
    prefix = f"{escape(title_prefix)} &mdash; " if title_prefix else ""
    links_html = " &middot; ".join(
        f'<a href="{escape(str(lnk["url"]), quote=True)}" style="color:#175CD3;">{escape(str(lnk["name"]))}</a>'
        for lnk in (diag.get("links") or [])
        if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
    )
    lnk_block = f"<div style=\"margin-top:6px;\"><b>Direct logs:</b> {links_html}</div>" if links_html else ""
    if src == "ai_unavailable":
        act_items = "".join(
            f"<li style=\"margin:2px 0;\">{escape(str(act))}</li>"
            for act in (diag.get("recommended_actions") or [])[:4]
        )
        act_block = (
            f"<div style=\"margin-top:6px;\"><b>What to check:</b>"
            f"<ol style=\"margin:4px 0 0 18px;padding:0;\">{act_items}</ol></div>"
            if act_items else ""
        )
        return (
            "<div style=\"margin:8px 0 10px;padding:10px 12px;background:#FEF3F2;"
            "border-left:3px solid #D92D20;font-family:-apple-system,Segoe UI,Arial,sans-serif;"
            "font-size:13px;color:#7A271A;\">"
            f"<div><b>⚠️ {prefix}AI Root-Cause Triage Unavailable:</b> "
            f"<b>{escape(str(diag['headline']))}</b></div>"
            f"<div style=\"margin-top:4px;\"><b>Reason:</b> {escape(str(diag.get('root_cause') or ''))}</div>"
            f"{act_block}{lnk_block}</div>"
        )
    src_badge = "AI Root-Cause Triage" if src == "ai" else "Automated Failure Triage"
    conf = escape(str(diag.get("confidence") or "medium").upper())
    ev_items = "".join(
        f"<li style=\"margin:2px 0;\">{escape(str(ev))}</li>"
        for ev in (diag.get("evidence") or [])[:4]
    )
    act_items = "".join(
        f"<li style=\"margin:2px 0;\">{escape(str(act))}</li>"
        for act in (diag.get("recommended_actions") or [])[:4]
    )
    ev_block = (
        f"<div style=\"margin-top:6px;\"><b>Key evidence:</b>"
        f"<ul style=\"margin:4px 0 0 18px;padding:0;\">{ev_items}</ul></div>"
        if ev_items else ""
    )
    act_block = (
        f"<div style=\"margin-top:6px;\"><b>Recommended investigation / fix:</b>"
        f"<ol style=\"margin:4px 0 0 18px;padding:0;\">{act_items}</ol></div>"
        if act_items else ""
    )
    return (
        "<div style=\"margin:8px 0 10px;padding:10px 12px;background:#F8FAFC;"
        "border-left:3px solid #1570EF;font-family:-apple-system,Segoe UI,Arial,sans-serif;"
        "font-size:13px;color:#1D2939;\">"
        f"<div><b>🔍 {prefix}{src_badge}</b> "
        f"<span style=\"color:#475467;font-size:12px;\">({conf} confidence)</span>: "
        f"<b>{escape(str(diag['headline']))}</b></div>"
        f"<div style=\"margin-top:4px;\"><b>Likely cause:</b> {escape(str(diag.get('root_cause') or ''))}</div>"
        f"{ev_block}{act_block}{lnk_block}</div>"
    )


RC_TRIAGE_DOC_LINKS: tuple[dict[str, str], ...] = (
    {
        "name": "Broker Cherry-Pick Guide",
        "url": (
            "https://eng.ms/docs/microsoft-security/identity/"
            "entra-developer-application-platform/auth-client/"
            "authn-sdk-msal-android/android-auth-libraries/releases/"
            "internal-release-checklist/cherry-pick-process-for-broker-libraries"
        ),
    },
    {
        "name": "Android Authenticator Cherry-Pick Guide",
        "url": (
            "https://identitydivision.visualstudio.com/IdentityWiki/_git/"
            "IdentityWiki.wiki?path=/IdentityWiki/Services/"
            "Microsoft-Authenticator/Release/Android/"
            "Cherry%252DPick-to-Android-Release-Instructions.md"
            "&version=GBwikiMaster&line=1&_a=preview"
        ),
    },
)


def format_rc_triage_html(
    diag: Optional[dict[str, Any]],
    *,
    pipeline_links: Optional[list[dict[str, str]]] = None,
    doc_links: Optional[list[dict[str, str]]] = None,
    leg_summaries: Optional[dict[str, dict[str, Any]]] = None,
) -> str:
    """Render the 3-section (Local, ECS, Authenticator) Copilot AI Failure Triage block.

    Never silently substitutes a deterministic brief: when Copilot AI triage has not run yet
    or failed (`source == 'ai_unavailable'`), surfaces that explicitly alongside per-leg status,
    pipeline links, and technical documentation.
    """
    src = (diag or {}).get("source") if isinstance(diag, dict) else None
    is_ai = src == "ai" and isinstance(diag, dict) and bool(diag.get("headline"))
    is_unavailable = src == "ai_unavailable" and isinstance(diag, dict)
    sections_data = (diag.get("sections") or {}) if isinstance(diag, dict) else {}
    legs = leg_summaries or {}

    def _status_pill(st: str) -> str:
        low = str(st or "").lower()
        if low in ("clean", "pass", "ok"):
            return "<span style='display:inline-block;padding:2px 8px;border-radius:10px;background:#ecfdf3;color:#067647;font-size:11px;font-weight:700;'>CLEAN</span>"
        if low in ("warn", "warning"):
            return "<span style='display:inline-block;padding:2px 8px;border-radius:10px;background:#fffaeb;color:#b54708;font-size:11px;font-weight:700;'>WARNINGS</span>"
        return "<span style='display:inline-block;padding:2px 8px;border-radius:10px;background:#fef3f2;color:#b42318;font-size:11px;font-weight:700;'>ATTENTION</span>"

    def _render_leg_section(key: str, title: str) -> str:
        ai_sec = sections_data.get(key) if isinstance(sections_data, dict) else None
        leg_info = legs.get(key) if isinstance(legs, dict) else {}
        status = (ai_sec or {}).get("status") or (leg_info or {}).get("status") or "attention"
        leg_links = [
            f"<a href='{escape(str(lnk['url']), quote=True)}' target='_blank' rel='noopener noreferrer' style='color:#0b5cad;font-weight:600;'>{escape(str(lnk['name']))}</a>"
            for lnk in ((leg_info or {}).get("links") or [])
            if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
        ]
        leg_link_html = (
            f"<div style='margin-top:6px;font-size:12px;color:#475467;'><b>Pipeline:</b> {' &middot; '.join(leg_links)}</div>"
            if leg_links else ""
        )
        if is_ai and isinstance(ai_sec, dict) and (ai_sec.get("summary") or ai_sec.get("likely_cause")):
            ev_li = "".join(
                f"<li style='margin:2px 0;'>{escape(str(e))}</li>"
                for e in (ai_sec.get("evidence") or [])[:5]
            )
            act_li = "".join(
                f"<li style='margin:2px 0;'>{escape(str(a))}</li>"
                for a in (ai_sec.get("recommended_actions") or [])[:4]
            )
            body = ""
            if ai_sec.get("summary"):
                body += f"<div style='margin-top:4px;font-size:13px;color:#1d2939;'>{escape(str(ai_sec['summary']))}</div>"
            if ai_sec.get("likely_cause"):
                body += f"<div style='margin-top:4px;font-size:12.5px;color:#344054;'><b>Likely cause:</b> {escape(str(ai_sec['likely_cause']))}</div>"
            if ev_li:
                body += f"<div style='margin-top:5px;font-size:12.5px;color:#344054;'><b>Evidence:</b><ul style='margin:3px 0 0 18px;padding:0;'>{ev_li}</ul></div>"
            if act_li:
                body += f"<div style='margin-top:5px;font-size:12.5px;color:#344054;'><b>Recommended actions:</b><ol style='margin:3px 0 0 18px;padding:0;'>{act_li}</ol></div>"
        else:
            fallback_sum = (leg_info or {}).get("summary") or "No failures recorded for this leg."
            body = f"<div style='margin-top:4px;font-size:12.5px;color:#475467;'>{escape(str(fallback_sum))}</div>"
        return (
            f"<div style='margin-top:10px;padding:10px 12px;background:#ffffff;border:1px solid #e4e7ec;border-radius:8px;'>"
            f"<table role='presentation' width='100%' cellpadding='0' cellspacing='0'><tr>"
            f"<td style='font-size:13.5px;font-weight:700;color:#101828;'>{escape(title)}</td>"
            f"<td align='right'>{_status_pill(status)}</td></tr></table>"
            f"{body}{leg_link_html}</div>"
        )

    all_leg_specs = [
        ("local", "MRWP Local"),
        ("ecs", "MRWP ECS"),
        ("authenticator", "Authenticator ECS"),
    ]
    if legs:
        active_leg_specs = [(k, lbl) for k, lbl in all_leg_specs if k in legs]
    else:
        active_leg_specs = list(all_leg_specs)
    if len(active_leg_specs) == 1:
        sec_blocks = _render_leg_section(active_leg_specs[0][0], active_leg_specs[0][1])
        legs_scope_txt = active_leg_specs[0][1]
    else:
        sec_blocks = "".join(
            _render_leg_section(k, f"{idx}. {lbl}")
            for idx, (k, lbl) in enumerate(active_leg_specs, start=1)
        )
        legs_scope_txt = ", ".join(lbl.replace("MRWP ", "") for _, lbl in active_leg_specs[:-1]) + f", and {active_leg_specs[-1][1].replace(' ECS', '')}"

    all_pipe_links = " &middot; ".join(
        f"<a href='{escape(str(lnk['url']), quote=True)}' target='_blank' rel='noopener noreferrer' style='color:#0b5cad;'>{escape(str(lnk['name']))}</a>"
        for lnk in (pipeline_links or [])
        if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
    )
    eff_docs = list(doc_links or (diag.get("doc_links") if isinstance(diag, dict) else None) or RC_TRIAGE_DOC_LINKS)
    all_doc_links = " &middot; ".join(
        f"<a href='{escape(str(lnk['url']), quote=True)}' target='_blank' rel='noopener noreferrer' style='color:#0b5cad;'>{escape(str(lnk['name']))}</a>"
        for lnk in eff_docs
        if isinstance(lnk, dict) and lnk.get("name") and lnk.get("url")
    )
    footer_lines = []
    if all_pipe_links:
        footer_lines.append(f"<div style='margin-top:8px;font-size:12px;color:#475467;'><b>Pipeline Status:</b> {all_pipe_links}</div>")
    if all_doc_links:
        footer_lines.append(f"<div style='margin-top:4px;font-size:12px;color:#475467;'><b>Technical Docs:</b> {all_doc_links}</div>")
    footer_html = "".join(footer_lines)

    if is_ai:
        conf = escape(str(diag.get("confidence") or "medium").upper())
        header = (
            f"<div><b>✨ RC Test Failure Triage &mdash; Copilot AI</b> "
            f"<span style='color:#475467;font-size:12px;'>({conf} confidence)</span>: "
            f"<b>{escape(str(diag['headline']))}</b></div>"
            f"<div style='margin-top:4px;font-size:13px;color:#344054;'>{escape(str(diag.get('root_cause') or ''))}</div>"
        )
        bg, border = "#F8FAFC", "#1570EF"
    elif is_unavailable:
        header = (
            f"<div style='color:#7A271A;'><b>⚠️ RC Test Failure Triage &mdash; Copilot AI Unavailable:</b> "
            f"{escape(str(diag.get('root_cause') or diag.get('headline') or 'AI service unavailable'))}</div>"
            f"<div style='margin-top:4px;font-size:12.5px;color:#7A271A;'>"
            f"Click <b>✨ Run AI Failure Triage</b> in the Release Console RC Report tab once Copilot/Agency is reachable.</div>"
        )
        bg, border = "#FEF3F2", "#D92D20"
    else:
        header = (
            f"<div><b>✨ RC Test Failure Triage &mdash; Copilot AI</b> "
            f"<span style='color:#475467;font-size:12px;'>(awaiting AI analysis)</span></div>"
            f"<div style='margin-top:4px;font-size:12.5px;color:#475467;'>"
            f"Click <b>✨ Run AI Failure Triage</b> in the Release Console RC Report tab to run Copilot root-cause analysis across {escape(legs_scope_txt)}.</div>"
        )
        bg, border = "#F8FAFC", "#1570EF"

    return (
        f"<div style='margin:14px 0 10px;padding:12px 14px;background:{bg};"
        f"border:1px solid #e4e7ec;border-left:4px solid {border};border-radius:8px;"
        f"font-family:-apple-system,Segoe UI,Arial,sans-serif;font-size:13px;color:#1D2939;'>"
        f"{header}{sec_blocks}{footer_html}</div>"
    )


def synthesize_rc_recovery_plan(
    state,
    blocked_items: Optional[list[dict[str, Any]]] = None,
) -> Optional[dict[str, Any]]:
    """Synthesize a cross-leg, RC-parity-safe recovery plan when Phase 2 MRWP leg(s) are blocked.

    Prevents two classic release pitfalls:
      1. Triggering `RC<N+1>` because one leg looks flaky while the sibling leg still has an
         unresolved deterministic blocker (wasting an RC iteration).
      2. Creating RC-number disparity between ECS, Local, and Authenticator by manually queuing
         a standalone MRWP (`2519`) run on a single leg instead of advancing both legs together
         via Stage `Trigger RC Testing` on the Release Orchestrator (`retrigger-rc`).
    """
    rc_steps = ("build_verify.mrwp_ecs", "build_verify.mrwp_local", "build_verify.auth_ecs", "build_verify.auth_ecs_ui")
    leg_labels = {
        "build_verify.mrwp_ecs": "Verify MRWP (ECS)",
        "build_verify.mrwp_local": "Verify MRWP (Local)",
        "build_verify.auth_ecs": "Verify Authenticator ECS APK build",
        "build_verify.auth_ecs_ui": "Verify Authenticator ECS UI tests",
    }
    legs: list[dict[str, Any]] = []
    if blocked_items is not None:
        for item in blocked_items:
            skey = str(item.get("step") or "")
            if skey not in rc_steps:
                continue
            diag = item.get("diagnosis") if isinstance(item.get("diagnosis"), dict) else None
            blob = ""
            if diag:
                blob = "\n".join([
                    str(diag.get("headline") or ""),
                    str(diag.get("root_cause") or ""),
                    " ".join(str(x) for x in (diag.get("evidence") or [])),
                ])
                nature = diag.get("failure_nature") or classify_pipeline_failure_nature(blob)
            else:
                nature = classify_pipeline_failure_nature(str(item.get("reason") or ""))
            legs.append({
                "step": skey,
                "name": item.get("name") or leg_labels.get(skey, skey),
                "nature": nature,
                "headline": (diag.get("headline") if diag else None) or str(item.get("reason") or "")[:140],
            })
    else:
        for skey in rc_steps:
            ph, _, sid = skey.partition(".")
            rec = state.get_step(ph, sid)
            if rec.status != "blocked":
                continue
            diag = (rec.data or {}).get("ai_diagnosis")
            if isinstance(diag, dict):
                blob = "\n".join([
                    str(diag.get("headline") or ""),
                    str(diag.get("root_cause") or ""),
                    " ".join(str(x) for x in (diag.get("evidence") or [])),
                ])
                nature = diag.get("failure_nature") or classify_pipeline_failure_nature(blob)
                hl = diag.get("headline") or str(rec.note or "")[:140]
            else:
                nature = classify_pipeline_failure_nature(str(rec.note or ""))
                hl = str(rec.note or "")[:140]
            legs.append({
                "step": skey,
                "name": leg_labels.get(skey, skey),
                "nature": nature,
                "headline": hl,
            })

    mrwp_legs = [lg for lg in legs if lg["step"] in ("build_verify.mrwp_ecs", "build_verify.mrwp_local")]
    if not mrwp_legs:
        return None

    rc_ctx = resolve_rc_context(state)
    cur_rc = rc_ctx["current_rc"]
    next_rc = rc_ctx["next_rc"]
    orch_id = rc_ctx["orchestrator_run_id"]
    orch_url = rc_ctx["orchestrator_url"]
    rel_id = (
        state.get("release_id")
        if isinstance(state, dict)
        else getattr(state, "release_id", None)
    ) or "<release>"
    retrigger_cmd = f"python -m orchestrator.cli retrigger-rc --release {rel_id}"

    transient_legs = [lg for lg in legs if lg["nature"] == "transient_infra"]
    det_legs = [lg for lg in legs if lg["nature"] == "deterministic_blocker"]
    unknown_legs = [lg for lg in legs if lg["nature"] == "unknown"]

    orch_label = f"Release Orchestrator #{orch_id}" if orch_id else "the Release Orchestrator"
    steps_plan: list[str] = []
    if transient_legs and (det_legs or unknown_legs):
        t_names = ", ".join(lg["name"] for lg in transient_legs)
        other_legs = det_legs + unknown_legs
        d_names = ", ".join(lg["name"] for lg in other_legs)
        steps_plan.append(
            f"Resolve outstanding issue(s) first ({d_names}): fix the non-transient blocker(s) before deciding "
            f"whether to retry in place or advance to `RC{next_rc}`."
        )
        steps_plan.append(
            f"For the transient flake on {t_names}: if no code/branch commits changed, click **Retry stage** "
            f"in Azure DevOps to keep both legs on `RC{cur_rc}`. If a code/branch fix was needed, re-run Stage "
            f"`Trigger RC Testing` on {orch_label} in Azure DevOps so BOTH `RC{next_rc}-ECS` and `RC{next_rc}-Local` "
            f"advance together."
        )
    elif transient_legs:
        t_names = ", ".join(lg["name"] for lg in transient_legs)
        steps_plan.append(
            f"**Start with a simple retry in Azure DevOps:** click **Retry stage** on the failed stage(s) for "
            f"{t_names}. Because zero code/branch commits changed, retrying in place is fast and keeps both legs on `RC{cur_rc}`."
        )
        steps_plan.append(
            f"Only if the retry fails again and requires a branch/config fix: commit the fix and re-run Stage "
            f"`Trigger RC Testing` on {orch_label} in Azure DevOps so BOTH `RC{next_rc}-ECS` and `RC{next_rc}-Local` advance together."
        )
    else:
        b_names = ", ".join(lg["name"] for lg in legs)
        steps_plan.append(
            f"Resolve the root-cause blocker(s) across {b_names} first (or try **Retry stage** in Azure DevOps if the log shows a transient blip)."
        )
        steps_plan.append(
            f"If your fix modifies any branch, submodule, or version (or if `-rc{cur_rc}-*` packages already published), "
            f"re-run Stage `Trigger RC Testing` on {orch_label} in Azure DevOps so BOTH `RC{next_rc}-ECS` and "
            f"`RC{next_rc}-Local` advance together."
        )

    steps_plan.append(
        f"Keep ECS and Local on the same RC number: NEVER queue a standalone single-leg MRWP (`2519`) or Authenticator "
        f"(`475778`) build with a mismatched RC number. Retrying a failed stage inside an existing `RC{cur_rc}` run is "
        f"always safe when zero code commits changed."
    )

    return {
        "current_rc": cur_rc,
        "next_rc": next_rc,
        "orchestrator_run_id": orch_id,
        "orchestrator_url": orch_url,
        "retrigger_command": retrigger_cmd,
        "has_transient": bool(transient_legs),
        "has_deterministic_blocker": bool(det_legs),
        "transient_legs": [lg["step"] for lg in transient_legs],
        "deterministic_legs": [lg["step"] for lg in det_legs],
        "title": f"Coordinated RC Recovery & Parity Guidance (RC{cur_rc} -> RC{next_rc})",
        "steps": steps_plan,
    }


def format_rc_recovery_plan_markdown(plan: Optional[dict[str, Any]], *, indent: str = "") -> list[str]:
    if not isinstance(plan, dict) or not plan.get("steps"):
        return []
    orch_link = (
        f" ([Release Orchestrator #{plan['orchestrator_run_id']}]({plan['orchestrator_url']}))"
        if plan.get("orchestrator_run_id") and plan.get("orchestrator_url")
        else ""
    )
    lines = [f"{indent}🧭 **{plan['title']}**{orch_link}:"]
    for idx, step_txt in enumerate(plan["steps"], start=1):
        lines.append(f"{indent}  {idx}. {step_txt}")
    return lines


def format_rc_recovery_plan_html(plan: Optional[dict[str, Any]]) -> str:
    if not isinstance(plan, dict) or not plan.get("steps"):
        return ""
    orch_html = (
        f' &middot; <a href="{escape(str(plan["orchestrator_url"]), quote=True)}" style="color:#B54708;">'
        f'Release Orchestrator #{escape(str(plan["orchestrator_run_id"]))}</a>'
        if plan.get("orchestrator_run_id") and plan.get("orchestrator_url")
        else ""
    )
    items_html = "".join(
        f"<li style=\"margin:3px 0;\">{escape(str(st))}</li>"
        for st in plan["steps"]
    )
    return (
        "<div style=\"margin:10px 0 12px;padding:10px 14px;background:#FFFAEB;"
        "border-left:4px solid #F79009;font-family:-apple-system,Segoe UI,Arial,sans-serif;"
        "font-size:13px;color:#1D2939;\">"
        f"<div><b>🧭 {escape(str(plan['title']))}</b>{orch_html}</div>"
        f"<ol style=\"margin:6px 0 0 18px;padding:0;\">{items_html}</ol></div>"
    )

