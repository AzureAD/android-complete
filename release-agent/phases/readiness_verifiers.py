"""Readiness AUTO verifiers.

An auto verifier must FULLY verify its item — it returns pass or fail, never a
half-measure. If something cannot be fully proven programmatically, it must NOT
be an auto item (make it an attest item in readiness.yaml instead).

Contract:  verify(item) -> VerifyResult(status, message)
  status: "pass" | "fail"
"""
from __future__ import annotations
from dataclasses import dataclass
import os


@dataclass
class VerifyResult:
    status: str        # "pass" | "fail"
    message: str
    details: list = None   # optional per-check breakdown: [{name, url, ok, detail}]
    extra: dict = None     # optional structured proof fields persisted on readiness_items

    @property
    def ok(self) -> bool:
        return self.status == "pass"


def verify_build_defs(item: dict, state=None) -> VerifyResult:
    """Confirm the engineer can access every configured ADO build definition,
    using `az pipelines build definition show`, and validate target-branch YAML
    contracts for Authenticator pipelines (`475778` parameters, `397224` stages).
    Returns per-check details (name, url, ok) so the display can link each one."""
    from tools.checks import check_ado_build_def
    from tools import pipelines as P

    checks = [c for c in item.get("checks", []) if c.get("type") == "ado_build_def"]
    if not checks:
        return VerifyResult("fail", "no build definitions configured to check", [])
    details, any_fail = [], False
    checked_ids: list[int] = []
    for c in checks:
        r = check_ado_build_def(c["org"], c["project"], c["id"])
        details.append({"name": c.get("name", str(c["id"])), "url": c.get("url"),
                        "ok": r.ok, "detail": r.detail})
        if r.ok and str(c.get("id", "")).isdigit():
            checked_ids.append(int(c["id"]))
        if not r.ok:
            any_fail = True

    if state is not None and not any_fail and checked_ids:
        hf = getattr(state, "hotfix", None) if isinstance(getattr(state, "hotfix", None), dict) else {}
        target_ref = (
            str(hf.get("source_branch") or "working").strip()
            if getattr(state, "release_kind", "monthly") == "hotfix"
            else "working"
        )
        contract_checks = P.check_auth_pipeline_contracts(target_ref, def_ids=checked_ids)
        for cc in contract_checks:
            details.append(cc)
            if not cc.get("ok"):
                any_fail = True

    msg = "; ".join(f"{'OK' if d['ok'] else 'FAIL'} {d['name']}" for d in details)
    return VerifyResult("fail" if any_fail else "pass", msg, details)


def verify_mcp_servers(item: dict) -> VerifyResult:
    """Confirm the Copilot Agency MCP runtime (`agency.exe`) is installed and healthy.

    Host-agnostic: Python invokes `agency.exe mcp <server>` directly over stdio
    for `mail`, `teams`, `calendar`, `workiq`, `kusto`, and `icm` without
    requiring any per-host MCP configuration file on disk.
    """
    import subprocess
    from orchestrator import agency_mcp as A

    try:
        exe = A.resolve_agency_exe()
    except A.AgencyTransportUnavailableError as exc:
        return VerifyResult(
            "fail",
            f"Copilot Agency CLI not found ({exc}) — install https://aka.ms/agency or set RELEASE_AGENT_AGENCY_EXE",
            [{"name": "Copilot Agency CLI", "url": "https://aka.ms/agency", "ok": False, "detail": str(exc)}],
        )
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return VerifyResult(
            "fail",
            f"Copilot Agency CLI failed `--version`: {exc}",
            [{"name": "Copilot Agency CLI", "url": "https://aka.ms/agency", "ok": False, "detail": str(exc)}],
        )
    ver = ((proc.stdout or proc.stderr or "").strip().splitlines() or ["ok"])[0]
    if proc.returncode != 0:
        return VerifyResult(
            "fail",
            f"Copilot Agency CLI exited {proc.returncode}: {ver}",
            [{"name": "Copilot Agency CLI", "url": "https://aka.ms/agency", "ok": False, "detail": ver}],
        )
    return VerifyResult(
        "pass",
        f"Copilot Agency ready: {ver} ({exe})",
        [{"name": "Copilot Agency CLI", "url": "https://aka.ms/agency", "ok": True, "detail": f"{ver} ({exe})"}],
    )


def verify_m365_capabilities(item: dict, state=None) -> VerifyResult:
    """Verify owner profile/calendar, distribution roster, and Teams chat/membership
    directly in Python via `structured_fetch.read` (`shell=False`, full automatic
    pagination, no PowerShell `$filter`/`$select` mangling)."""
    from orchestrator import m365_capabilities as M

    if state is None:
        return VerifyResult("fail", "release state missing for m365_capabilities verifier", [])
    try:
        proof = M.fetch_live_evidence(state)
    except Exception as exc:
        return VerifyResult("fail", str(exc), [])
    checks = proof.get("checks", [])
    extra = {k: v for k, v in proof.items() if k != "checks"}
    return VerifyResult(
        "pass",
        "verified: " + ", ".join(c["name"] for c in checks),
        details=checks,
        extra=extra,
    )


