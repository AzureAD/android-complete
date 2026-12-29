# Copyright (c) Microsoft Corporation. All rights reserved.
"""Broker & Common flight diff and ADO `release` variable-group (#40 `local-flights`) audit.

Used by `steps/preflight/flight_reminder.py` to generate a verified table of all newly added
and default-changed flags in Broker (`BrokerFlight.java`) and Common (`CommonFlight.java`)
between the latest release tag and `origin/dev`, cross-checked against the `local-flights`
variable in `IdentityDivision/Engineering` variable group #40 (`release`).
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
import re
import subprocess
from typing import Any

from tools import pipelines as P

RELEASE_VAR_GROUP_ID = 40
RELEASE_VAR_NAME = "local-flights"

REPO_FLIGHT_SPECS: tuple[dict[str, str], ...] = (
    {
        "key": "common",
        "label": "Common",
        "dir": "common",
        "path": "common4j/src/main/com/microsoft/identity/common/java/flighting/CommonFlight.java",
    },
    {
        "key": "broker",
        "label": "Broker",
        "dir": "broker",
        "path": "broker4j/src/main/com/microsoft/identity/broker4j/broker/flighting/BrokerFlight.java",
    },
)

_TAG_SEMVER_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_ENUM_HEAD_RE = re.compile(
    r'(?:@FlightMeta\s*\((?P<meta>[^)]*)\)\s*)?'
    r'(?P<enum>[A-Z][A-Z0-9_]+)\s*\(\s*"(?P<key>[^"]+)"\s*,',
    re.S,
)
_OWNER_RE = re.compile(r'owner\s*=\s*"([^"]*)"')
_INT_RE = re.compile(r"^-?\d+[lL]?$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+[fFdD]?$")


def _strip_java_comments(text: str) -> str:
    """Remove Java // and /* ... */ comments while preserving string literals."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_balanced_arg(text: str, start: int) -> tuple[str, int] | None:
    """Read from `start` (right after the comma inside `ENUM("Key", <expr>)`) until the matching `)`."""
    depth = 1
    i, n = start, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return (" ".join(text[start:i].split()), i + 1)
        i += 1
    return None


def classify_java_default(expr: str) -> tuple[str, Any, str]:
    """Infer `(value_type, parsed_value, display_str)` from a Java flight default expression."""
    raw = " ".join((expr or "").split()).strip()
    low = raw.lower()
    if low == "true":
        return ("boolean", True, "true")
    if low == "false":
        return ("boolean", False, "false")
    if _INT_RE.fullmatch(raw):
        val = int(raw.rstrip("lL"))
        return ("int", val, str(val))
    if _FLOAT_RE.fullmatch(raw):
        val = float(raw.rstrip("fFdD"))
        return ("double", val, str(val))
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        try:
            s_val = json.loads(raw)
        except json.JSONDecodeError:
            s_val = raw[1:-1]
        if isinstance(s_val, str) and s_val.lstrip().startswith(("{", "[")):
            try:
                j_val = json.loads(s_val)
                return ("JSON", j_val, s_val)
            except json.JSONDecodeError:
                pass
        return ("string", s_val, str(s_val))
    if "JSONObject" in raw or "JSONArray" in raw or "SamplingConfig" in raw or "Json" in raw:
        m_str = re.search(r'"((?:\\.|[^"\\])*)"', raw)
        if m_str:
            try:
                inner = json.loads(f'"{m_str.group(1)}"')
                return ("JSON", json.loads(inner), inner)
            except Exception:  # noqa: BLE001
                pass
        return ("JSON", raw, raw)
    # Named constant (e.g., DEFAULT_TIMEOUT_MS)
    if re.search(r"TIME_?OUT|MS|MILLIS|SECONDS|COUNT|LIMIT|SIZE|VERSION", raw, re.IGNORECASE):
        return ("int", raw, raw)
    return ("string", raw, raw)


