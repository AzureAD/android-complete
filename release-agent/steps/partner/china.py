# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.china` — stage signed Authenticator APKs locally & send China store drop email to CodeNGo."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import MISSING, StepContext
from steps.lib import templating as T
from tools.coordinates import coords

ID = "china"
KIND = "approval_write"
NAME = "China publish flow (stage APKs & email CodeNGo)"
REQUIRED_TOOLS = ("az", "workiq")
WRITE_COMMAND = "send-china-store-email"


@dataclass(frozen=True)
class BuildParameters:
    share_url: str | None = None


PARAMETERS = {"build": BuildParameters}


def resolve_china_email_targets(
    *,
    owner_email: str | None,
    config_path: str | None = None,
    profile: str | None = None,
) -> tuple[list[str], list[str], str, list[str], list[str]]:
    """Return `(to, cc, subject_prefix, prod_to, prod_cc)` respecting `config/environment.yaml`."""
    from orchestrator import environment as env

    raw = env.load_raw_environment(config_path)
    prod_emails = ((raw.get("profiles") or {}).get("prod") or {}).get("emails") or {}
    prod_to = list(prod_emails.get("china_partners") or [
        "jason@codengo.com", "ray@codengo.com", "jt@codengo.com",
    ])
    prod_cc = list(prod_emails.get("china_partners_cc") or ["msidappeng@microsoft.com"])

    prof_name, prof = env.load_profile(config_path, profile)
    emails_cfg = prof.get("emails") or {}
    prefix = str(emails_cfg.get("subject_prefix") or "")
    if prefix and not prefix.endswith(" "):
        prefix += " "

    if prof_name != "prod":
        raw_to = emails_cfg.get("china_partners") or ["@owner"]
        raw_cc = emails_cfg.get("china_partners_cc") or []
        to_list = env.normalize_email_list(raw_to, owner_email=owner_email)
        cc_list = env.normalize_email_list(raw_cc, owner_email=owner_email)
    else:
        to_list = env.normalize_email_list(prod_to, owner_email=owner_email)
        cc_list = env.normalize_email_list(prod_cc, owner_email=owner_email)
    return to_list, cc_list, prefix, prod_to, prod_cc


def compose_china_email(
    *,
    month_year: str,
    app_version: str,
    share_url: str,
    apks: list[dict[str, Any]],
    owner_name: str | None,
    subject_prefix: str = "",
    release_kind: str = "monthly",
) -> tuple[str, str]:
    """Return `(subject, html_body)` for the CodeNGo China stores publishing email."""
    kind_label = "Hotfix Release" if release_kind == "hotfix" else "Release"
    subject = f"{subject_prefix}Microsoft Authenticator publish to Chinese Stores - {month_year} {kind_label} ({app_version})"
    apk_rows = "".join(
        "<tr>"
        f"<td style=\"padding:6px 10px;border:1px solid #d0d5dd;font-family:Consolas,monospace;font-size:12px;\">{T.esc(a['name'])}</td>"
        f"<td style=\"padding:6px 10px;border:1px solid #d0d5dd;text-align:right;\">{a.get('size_mb', '—')} MB</td>"
        f"<td style=\"padding:6px 10px;border:1px solid #d0d5dd;font-family:Consolas,monospace;font-size:11px;\">{T.esc(a.get('sha256', '')[:16])}…</td>"
        "</tr>"
        for a in (apks or ())
    )
    apk_table = (
        '<table role="presentation" cellpadding="0" cellspacing="0" '
        'style="border-collapse:collapse;margin:12px 0;font-size:13px;">'
        '<tr style="background:#f2f4f7;">'
        '<th align="left" style="padding:6px 10px;border:1px solid #d0d5dd;">Signed APK</th>'
        '<th align="right" style="padding:6px 10px;border:1px solid #d0d5dd;">Size</th>'
        '<th align="left" style="padding:6px 10px;border:1px solid #d0d5dd;">SHA-256 (prefix)</th></tr>'
        f"{apk_rows}</table>"
        if apk_rows else ""
    )
    sign_off = T.esc(owner_name or "Microsoft Authenticator Release Team")
    html = (
        '<div style="font-family:Segoe UI,-apple-system,Arial,sans-serif;font-size:14px;color:#101828;line-height:1.5;">'
        "<p>Hello colleagues,</p>"
        f"<p>Here is the download link for the latest <b>Microsoft Authenticator Android</b> release "
        f"(<code>{T.esc(app_version)}</code> — {T.esc(month_year)} {kind_label}):</p>"
        f'<p><a href="{T.esc(share_url)}" style="font-weight:700;color:#175cd3;">{T.esc(share_url)}</a></p>'
        f"{apk_table}"
        "<p><b>APK selection note:</b> Use <code>app-production-universal-release-signed.apk</code> for stores "
        "requiring a single universal APK, or all 4 architecture-specific APKs where multi-ABI uploads are supported.</p>"
        "<p>Please publish this release to the Chinese Android app stores and reply with the latest publishing status across stores.</p>"
        f"<p>Thank you,<br>{sign_off}</p>"
        "</div>"
    )
    return subject, html