def verify_kusto_access(item: dict, state=None) -> VerifyResult:
    """Verify read access to the configured ADX cluster/database directly in Python via Copilot Agency (`agency mcp kusto`)."""
    from orchestrator import agency_mcp as A

    cluster_uri = str(item.get("cluster_uri") or "").strip()
    database = str(item.get("database") or "").strip()
    if not cluster_uri or not database:
        return VerifyResult("fail", "missing cluster_uri or database on adx_access readiness item", [])
    try:
        rows = A.query_kusto(cluster_uri, database, "print 1")
    except Exception as exc:  # noqa: BLE001
        return VerifyResult("fail", f"Tool/connector failure (agency kusto): {exc}", [])
    if not rows:
        return VerifyResult("fail", f"Kusto probe returned empty result on {cluster_uri}", [])
    return VerifyResult(
        "pass",
        f"verified via Copilot Agency kusto: {cluster_uri} ({database})",
        details=[{"name": "ADX print 1", "ok": True, "detail": f"{cluster_uri} / {database}"}],
    )


def verify_oncall(item: dict, state=None) -> VerifyResult:
    """Verify the release owner is not currently primary on-call directly in Python via Copilot Agency (`agency mcp icm`)."""
    from orchestrator import agency_mcp as A

    owner = getattr(state, "owner_email", None) if state is not None else None
    if not owner:
        return VerifyResult("fail", "release owner_email is unset; run set-owner before checking on-call", [])
    team_id = item.get("team_id")
    team_name = item.get("team_name") or f"team {team_id}"
    if not team_id:
        return VerifyResult("fail", "missing team_id on oncall_now readiness item", [])
    try:
        info = A.inspect_icm_oncall(int(team_id), owner_email=owner)
    except Exception as exc:  # noqa: BLE001
        return VerifyResult("fail", f"Tool/connector failure (agency icm): {exc}", [])
    primary_label = info.get("primary_alias") or info.get("primary_upn") or "unknown"
    if info.get("is_primary"):
        return VerifyResult(
            "fail",
            f"currently primary on-call for {team_name} ({primary_label})",
            details=[{"name": team_name, "ok": False, "detail": f"primary={primary_label}"}],
        )
    if info.get("is_backup"):
        return VerifyResult(
            "pass",
            f"backup on-call only (primary is {primary_label}); backup does not block",
            details=[{"name": team_name, "ok": True, "detail": f"backup only; primary={primary_label}"}],
        )
    return VerifyResult(
        "pass",
        f"not on-call for {team_name} (current primary: {primary_label})",
        details=[{"name": team_name, "ok": True, "detail": f"primary={primary_label}"}],
    )


def verify_play_console_api(item: dict, state=None) -> VerifyResult:
    """Verify Azure Key Vault remote JWT signing + Google Play Publisher & Vitals APIs."""
    from tools import play_console as PC

    res = PC.collect_play_signals("production")
    status = res.get("status")
    vitals_status = res.get("vitals_status")
    if status != "ok":
        detail = str(res.get("detail") or status or "unknown error")
        return VerifyResult(
            "fail",
            f"Google Play Console API check failed ({status}): {detail}",
            details=[{"name": "Play Console API (production)", "ok": False, "detail": detail}],
        )
    if vitals_status != "ok":
        return VerifyResult(
            "fail",
            f"Google Play Publisher API ok, but Android Vitals Reporting API failed: {vitals_status}",
            details=[
                {"name": "Android Publisher v3", "ok": True, "detail": str(res.get("release_name") or "ok")},
                {"name": "Play Developer Reporting v1beta1", "ok": False, "detail": str(vitals_status)},
            ],
        )
    rel = res.get("release_name") or "production"
    anr = res.get("user_perceived_anr_rate_pct")
    anr_str = f", user-perceived ANR {anr}%" if anr is not None else ""
    return VerifyResult(
        "pass",
        f"verified via Key Vault remote signing: prod={rel}{anr_str}",
        details=[
            {"name": "Android Publisher v3", "ok": True, "detail": f"production={rel} ({res.get('lifecycle_state')})"},
            {"name": "Play Developer Reporting v1beta1", "ok": True, "detail": f"vitals=ok{anr_str}"},
        ],
    )


def verify_teams_notify(item: dict, state=None) -> VerifyResult:
    """Verify Microsoft Teams MCP reachability directly in Python via Copilot Agency (`agency mcp teams`)."""
    from orchestrator import agency_mcp as A

    try:
        resp = A.get_shared_session("teams").call("GetUserPresence", {}, timeout=30.0)
    except Exception as exc:  # noqa: BLE001
        return VerifyResult("fail", f"Tool/connector failure (agency teams): {exc}", [])
    avail = (resp.get("availability") if isinstance(resp, dict) else None) or "ok"
    return VerifyResult(
        "pass",
        f"verified via Copilot Agency teams MCP (presence: {avail})",
        details=[{"name": "Agency Teams MCP (GetUserPresence)", "ok": True, "detail": f"presence={avail}"}],
    )


def verify_ccd_confirmed(item: dict, state=None) -> VerifyResult:
    """Validate that the release CCD is temporally viable and reconciled with pipeline 3155."""
    from orchestrator import ccd_check

    if state is None:
        return VerifyResult("fail", "release state missing for ccd_confirmed verifier", [])
    res = ccd_check.evaluate_ccd(state)
    status = "pass" if res.get("status") == "match" else "fail"
    return VerifyResult(status, res.get("message") or str(res.get("status")), details=res.get("checks") or [])


REGISTRY = {
    "build_defs": verify_build_defs,
    "ccd_confirmed": verify_ccd_confirmed,
    "mcp_servers": verify_mcp_servers,
    "m365_capabilities": verify_m365_capabilities,
    "teams_notify": verify_teams_notify,
    "kusto_access": verify_kusto_access,
    "oncall": verify_oncall,
    "play_console_api": verify_play_console_api,
}


def get_verifier(verifier_id: str):
    return REGISTRY.get(verifier_id)
