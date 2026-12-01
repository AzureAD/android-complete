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


def verify_build_defs(item: dict) -> VerifyResult:
    """Confirm the engineer can access every configured ADO build definition,
    using `az pipelines build definition show`. Fully verified access — pass/fail.
    Returns per-check details (name, url, ok) so the display can link each one."""
    from tools.checks import check_ado_build_def

    checks = [c for c in item.get("checks", []) if c.get("type") == "ado_build_def"]
    if not checks:
        return VerifyResult("fail", "no build definitions configured to check", [])
    details, any_fail = [], False
    for c in checks:
        r = check_ado_build_def(c["org"], c["project"], c["id"])
        details.append({"name": c.get("name", str(c["id"])), "url": c.get("url"),
                        "ok": r.ok, "detail": r.detail})
        if not r.ok:
            any_fail = True
    msg = "; ".join(f"{'OK' if d['ok'] else 'FAIL'} {d['name']}" for d in details)
    return VerifyResult("fail" if any_fail else "pass", msg, details)


def verify_mcp_servers(item: dict) -> VerifyResult:
    """Confirm every MCP server the skill needs (ICM, Kusto/ADX, Teams) is registered
    in Scout's config. Reuses the infra preflight in READ-ONLY mode (register=False)
    against config/requirements.yaml — the single source of truth for MCP deps.
    Fully verified: pass only if all are `present`, else fail listing the missing
    ones (fix = run bootstrap / `infra --register`, then RESTART Scout)."""
    from orchestrator import infra

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    req_path = os.path.join(root, "config", "requirements.yaml")
    try:
        req = infra.load_requirements(req_path)
    except OSError as e:
        return VerifyResult("fail", f"cannot read requirements.yaml: {e}", [])
    results = infra.ensure_mcp_servers(req, register=False)
    if not results:
        return VerifyResult("fail", "no MCP servers configured to check", [])
    details, missing = [], []
    for r in results:
        ok = r.get("status") == "present"
        details.append({"name": r.get("name", r.get("scout_key")), "url": None,
                        "ok": ok, "detail": r.get("detail", "")})
        if not ok:
            missing.append(r.get("scout_key") or r.get("id"))
    if missing:
        return VerifyResult(
            "fail",
            "not registered: " + ", ".join(missing)
            + " — run bootstrap (or `python -m orchestrator.cli infra`), then RESTART Scout",
            details)
    return VerifyResult(
        "pass", "registered: " + ", ".join(r.get("scout_key", "?") for r in results), details)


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


REGISTRY = {
    "build_defs": verify_build_defs,
    "mcp_servers": verify_mcp_servers,
    "m365_capabilities": verify_m365_capabilities,
    "kusto_access": verify_kusto_access,
    "oncall": verify_oncall,
}


def get_verifier(verifier_id: str):
    return REGISTRY.get(verifier_id)