def build(context: StepContext[BuildParameters]):
    final_auth = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    build_id = str(final_auth.get("authenticator_build_id") or "").strip()
    app_ver = str(final_auth.get("authenticator_version") or "").strip()
    if not build_id or not app_ver:
        return Blocked(
            "china: missing final Authenticator build/version in `pipeline_runs.final_auth` — "
            "complete Phase 5 (`rollout_start.identify_auth_build`) first."
        )

    raw_url = getattr(context.parameters, "share_url", None)
    if not raw_url:
        inj = context.input("share_url", MISSING)
        raw_url = None if inj is MISSING else str(inj)
    share_url = str(raw_url or "").strip()
    if share_url and not share_url.lower().startswith("https://"):
        return Blocked("china: `share_url` must be an `https://` OneDrive / download sharing link.")

    url_arg = f' --share-url "{share_url}"' if share_url else ""
    return NeedsSkill(
        tool="run_command",
        payload={
            "command": f"python -m orchestrator.cli send-china-store-email --release {context.release.release_id}{url_arg}",
            "plan": {
                "build_id": build_id,
                "app_version": app_ver,
                "share_url": share_url or None,
                "onedrive_url": coords.link("china_onedrive"),
            },
        },
        record_as=ID,
        summary=(
            f"Preview & send China store email for {app_ver} to CodeNGo"
            if share_url
            else f"Stage signed APKs from build #{build_id} ({app_ver}) for China OneDrive upload"
        ),
        outbound=bool(share_url),
    )


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    return RemediationSpec(
        category="domain_blocker",
        system="China Store Drop & CodeNGo Email",
        headline="China store drop needs a valid HTTPS sharing link or `az login`.",
        steps=(
            "Click **Preview** (leaving `share_url` blank) to auto-download & verify the 5 signed APKs locally.",
            "Upload the staged folder to OneDrive (`authapp@outlook.com` → `My files > APK Drops`), create an 'Anyone can view' link, paste it into `share_url`, then click **Preview** → **Approve & Execute**.",
        ),
        recommended_actions=("open_link", "preview_write"),
    )


_CHINA_ONEDRIVE_URL = coords.link("china_onedrive")
_JIT_PORTAL_URL = "https://aka.ms/jitaccess"
_AZURE_PORTAL_URL = "https://portal.azure.com"
_KV_ACCESS_GUIDE_URL = (
    "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/"
    "auth-client/authn-sdk-msal-android/android-auth-libraries/how-tos/how-to-access-secrets-in-keyvault"
)
_CHINA_PWD_KV_URL = (
    "https://ms.portal.azure.com/#@MSAzureCloud.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://androidauthenticator-kv.vault.azure.net/secrets/ChinaMarketOutlookPassword"
)
_CHINA_2FA_KV_URL = (
    "https://ms.portal.azure.com/#@microsoft.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://authenticatorkeyvault.vault.azure.net/secrets/authapp-at-outlook-dot-com-2farecovery/"
    "c70e6319ffd145819fdaad4b96c5f2c4"
)
_AUTH_BUILD_URL = "https://msazure.visualstudio.com/One/_build?definitionId=355246"

