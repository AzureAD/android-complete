# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.approvals` — owner attestation confirming Samsung & China store approvals are live."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext
from tools.coordinates import coords

ID = "approvals"
KIND = "human_attest"
NAME = "Confirm China & Samsung store approvals"
REQUIRED_TOOLS = ()

_SAMSUNG_PORTAL = coords.link("samsung_seller_portal")
_NGMS_FEED = coords.link("aosp_management_feed")
_SAMSUNG_PWD_KV = (
    "https://ms.portal.azure.com/#@MSAzureCloud.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://androidauthenticator-kv.vault.azure.net/secrets/samgrauthenticator/b32a1189f6904468aa62d293a65762b7"
)
_SAMSUNG_2FA_KV = (
    "https://ms.portal.azure.com/?l=en.en-us#@MSAzureCloud.onmicrosoft.com/asset/Microsoft_Azure_KeyVault/Secret/"
    "https://androidauthenticator-kv.vault.azure.net/secrets/samgrauthenticator2fa/82447e33e84d4e87be725ae8fd5e0d93"
)
_JIT_PORTAL_URL = "https://aka.ms/jitaccess"
_KV_ACCESS_GUIDE_URL = (
    "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/"
    "auth-client/authn-sdk-msal-android/android-auth-libraries/how-tos/how-to-access-secrets-in-keyvault"
)


def build(context: StepContext):
    final_auth = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    app_ver = str(final_auth.get("authenticator_version") or "this release").strip()
    return NeedsHuman(
        prompt=(
            f"Confirm third-party partner store approvals are live for Authenticator {app_ver}:\n"
            f"  • Samsung Seller Portal ({_SAMSUNG_PORTAL}): status is 'For Sale'\n"
            "  • China stores (CodeNGo email reply): publishing confirmed\n"
            "Once confirmed, I will automatically send the closing partner email (`partner.final_notice`)."
        ),
        attest=True,
    )


KNOWLEDGE = {
    "summary": "Attest that China and Samsung partner store approvals are live (unlocks automated closing email).",
    "what": (
        "Owner attestation after `china`, `samsung`, `ngms`, and `teams_dev` finish. Confirming approvals "
        "automatically triggers `partner.final_notice` to email `MAuthenticatorRel@microsoft.com` "
        "(CC `windevxeng@microsoft.com`).\n"
    ),
    "who": "Release Owner — verify Samsung & China approvals are live, then click **Mark Complete**.\n",
    "how": (
        f"1. Sign in to [Samsung Seller Portal]({_SAMSUNG_PORTAL}) as **`SAMGRAuthenticator@microsoft.com`** "
        f"([JIT Portal]({_JIT_PORTAL_URL}) · [Key Vault Guide]({_KV_ACCESS_GUIDE_URL}) · [Password]({_SAMSUNG_PWD_KV}) · [2FA Seed]({_SAMSUNG_2FA_KV})) "
        "and confirm Authenticator status is **For Sale**.\n"
        "2. Confirm CodeNGo replied with China store publishing confirmation (`jason@codengo.com` / `ray@codengo.com` / `jt@codengo.com`).\n"
        "3. Click **Mark Complete** — Release Console automatically sends the closing partner email via `partner.final_notice`.\n"
    ),
    "links": [
        {"name": "Samsung Galaxy Store Seller Portal", "url": _SAMSUNG_PORTAL},
        {"name": "JIT Access (aka.ms/jitaccess)", "url": _JIT_PORTAL_URL},
        {"name": "How to Access AndroidAuthenticator-KV", "url": _KV_ACCESS_GUIDE_URL},
        {"name": "AOSPManagement nGMS Feed", "url": _NGMS_FEED},
    ],
}