def parse_flight_enum(java_source: str) -> dict[str, dict[str, Any]]:
    """Parse `CommonFlight.java` or `BrokerFlight.java` into `{flag_key: {enum, owner, value_type, default_value, default_display, raw_default}}`."""
    cleaned = _strip_java_comments(java_source or "")
    # Stop at the enum body's `;` separating constants from methods/fields.
    out: dict[str, dict[str, Any]] = {}
    pos = 0
    while True:
        m = _ENUM_HEAD_RE.search(cleaned, pos)
        if not m:
            break
        enum_name = m.group("enum")
        key = m.group("key")
        meta = m.group("meta") or ""
        bal = _extract_balanced_arg(cleaned, m.end())
        if bal is None:
            pos = m.end()
            continue
        default_expr, end_pos = bal
        # Confirm followed by `,` or `;` (valid enum constant, not a method call)
        tail = cleaned[end_pos:].lstrip()
        if not tail or tail[0] not in (",", ";"):
            pos = m.end()
            continue
        pos = end_pos
        if enum_name.startswith("MOCK_FLIGHT_"):
            continue
        om = _OWNER_RE.search(meta)
        owner = om.group(1).strip() if om else ""
        vtype, parsed_val, display_str = classify_java_default(default_expr)
        out[key] = {
            "enum": enum_name,
            "key": key,
            "owner": owner,
            "value_type": vtype,
            "default_value": parsed_val,
            "default_display": display_str,
            "raw_default": default_expr,
        }
        if tail[0] == ";":
            break
    return out


def parse_relaxed_local_flights(raw_value: str) -> dict[str, Any]:
    """Parse ADO `local-flights` relaxed JSON (unquoted keys, nested objects/arrays, booleans, numbers, strings)."""
    text = str(raw_value or "").strip()
    if not text:
        return {}
    # First try strict JSON.
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass

    # Quote unquoted object keys outside string literals so json.loads can parse safely.
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch in "{,":
            out.append(ch)
            i += 1
            while i < n and text[i].isspace():
                out.append(text[i])
                i += 1
            if i < n and text[i] not in ('"', "}", "]"):
                # Read unquoted identifier up to ':'
                k_start = i
                while i < n and text[i] not in (":", ",", "}", "\r", "\n"):
                    i += 1
                key_tok = text[k_start:i].strip()
                if key_tok and i < n and text[i] == ":":
                    out.append(json.dumps(key_tok))
                else:
                    out.append(text[k_start:i])
            continue
        out.append(ch)
        i += 1
    normalized = "".join(out)
    try:
        parsed = json.loads(normalized)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        # Resilient flat key:value fallback if an individual entry has unusual quoting.
        fallback: dict[str, Any] = {}
        for m in re.finditer(r'["\']?([A-Za-z0-9_.-]+)["\']?\s*:\s*([^,}]+)', text):
            k = m.group(1).strip()
            v_raw = m.group(2).strip()
            if v_raw.lower() == "true":
                fallback[k] = True
            elif v_raw.lower() == "false":
                fallback[k] = False
            elif _INT_RE.fullmatch(v_raw):
                fallback[k] = int(v_raw)
            elif _FLOAT_RE.fullmatch(v_raw):
                fallback[k] = float(v_raw)
            else:
                fallback[k] = v_raw.strip('"').strip("'")
        return fallback


def infer_runtime_value_type(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "double"
    if isinstance(val, (dict, list)):
        return "JSON"
    return "string"


def format_release_var_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (dict, list)):
        return json.dumps(val, separators=(",", ":"))
    return str(val)