KNOWLEDGE = {
    "summary": "Stage signed APKs locally, upload to OneDrive, and email CodeNGo.",
    "what": (
        "Delivers the 5 signed Microsoft Authenticator APKs to CodeNGo for Chinese Android app stores. "
        "Release Console downloads/verifies the APKs and sends the partner email; you only upload the "
        "staged folder to OneDrive and paste the view-only link.\n"
    ),
    "who": "Release Owner (Get credentials on SAW → Stage & upload to OneDrive → Approve & Execute).\n",
    "where": [
        f"Artifacts: `~/android-release-drops/<date>_Microsoft_Authenticator_<version>/` (auto-staged from [AndroidBuild-1ES #355246]({_AUTH_BUILD_URL}))",
        "CodeNGo Email (Prod): `jason@codengo.com`, `ray@codengo.com`, `jt@codengo.com` (CC `msidappeng@microsoft.com`)",
    ],
    "how": (
        "**Part 1 — Get Credentials (`authapp@outlook.com`)**\n"
        f"1. On your **SAW** with your **AME account**, request JIT at [aka.ms/jitaccess]({_JIT_PORTAL_URL}) "
        f"([Key Vault Access Guide]({_KV_ACCESS_GUIDE_URL})): `WorkItem Source` = **Other**, "
        "`ResourceType` = **Azure Key Vault (Preview)**, `Subscription Id` = `41eefecb-9a82-4da0-a696-ac270dafb467`, "
        "`Vault Name` = **`AndroidAuthenticator-KV`**, `Permissions` = **Control Plane + Secret / Select All** → "
        "**Validate & Add Resource** → **Submit** → get peer approval.\n"
        f"2. Sign in to [Azure Portal]({_AZURE_PORTAL_URL}) with your **AME account**, open **`AndroidAuthenticator-KV`**, "
        f"and copy secret [**`ChinaMarketOutlookPassword`**]({_CHINA_PWD_KV_URL}).\n"
        f"3. *(If prompted for 2FA)*: use `authapp@microsoft.com` or copy the recovery code from corp Key Vault "
        f"[**`authenticatorkeyvault` / `authapp-at-outlook-dot-com-2farecovery`**]({_CHINA_2FA_KV_URL}).\n\n"
        "**Part 2 — Stage APKs, Upload & Email CodeNGo**\n"
        "1. Leave `share_url` blank and click **👁 Preview Action Plan** — downloads & SHA-256-verifies all 5 signed APKs locally.\n"
        f"2. Sign in to [China OneDrive (`My files > APK Drops`)]({_CHINA_ONEDRIVE_URL}) as **`authapp@outlook.com`** "
        "(delete older dated folders first if storage is full).\n"
        "3. Upload the staged folder, click **Share** → **Anyone with the link can ONLY VIEW**, and copy the URL.\n"
        "4. Paste the URL into `share_url`, click **👁 Preview Action Plan**, then click **🚀 Approve & Execute**.\n"
    ),
    "links": [
        {"name": "JIT Access (aka.ms/jitaccess)", "url": _JIT_PORTAL_URL},
        {"name": "How to Access AndroidAuthenticator-KV", "url": _KV_ACCESS_GUIDE_URL},
        {"name": "Password Secret (ChinaMarketOutlookPassword)", "url": _CHINA_PWD_KV_URL},
        {"name": "2FA Recovery Secret (authenticatorkeyvault)", "url": _CHINA_2FA_KV_URL},
        {"name": "China OneDrive (APK Drops)", "url": _CHINA_ONEDRIVE_URL},
        {"name": "AndroidBuild-1ES (355246)", "url": _AUTH_BUILD_URL},
    ],
    "faqs": [
        {
            "q": "Which APK should CodeNGo publish if they ask?",
            "a": "Use `app-production-universal-release-signed.apk` for single-APK stores, or all 4 ABI builds (`arm64-v8a`, `armeabi-v7a`, `x86`, `x86_64`) where multi-ABI uploads are supported.",
        },
    ],
}
