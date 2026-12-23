# Copyright (c) Microsoft Corporation. All rights reserved.
"""Human-actionable remediation diagnostics aligned with Release Console actions."""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

ONEAUTH_ACCESS_PACKAGE_URL = (
    "https://myaccess.microsoft.com/@microsoft.onmicrosoft.com#/access-packages/"
    "e9958ef5-ccfa-4041-8622-0f76c0429bc4"
)
ADX_DASHBOARD_URL = (
    "https://dataexplorer.azure.com/dashboards/ab7abd7e-c36f-4ff0-88a7-aaa3ec014bd7"
)
PLAY_CONSOLE_URL = (
    "https://play.google.com/console/u/0/developers/6720847872553662727/"
    "app/4972501392087484764/app-dashboard"
)
ONCALL_URL = "https://aka.ms/androidoncall"
CCOA_URL = "https://prod.change-manager.msidentity.com/ccoa-periods"


# Canonical Console action IDs shared with `board_view.py` and `console/public/releases.js`.
ACTION_META: dict[str, dict[str, str]] = {
    "open_link": {"label": "↗ Open Linked Artifact", "kind": "link"},
    "retry_step": {"label": "↻ Retry Step", "kind": "primary"},
    "preview_write": {"label": "👁 Preview Action Plan", "kind": "primary"},
    "queue_auth_ui_tests": {"label": "🚀 Queue Auth UI Tests (444678)", "kind": "primary"},
    "set_ccd": {"label": "📅 Change CCD", "kind": "primary"},
    "bind_chat": {"label": "🔗 Verify Live Chat & Bind", "kind": "primary"},
    "diagnose_ai": {"label": "🩺 Diagnose with AI", "kind": "ai"},
    "complete_manually": {"label": "✓ Mark Completed Manually", "kind": "override"},
    "skip_step": {"label": "⏭ Skip Step", "kind": "override"},
}


@dataclass(frozen=True)
class RemediationSpec:
    """Structured recovery guidance co-located with steps and filtered by available UI actions."""

    category: str
    system: str
    headline: str
    steps: tuple[str, ...]
    recommended_actions: tuple[str, ...] = ("open_link", "retry_step", "diagnose_ai")
    cli_hint: str = ""
    external_url: str = ""
    external_label: str = ""
    waiting: bool = False


def _is_connector_error(low: str, tool: Optional[str]) -> bool:
    if tool:
        return True
    markers = (
        "required tool/connector",
        "az login",
        "unauthorized",
        "forbidden",
        "access denied",
        "accessdenied",
        "401",
        "403",
        "aadsts",
        "session not found",
        "mcp",
        "playwright",
        "workiq",
        "executable not found",
        "launcher not found",
        "not logged in",
    )
    return any(m in low for m in markers)


def _first_link(links: Sequence[Mapping[str, Any]] | None) -> tuple[str, str]:
    for item in links or ():
        if not isinstance(item, Mapping):
            continue
        url = str(item.get("url") or "").strip()
        if url:
            name = str(item.get("name") or item.get("label") or "").strip()
            return name, url
    return "", ""


def _resolve_actions(
    spec: RemediationSpec,
    *,
    available_actions: Collection[str] | None,
    links: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, str]]:
    link_name, link_url = _first_link(links)
    if not link_url and spec.external_url:
        link_name = spec.external_label or spec.system
        link_url = spec.external_url
    avail = set(available_actions) if available_actions is not None else None
    resolved: list[dict[str, str]] = []
    seen: set[str] = set()
    for action_id in spec.recommended_actions:
        if action_id in seen or action_id not in ACTION_META:
            continue
        if action_id == "open_link":
            if not link_url:
                continue
            if avail is not None and "open_link" not in avail and not spec.external_url:
                continue
            short_name = link_name if link_name and len(link_name) <= 44 else (
                (link_name[:41] + "…") if link_name else "Linked Artifact"
            )
            resolved.append({
                "id": "open_link",
                "label": f"↗ Open {short_name}",
                "kind": "link",
                "url": link_url,
            })
            seen.add(action_id)
            continue
        if avail is not None and action_id not in avail:
            continue
        meta = ACTION_META[action_id]
        resolved.append({
            "id": action_id,
            "label": meta["label"],
            "kind": meta["kind"],
        })
        seen.add(action_id)
    return resolved