def evaluate_flag_action(
    default_value: Any,
    value_type: str,
    release_var_present: bool,
    release_var_value: Any = None,
) -> tuple[str, str]:
    """Return `(status_code, action_label)` using the release-team verification rules:

    - Not present in `local-flights` -> Action Required (will not be tested)
    - `default == False` and `local-flights == True` -> OK
    - `default == False` and `local-flights == False` -> Action Required (disabled / not tested)
    - `default == True` and `local-flights == True` -> OK
    - `default == True` and `local-flights == False` -> Action Required (disabled in local-flights; flight enabled by default)
    - Non-boolean: equal -> OK; differs -> Action Required
    """
    if not release_var_present:
        if isinstance(default_value, bool) or value_type == "boolean":
            def_b = default_value if isinstance(default_value, bool) else str(default_value).lower() == "true"
            if def_b:
                return (
                    "action_required",
                    "⚠️ Action Required — Add to local-flights (enabled by default; must be tested)",
                )
            return (
                "action_required",
                "⚠️ Review Required — Not in local-flights (not tested; set true if rolling out this period)",
            )
        return (
            "action_required",
            "⚠️ Action Required — Add to local-flights (not tested)",
        )

    if isinstance(default_value, bool) or value_type == "boolean":
        def_b = default_value if isinstance(default_value, bool) else str(default_value).lower() == "true"
        var_b = (
            release_var_value
            if isinstance(release_var_value, bool)
            else str(release_var_value).strip().lower() == "true"
        )
        if not def_b and var_b:
            return ("ok", "✅ OK")
        if def_b and var_b:
            return ("ok", "✅ OK")
        if def_b and not var_b:
            return ("action_required", "⚠️ Action Required — Disabled in local-flights (flight enabled by default)")
        return (
            "action_required",
            "⚠️ Review Required — Set to false (not tested; set true if rolling out this period)",
        )

    if default_value == release_var_value or str(default_value).strip() == str(release_var_value).strip():
        return ("ok", "✅ OK")
    return ("action_required", "⚠️ Action Required — Value differs from default")


def evaluate_default_changed_action(release_var_present: bool) -> tuple[str, str]:
    """Cleanup rule for existing flags whose default value changed: verify removed from `local-flights`."""
    if not release_var_present:
        return ("ok", "✅ OK — Not in local-flights")
    return ("action_required", "⚠️ Action Required — Remove from local-flights (no longer needed)")


def fetch_release_local_flights(timeout: int = 30) -> tuple[bool, dict[str, Any], str]:
    """Read ADO variable group #40 (`release`) -> `local-flights` from `IdentityDivision/Engineering`."""
    url = (
        f"{P.ENGINEERING_ORG.rstrip('/')}/{P.ENGINEERING_PROJECT}"
        f"/_apis/distributedtask/variablegroups/{RELEASE_VAR_GROUP_ID}?api-version=7.1-preview.2"
    )
    ok, data, detail = P._ado_rest_get(url, timeout)
    if not ok:
        return (False, {}, detail)
    variables = (data or {}).get("variables") if isinstance(data, Mapping) else None
    entry = variables.get(RELEASE_VAR_NAME) if isinstance(variables, Mapping) else None
    raw = str((entry or {}).get("value") or "") if isinstance(entry, Mapping) else ""
    if not raw.strip():
        return (False, {}, f"Variable '{RELEASE_VAR_NAME}' in variable group #{RELEASE_VAR_GROUP_ID} is empty or missing")
    return (True, parse_relaxed_local_flights(raw), "")


