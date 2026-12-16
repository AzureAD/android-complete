# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.samsung` — owner attestation for uploading the signed `arm64-v8a` APK to Samsung Galaxy Store."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext
from tools.coordinates import coords

ID = "samsung"
KIND = "human_attest"
NAME = "Samsung portal upload (`arm64-v8a`)"
REQUIRED_TOOLS = ()

_SAMSUNG_PORTAL = coords.link("samsung_seller_portal")
_AUTH_BUILD_URL = "https://msazure.visualstudio.com/One/_build?definitionId=355246"
_SAMSUNG_PWD_KV = (
    "https://ms.portal.azure.com/#@MSAzureCloud.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://androidauthenticator-kv.vault.azure.net/secrets/samgrauthenticator/b32a1189f6904468aa62d293a65762b7"
)
_SAMSUNG_2FA_KV = (
    "https://ms.portal.azure.com/?l=en.en-us#@MSAzureCloud.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://androidauthenticator-kv.vault.azure.net/secrets/samgrauthenticator2fa/82447e33e84d4e87be725ae8fd5e0d93"
)
_AME_JIT_URL = (
    "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/"
    "auth-client/microsoft-authenticator/microsoft-authenticator/common/ame-subscription,-key-vault-and-secrets"
)


def build(context: StepContext):
    final_auth = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    app_ver = str(final_auth.get("authenticator_version") or "this release").strip()
    return NeedsHuman(
        prompt=(
            f"Upload `app-production-arm64-v8a-release-signed.apk` ({app_ver}) to Samsung Galaxy Store "
            f"({_SAMSUNG_PORTAL} as SAMGRAuthenticator@microsoft.com under 'Microsoft Corporation') "
            "and confirm status is 'Ready for Review'."
        ),
        attest=True,
    )


KNOWLEDGE = {
    "summary": "Upload the signed `arm64-v8a` Authenticator APK to Samsung Galaxy Store.",
    "what": (
        "Manual upload to Samsung Galaxy Store (64-bit ARM only). Reuses the signed `arm64-v8a` APK "
        "already staged by `partner.china` from `AndroidBuild-1ES` (`355246`).\n"
    ),
    "who": "Release Owner — upload in Samsung Seller Portal, submit for review, then click **Mark Complete**.\n",
    "where": [
        f"APK (64-bit only): `app-production-arm64-v8a-release-signed.apk` in `~/android-release-drops/<date>_Microsoft_Authenticator_<version>/` (or download `MicrosoftAuthenticatorAndroid` from [AndroidBuild-1ES #355246]({_AUTH_BUILD_URL}))",
    ],
    "how": (
        f"1. Sign in at [Samsung Seller Portal]({_SAMSUNG_PORTAL}) as **`SAMGRAuthenticator@microsoft.com`**: "
        f"get the [Password (`AndroidAuthenticator-KV` / `samgrauthenticator`)]({_SAMSUNG_PWD_KV}) and "
        f"[2FA TOTP Seed (`samgrauthenticator2fa`)]({_SAMSUNG_2FA_KV}) *(add as a 3rd-party account in Authenticator app)* "
        f"via [AME Key Vault JIT instructions]({_AME_JIT_URL}) *(request **`AndroidAuthenticator-KV`**, not the iOS vault)*. "
        "Switch the top-right org to **Microsoft Corporation**.\n"
        "2. Open **Applications → Authenticator → For Sale → Update** (red button, top right).\n"
        "3. Go to **Binary → Modify (pencil) → Binary Upload**, upload **`app-production-arm64-v8a-release-signed.apk` ONLY**, and click **Save**.\n"
        "4. Open **Publication** and click **Save**.\n"
        "5. Check **Data Safety** (if empty: Collect user data = **Yes** → select **Location** & **App info and performance** only; Share data = **No**; Server location = **USA**).\n"
        "6. Click red **Submit** — confirm status changes to **Ready for Review**, then click **Mark Complete** in Release Console.\n"
    ),
    "links": [
        {"name": "Samsung Galaxy Store Seller Portal", "url": _SAMSUNG_PORTAL},
        {"name": "Password Secret (AndroidAuthenticator-KV / samgrauthenticator)", "url": _SAMSUNG_PWD_KV},
        {"name": "2FA Seed Secret (AndroidAuthenticator-KV / samgrauthenticator2fa)", "url": _SAMSUNG_2FA_KV},
        {"name": "AME Key Vault JIT Instructions", "url": _AME_JIT_URL},
        {"name": "AndroidBuild-1ES (355246)", "url": _AUTH_BUILD_URL},
    ],
    "faqs": [
        {
            "q": "Update fails because an application is already in `Updating` status?",
            "a": "Delete the old unsubmitted `Updating` draft first (it has not been submitted so it is safe to delete), then start a fresh **Update**.",
        },
        {
            "q": "Portal warns about architecture overlap when uploading `arm64-v8a`?",
            "a": "Expected when replacing older multi-ABI listings — safe to proceed as long as the 64-bit `arm64-v8a` APK has a higher `versionCode`. Never upload `armeabi-v7a` (Samsung is 64-bit only).",
        },
    ],
}