def _legacy_how_to_fix(spec: RemediationSpec, clean_reason: str) -> str:
    if spec.cli_hint:
        return spec.cli_hint
    parts = [spec.headline] if spec.headline else []
    if spec.steps:
        parts.append(" ".join(spec.steps))
    return " ".join(p.strip() for p in parts if p and p.strip()) or clean_reason


def step_remediation(
    release_id: str,
    phase_id: str,
    step_id: str,
    reason: str = "",
    *,
    tool: Optional[str] = None,
    available_actions: Collection[str] | None = None,
    links: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """Build structured, Console-aligned recovery guidance + legacy CLI escape hatches."""
    rid = release_id or "<YYYY-MM>"
    low = f"{step_id} {tool or ''} {reason}".lower()
    clean_reason = " ".join((reason or "").split())
    connector_err = _is_connector_error(low, tool)
    spec = _step_module_remediation(
        phase_id, step_id, release_id=rid, reason=clean_reason, connector_err=connector_err
    )
    if spec is None:
        spec = _classify_structured_remediation(
            low, step_id=step_id, tool=tool, reason=clean_reason, release_id=rid
        )
    actions = _resolve_actions(spec, available_actions=available_actions, links=links)
    return {
        "category": spec.category,
        "system": spec.system,
        "headline": spec.headline,
        "steps": list(spec.steps),
        "actions": actions,
        "waiting": bool(spec.waiting),
        "how_to_fix": _legacy_how_to_fix(spec, clean_reason),
        "complete_manually_command": (
            f"complete-manually --release {rid} --phase {phase_id} --step {step_id} "
            "--note \"Completed manually outside Release Orchestrator\""
        ),
        "skip_command": (
            f"skip --release {rid} --phase {phase_id} --step {step_id} "
            "--reason \"Handled outside orchestrator\""
        ),
    }


def _step_module_remediation(
    phase_id: str,
    step_id: str,
    *,
    release_id: str,
    reason: str,
    connector_err: bool,
) -> RemediationSpec | None:
    """Allow step modules to own their remediation spec via `remediation_hint` or `REMEDIATION_KIND`."""
    if not phase_id or not step_id:
        return None
    import steps as steps_pkg
    mod = steps_pkg.get_step(phase_id, step_id)
    if mod is None:
        return None
    hook = getattr(mod, "remediation_hint", None)
    if callable(hook):
        res = hook(release_id, reason, connector_error=connector_err)
        if isinstance(res, RemediationSpec):
            return res
        if isinstance(res, tuple) and len(res) == 2 and res[0]:
            return RemediationSpec(
                category="step_custom",
                system=str(res[0]),
                headline=str(res[1]),
                steps=(),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                cli_hint=str(res[1]),
            )
    if not connector_err:
        kind = getattr(mod, "REMEDIATION_KIND", None)
        if kind == "pipeline_check":
            return RemediationSpec(
                category="pipeline_stage_failed",
                system="Azure Pipelines / Release Verification",
                headline="The monitored Azure DevOps pipeline or stage did not pass.",
                steps=(
                    "Open the linked Azure DevOps build to inspect the failing stage or task.",
                    "Resolve the issue or re-run the failed stage in Azure DevOps.",
                    "Click Retry Step once the build is green (or run AI Diagnosis for root-cause triage).",
                ),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                cli_hint=(
                    f"{reason} Investigate or re-run the pipeline/stage in Azure DevOps and retry "
                    "(`task --retry`), or override with `skip` / `complete-manually`."
                ),
            )
        if kind == "ring_bake":
            low_reason = (reason or "").lower()
            is_anomaly_hold = (
                "active anomaly" in low_reason
                or "auto-completion is held by" in low_reason
                or "anr rate" in low_reason
            )
            return RemediationSpec(
                category="rollout_signal_hold",
                system="Authenticator Rollout Monitoring",
                headline="One or more rollout bake health signals are holding ring advancement.",
                steps=(
                    "Run `/release-monitoring-report` in AI Assistance for a Kusto + App Center + Play Vitals breakdown.",
                    "If this is a genuine regression, halt the rollout in Google Play Console immediately.",
                    (
                        "If confirmed safe, known, or unrelated, click **✓ Mark Completed Manually** below with an audit note to advance."
                        if is_anomaly_hold else
                        "If confirmed safe or mitigated, Auto-Drain will re-check automatically (or click Retry Step)."
                    ),
                ),
                recommended_actions=(
                    ("open_link", "complete_manually", "diagnose_ai")
                    if is_anomaly_hold else
                    ("open_link", "retry_step", "diagnose_ai")
                ),
                external_url=PLAY_CONSOLE_URL,
                external_label="Google Play Console",
                cli_hint=(
                    f"{reason} Run `/release-monitoring-report` for a full Kusto + App Center "
                    f"deep-dive. If this is a real release regression, halt the rollout immediately in "
                    f"Google Play Console ({PLAY_CONSOLE_URL}) before notifying the team; if confirmed "
                    "safe/unrelated, resolve or mitigate the blocking signal and `release-drainer` will "
                    "re-check automatically (or override with `complete-manually`)."
                ),
            )
    return None


def readiness_remediation(release_id: str, item_id: str, reason: str = "") -> dict:
    """Build structured recovery guidance + legacy CLI escape hatches for a readiness item."""
    rid = release_id or "<YYYY-MM>"
    low = f"{item_id} {reason}".lower()
    clean_reason = " ".join((reason or "").split())
    spec = _classify_structured_remediation(
        low, step_id=item_id, tool=None, reason=clean_reason, release_id=rid
    )
    return {
        "category": spec.category,
        "system": spec.system,
        "headline": spec.headline,
        "steps": list(spec.steps),
        "actions": _resolve_actions(spec, available_actions=None, links=None),
        "how_to_fix": _legacy_how_to_fix(spec, clean_reason),
        "complete_manually_command": (
            f"complete-readiness-manually --release {rid} --item {item_id} "
            "--note \"Verified manually\""
        ),
        "skip_command": (
            f"skip-readiness --release {rid} --item {item_id} "
            "--reason \"Waived by release owner\""
        ),
    }


def _classify_structured_remediation(
    low: str,
    *,
    step_id: str = "",
    tool: Optional[str] = None,
    reason: str = "",
    release_id: str = "<YYYY-MM>",
) -> RemediationSpec:
    clean_reason = " ".join((reason or "").split())
    connector_err = _is_connector_error(low, tool)

    # 1. Verified Phase 0–3 domain / policy / check findings (connector succeeded, check found a blocker)
    if not connector_err:
        if step_id == "lockdown" or ("ccoa" in low and "overlap" in low):
            return RemediationSpec(
                category="policy_hold",
                system=f"CCOA Change-Freeze / Lockdown Schedule ({CCOA_URL})",
                headline="Your planned release window overlaps a CCOA change-freeze period.",
                steps=(
                    "Open the CCOA schedule to confirm the exact freeze dates and scope.",
                    "Click Change CCD to shift the release outside the freeze window and re-check.",
                    "If rollout dates avoid the freeze (or you have an approved exception), click **✓ Mark Completed Manually** or waive via Skip below.",
                ),
                recommended_actions=("open_link", "set_ccd", "complete_manually", "diagnose_ai"),
                external_url=CCOA_URL,
                external_label="CCOA Schedule",
                cli_hint=(
                    f"{clean_reason} Action required: inspect the CCOA schedule ({CCOA_URL}) first — "
                    f"either shift CCD outside the freeze with "
                    f"`set-ccd --release {release_id} --date <YYYY-MM-DD> --reason \"Shift past CCOA lockdown\"` "
                    "and re-run, confirm your rollout dates avoid shipping during the freeze (`complete-manually`), "
                    "or waive (`skip`) ONLY if you have an approved CCOA lockdown exception."
                ),
            )
        if step_id == "cg":
            return RemediationSpec(
                category="security_hold",
                system="Component Governance (Security Alerts)",
                headline="Open High/Critical Component Governance alerts need resolution before release.",
                steps=(
                    "Open the linked Component Governance alerts in Azure DevOps.",
                    "Remediate or dismiss the blocking alerts, then click Retry Step.",
                    "Only waive via Skip Step if an approved security exception is on file.",
                ),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                cli_hint=(
                    f"{clean_reason} Remediate or dismiss High/Critical alerts in Azure DevOps and retry, "
                    "or waive with `skip` if approved."
                ),
            )
        if step_id == "telemetry_verify":
            return RemediationSpec(
                category="telemetry_check",
                system="Release Telemetry Verification (ADX)",
                headline="Expected RC telemetry rows were not found yet in Kusto.",
                steps=(
                    "Open the ADX Release Dashboard to check whether RC telemetry has ingested.",
                    "Wait for ingestion or confirm the RC build ran against the expected flight provider, then click Retry Step.",
                    "Use AI Assistance (`/kusto-analyst`) if ingestion still appears empty.",
                ),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                external_url=ADX_DASHBOARD_URL,
                external_label="ADX Release Dashboard",
                cli_hint=(
                    f"{clean_reason} Verify telemetry ingestion for the current RC build and re-run, "
                    "or waive with `skip` if approved."
                ),
            )
        if step_id == "localization_pr":
            return RemediationSpec(
                category="prs_unmerged",
                system="Azure DevOps — Localization Pull Request (OneLoc)",
                headline="The OneLoc localization PR is still open and must be merged.",
                steps=(
                    "Open the linked Localization PR in Azure DevOps.",
                    "Review, approve, and complete the merge.",
                    "Click Retry Step (or let Auto-Drain detect the merge automatically).",
                ),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                cli_hint=(
                    f"{clean_reason} Open the linked Localization PR in Azure DevOps, review and merge it, "
                    f"then click 'Fixed — retry' (`task --release {release_id} --phase ccd --step localization_pr --retry`) "
                    "— or override with `complete-manually` / `skip`."
                ),
            )
        if step_id == "activate_chat":
            return RemediationSpec(
                category="meeting_chat_hidden",
                system="Microsoft Teams — Bug Bash Meeting Chat",
                headline="The Bug Bash meeting chat has not been initialized in Teams yet.",
                steps=(
                    "Open the Bug Bash event in Teams Calendar and click Chat (send a quick hello so Teams unhides the thread).",
                    "Click Verify Live Chat & Bind below to bind the meeting chat ID via MCP.",
                    "If MCP cannot see the thread, copy the Teams chat link and use the manual paste fallback below.",
                ),
                recommended_actions=("bind_chat", "diagnose_ai"),
                cli_hint=(
                    f"{clean_reason} Manual fallback (no Playwright needed): 1) Open the Bug Bash invite in "
                    "Outlook/Teams Calendar and click 'Chat with participants' (send a quick message if needed "
                    "to create the thread). 2) Click '...' -> 'Copy link' on the chat/message. 3) Record that "
                    f"Teams link with Release Orchestrator (`record-bugbash-chat --release {release_id} --chat-link <url>`) "
                    "to store the `19:meeting_...@thread.v2` chat ID for `bugbash_updates`."
                ),
            )
        if step_id == "auth_ecs_ui":
            return RemediationSpec(
                category="pipeline_stage_failed",
                system="Authenticator UI Tests (Pipeline 444678)",
                headline="Authenticator Firebase UI tests failed or did not complete cleanly.",
                steps=(
                    "Open the linked Pipeline 444678 run to check whether failures are FTL flake or a real regression.",
                    "Click Queue Auth UI Tests (444678) to run a fresh test pass pinned to your RC APK, or click Retry Step after retrying in ADO.",
                    "Click Diagnose with AI for clustered failure triage.",
                ),
                recommended_actions=("open_link", "queue_auth_ui_tests", "retry_step", "diagnose_ai"),
                cli_hint=(
                    f"{clean_reason} Investigate or re-run Pipeline 444678 in Azure DevOps and retry "
                    "(`task --retry`), or override with `skip` / `complete-manually`."
                ),
            )
        if step_id in (
            "bake_beta", "bake_prod_5", "bake_prod_25", "bake_prod_50", "bake_prod_100",
        ):
            is_anomaly_hold = (
                "active anomaly" in low
                or "auto-completion is held by" in low
                or "anr rate" in low
            )
            return RemediationSpec(
                category="rollout_signal_hold",
                system="Authenticator Rollout Monitoring",
                headline="Rollout bake health checks are holding promotion to the next ring.",
                steps=(
                    "Run `/release-monitoring-report` in AI Assistance for full Kusto + App Center + Play Vitals analysis.",
                    "If a regression is confirmed, halt the rollout immediately in Google Play Console.",
                    (
                        "If confirmed safe, known, or unrelated, click **✓ Mark Completed Manually** below with an audit note to advance."
                        if is_anomaly_hold else
                        "Once cleared or mitigated, click Retry Step (or let Auto-Drain re-verify)."
                    ),
                ),
                recommended_actions=(
                    ("open_link", "complete_manually", "diagnose_ai")
                    if is_anomaly_hold else
                    ("open_link", "retry_step", "diagnose_ai")
                ),
                external_url=PLAY_CONSOLE_URL,
                external_label="Google Play Console",
                cli_hint=(
                    f"{clean_reason} Run `/release-monitoring-report` for a full Kusto + App Center "
                    f"deep-dive. If this is a real release regression, halt the rollout immediately in "
                    f"Google Play Console ({PLAY_CONSOLE_URL}) before notifying the team; if confirmed "
                    "safe/unrelated, resolve or mitigate the blocking signal and `release-drainer` will "
                    "re-check automatically (or override with `complete-manually`)."
                ),
            )
        if step_id in (
            "localization", "cron", "checker_fired", "orchestrator_health", "mrwp_ecs", "mrwp_local",
            "auth_ecs", "identify_auth_build", "verify_alpha_uploaded",
        ):
            return RemediationSpec(
                category="pipeline_stage_failed",
                system="Azure Pipelines / Release Verification",
                headline="The monitored Azure DevOps pipeline or stage reported a failure.",
                steps=(
                    "Open the linked Azure DevOps build to inspect the failed stage or job logs.",
                    "Fix the underlying issue or retry the failed stage in Azure DevOps.",
                    "Click Retry Step to re-verify once the run completes (or run Diagnose with AI).",
                ),
                recommended_actions=("open_link", "retry_step", "diagnose_ai"),
                cli_hint=(
                    f"{clean_reason} Investigate or re-run the pipeline/stage in Azure DevOps and retry "
                    "(`task --retry`), or override with `skip` / `complete-manually`."
                ),
            )

    # 2. Cross-cutting external permission / tool / connector failures
    if step_id == "activate_chat":
        return RemediationSpec(
            category="connector_auth",
            system="Microsoft Teams — Bug Bash Meeting Chat",
            headline="Could not access the Bug Bash meeting chat via Teams MCP.",
            steps=(
                "Open the Bug Bash event in Teams Calendar and click Chat so the thread is visible.",
                "Click Verify Live Chat & Bind below, or paste the copied Teams chat link into the manual fallback.",
            ),
            recommended_actions=("bind_chat", "diagnose_ai"),
            cli_hint=(
                "Manual fallback (no Playwright needed): 1) Open the Bug Bash invite in Outlook/Teams Calendar "
                "and click 'Chat with participants' (send a quick message if needed so Teams creates the thread). "
                "2) Click '...' -> 'Copy link' on the chat/message. 3) Record that Teams URL with Release Orchestrator "
                f"(`record-bugbash-chat --release {release_id} --chat-link <url>`) to bind the meeting chat ID."
            ),
        )
    if step_id == "oneauth_access" or "tf401027" in low or "createbranch" in low:
        return RemediationSpec(
            category="connector_auth",
            system="Azure DevOps — OneAuth Git Repository",
            headline="Your account lacks write permission on the OneAuth Azure DevOps repository.",
            steps=(
                "Open MyAccess and request the OneAuth R/W access package.",
                "Once approved, confirm `az account show` uses your corporate identity and click Retry Step.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
            external_url=ONEAUTH_ACCESS_PACKAGE_URL,
            external_label="MyAccess (OneAuth R/W)",
            cli_hint=(
                f"Request OneAuth R/W access in MyAccess ({ONEAUTH_ACCESS_PACKAGE_URL}), "
                "verify `az account show`, then retry — or mark completed manually / skip."
            ),
        )
    if step_id == "build_access" or ("ado" in low and "build" in low) or "az login" in low or tool == "az":
        return RemediationSpec(
            category="connector_auth",
            system="Azure DevOps / Azure CLI (`az`)",
            headline="Azure CLI authentication or the `azure-devops` extension is unavailable.",
            steps=(
                "Run `az login` in a terminal with your Microsoft corporate account (and ensure MSFT VPN is connected if needed).",
                "Verify `az extension show --name azure-devops`, then click Retry Step.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint=(
                "Run `az login` in a terminal with your Microsoft corporate account, verify "
                "`az extension show --name azure-devops`, then retry."
            ),
        )
    if step_id in ("adx_access", "telemetry_verify") or "kusto" in low or "adx" in low or tool == "kusto":
        return RemediationSpec(
            category="connector_auth",
            system="Azure Data Explorer (Kusto)",
            headline="Could not authenticate or query Azure Data Explorer via Kusto MCP.",
            steps=(
                "Open the ADX Release Dashboard to confirm your account has read access.",
                "Confirm `agency.exe mcp kusto` is signed in, then click Retry Step.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
            external_url=ADX_DASHBOARD_URL,
            external_label="ADX Release Dashboard",
            cli_hint=(
                f"Verify access to the ADX release dashboard ({ADX_DASHBOARD_URL}) and ensure "
                "`agency.exe mcp kusto` is signed in and reachable, then retry."
            ),
        )
    if step_id == "oncall_now" or "icm" in low or tool == "icm":
        return RemediationSpec(
            category="connector_auth",
            system="IcM On-Call Schedule (`icm` MCP)",
            headline="Could not reach the IcM MCP connector to check on-call or active incidents.",
            steps=(
                "Verify `agency.exe mcp icm` is signed in (or check the Android on-call portal directly).",
                "Click Retry Step once IcM MCP is reachable.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
            external_url=ONCALL_URL,
            external_label="Android On-Call Portal",
            cli_hint=(
                f"Check the Android on-call schedule ({ONCALL_URL}) and verify `agency.exe mcp icm` "
                "is signed in and reachable, then retry."
            ),
        )
    if tool == "agency_mcp" or "agency mcp" in low or "agency cli" in low:
        return RemediationSpec(
            category="connector_auth",
            system="Agency CLI MCP",
            headline="Agency MCP server could not be reached or needs sign-in.",
            steps=(
                "Verify `agency.exe --version` works and Entra WAM SSO is active.",
                "Click Retry Step once Agency MCP responds.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint=(
                "Verify `%APPDATA%\\agency\\CurrentVersion\\agency.exe --version` works and Entra WAM SSO is signed in, then retry."
            ),
        )
    if tool == "microsoft_teams" or "microsoft_teams" in low or "session not found" in low:
        return RemediationSpec(
            category="connector_auth",
            system="Microsoft Teams MCP Connector",
            headline="Teams MCP connector returned an authentication or session error.",
            steps=(
                "Confirm `agency.exe mcp teams` is signed in via Entra WAM SSO.",
                "Click Retry Step once signed in.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint="Verify `agency.exe mcp teams` is reachable and signed in via Entra WAM SSO, then retry.",
        )
    if tool == "workiq" or "workiq" in low or "m365" in low:
        return RemediationSpec(
            category="connector_auth",
            system="Microsoft 365 / WorkIQ Connector",
            headline="WorkIQ / M365 MCP connector could not authenticate.",
            steps=(
                "Confirm `agency.exe mcp workiq` / `mail` is signed in via Entra WAM SSO.",
                "Click Retry Step once signed in.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint="Ensure `agency.exe mcp workiq` / `mail` is signed in via Entra WAM SSO, then retry.",
        )
    if tool == "playwright" or "playwright" in low or (connector_err and step_id == "lockdown"):
        return RemediationSpec(
            category="connector_auth",
            system="Playwright Browser Connector (Edge SSO)",
            headline="Browser automation connector failed to connect.",
            steps=(
                "Verify Edge SSO / Playwright connector availability, or inspect the target page directly in Edge.",
                "Click Retry Step once available, or record the verified result via Manual Override.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint=(
                "Ensure Playwright browser tools are enabled in your AI host "
                "(or inspect the target page manually in Edge and record the result)."
            ),
        )
    if tool == "gh" or "github" in low:
        return RemediationSpec(
            category="connector_auth",
            system="GitHub CLI (`gh`)",
            headline="GitHub CLI is not authenticated or lacks SSO authorization.",
            steps=(
                "Run `gh auth status` / `gh auth login` and authorize SSO for the `AzureAD` org (and `msft.ghe.com` for Broker).",
                "Click Retry Step once authenticated.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
            cli_hint=(
                "Run `gh auth status` / `gh auth login` in a terminal and ensure SSO is "
                "authorized for the `AzureAD` organization, then retry."
            ),
        )
    if "play_console" in low or "vitals" in low:
        return RemediationSpec(
            category="connector_auth",
            system="Google Play Console / Key Vault",
            headline="Could not reach the Google Play Console API (or Key Vault signing failed).",
            steps=(
                "Confirm MSFT VPN is connected (`mobilebuildvault` is network-restricted) and `az login` is active.",
                "Click Retry Step once connected, or check Google Play Console directly.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
            external_url=PLAY_CONSOLE_URL,
            external_label="Google Play Console",
            cli_hint=(
                f"Sign in to Google Play Console ({PLAY_CONSOLE_URL}) with your authorized "
                "Google account, or request Play Console access from the Android release team."
            ),
        )
    if connector_err:
        return RemediationSpec(
            category="connector_auth",
            system=f"External Connector ({tool or step_id or 'step'})",
            headline="An external tool or authentication error prevented this step from running.",
            steps=(
                "Review the exact error message in Latest Activity below and refresh sign-in / VPN.",
                "Click Retry Step once access is restored, or use Diagnose with AI.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
            cli_hint=(
                "Resolve the external access or connector issue shown in the error details and retry, "
                "or use `complete-manually` / `skip` to proceed manually."
            ),
        )
    return RemediationSpec(
        category="domain_blocker",
        system=f"Step Blocker ({step_id or 'step'})",
        headline="This step hit a blocker that requires review before continuing.",
        steps=(
            "Review the exact blocker details and links in Latest Activity below.",
            "Resolve the underlying issue (or run Diagnose with AI to inspect live state), then click Retry Step.",
            "If handled outside the Console, use Advanced: Manual Override / Skip below.",
        ),
        recommended_actions=("open_link", "preview_write", "retry_step", "diagnose_ai"),
        cli_hint=(
            f"{clean_reason} Resolve the blocker shown in the error details and retry, "
            "or use `complete-manually` / `skip` to proceed manually."
            if clean_reason else
            "Resolve the blocker shown in the error details and retry, "
            "or use `complete-manually` / `skip` to proceed manually."
        ),
    )