def _latest_release_tag(repo_dir: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", repo_dir, "tag", "--list", "v*"],
        capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        return None
    best: tuple[tuple[int, int, int], str] | None = None
    for line in proc.stdout.splitlines():
        tag = line.strip()
        m = _TAG_SEMVER_RE.fullmatch(tag)
        if not m:
            continue
        ver_t = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if best is None or ver_t > best[0]:
            best = (ver_t, tag)
    return best[1] if best else None


def _git_show(repo_dir: str, ref: str, rel_path: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", repo_dir, "show", f"{ref}:{rel_path}"],
        capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
    )
    return proc.stdout if proc.returncode == 0 else None


def _git_author_for_flag(repo_dir: str, target_ref: str, rel_path: str, flag_key: str) -> str:
    proc = subprocess.run(
        ["git", "-C", repo_dir, "log", "-n", "1", "-S", flag_key, "--format=%an", target_ref, "--", rel_path],
        capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def diff_repo_flights(
    old_source: str,
    new_source: str,
    local_flights: Mapping[str, Any],
    *,
    repo_label: str,
    author_fallback_fn=None,
) -> list[dict[str, Any]]:
    """Diff `old_source` vs `new_source` flight enums and cross-check every added/changed flag against `local_flights`."""
    old_map = parse_flight_enum(old_source)
    new_map = parse_flight_enum(new_source)
    rows: list[dict[str, Any]] = []

    for key, info in new_map.items():
        old_info = old_map.get(key)
        if old_info is not None and old_info["raw_default"] == info["raw_default"]:
            continue
        change_kind = "new" if old_info is None else "default_changed"
        present = key in local_flights
        var_val = local_flights.get(key) if present else None
        # Prefer runtime type from release var if Java default was an opaque constant.
        vtype = info["value_type"]
        if present and vtype == "string" and isinstance(var_val, (bool, int, float, dict, list)):
            vtype = infer_runtime_value_type(var_val)
        owner = info["owner"]
        if not owner and callable(author_fallback_fn):
            owner = str(author_fallback_fn(key) or "").strip()
        if change_kind == "default_changed":
            status_code, action_label = evaluate_default_changed_action(present)
        else:
            status_code, action_label = evaluate_flag_action(
                info["default_value"], vtype, present, var_val
            )
        rows.append({
            "repo": repo_label,
            "flag_name": key,
            "flag_type": vtype,
            "owner": owner or "TBD",
            "default_value": info["default_display"],
            "release_var_present": present,
            "release_var_value": format_release_var_value(var_val) if present else "(not set)",
            "status": status_code,
            "action": action_label,
            "change_kind": change_kind,
        })
    return rows


def collect_new_flags_audit(
    workspace_root: str | None = None,
    *,
    fetch_remote: bool = False,
    local_flights_override: Mapping[str, Any] | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Collect added & default-changed Broker + Common flags and verify each against variable group #40."""
    root = workspace_root or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    if local_flights_override is not None:
        local_flights = dict(local_flights_override)
    else:
        ok_lf, local_flights, lf_det = fetch_release_local_flights()
        if not ok_lf:
            return (False, None, f"Could not read ADO release variable group #{RELEASE_VAR_GROUP_ID}: {lf_det}")

    all_rows: list[dict[str, Any]] = []
    comparisons: dict[str, dict[str, str]] = {}
    for spec in REPO_FLIGHT_SPECS:
        repo_dir = os.path.join(root, spec["dir"])
        if not os.path.isdir(repo_dir):
            return (False, None, f"Repository checkout not found: {repo_dir}")
        if fetch_remote:
            subprocess.run(
                ["git", "-C", repo_dir, "fetch", "origin", "dev", "--tags", "--quiet"],
                capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace",
            )
        prev_tag = _latest_release_tag(repo_dir)
        if not prev_tag:
            return (False, None, f"No release tag (vX.Y.Z) found in {spec['label']} ({repo_dir})")
        target_ref = "origin/dev"
        new_src = _git_show(repo_dir, target_ref, spec["path"])
        if new_src is None:
            target_ref = "dev"
            new_src = _git_show(repo_dir, target_ref, spec["path"])
        old_src = _git_show(repo_dir, prev_tag, spec["path"])
        if old_src is None or new_src is None:
            return (
                False,
                None,
                f"Could not read {spec['path']} at {prev_tag} / {target_ref} in {spec['label']}",
            )
        comparisons[spec["key"]] = {"from": prev_tag, "to": target_ref}
        rows = diff_repo_flights(
            old_src,
            new_src,
            local_flights,
            repo_label=spec["label"],
            author_fallback_fn=lambda fk, rd=repo_dir, tr=target_ref, rp=spec["path"]: _git_author_for_flag(rd, tr, rp, fk),
        )
        all_rows.extend(rows)

    new_rows = [r for r in all_rows if r.get("change_kind") != "default_changed"]
    flipped_rows = [r for r in all_rows if r.get("change_kind") == "default_changed"]
    action_required_count = sum(1 for r in all_rows if r["status"] == "action_required")
    return (
        True,
        {
            "rows": new_rows,
            "default_changed_rows": flipped_rows,
            "comparisons": comparisons,
            "total": len(all_rows),
            "new_total": len(new_rows),
            "default_changed_total": len(flipped_rows),
            "action_required_count": action_required_count,
        },
        "",
    )
