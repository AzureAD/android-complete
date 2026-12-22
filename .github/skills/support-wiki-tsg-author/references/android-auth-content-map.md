<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Android Auth Support Wiki content map

Start in the [AzureAD Support Wiki](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD)
and its [backing Git repository](https://dev.azure.com/Supportability/AzureAD/_git/AzureAD).
The `Supportability` organization publishes the `AzureAD` code wiki from `master`
under `/AzureAD`. Revalidate the wiki mapping, repository, branch, page IDs and Git
paths, nearby navigation, and migration notices before editing. These are discovery
anchors, not a substitute for searching for the current canonical page.

| Start here for | Wiki page | Repository path |
|---|---|---|
| Android Broker, COPE/COBO, device registration and broker switching | [Device Registration and Authentication on Android](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/389593) | `/AzureAD/Authentication/Device-Registration/Android-Devices/Device-Registration-and-Authentication-on-Android.md` |
| Authenticator-wide topics, including Android and iOS | [Microsoft Authenticator App](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/337053) | `/AzureAD/GeneralPages/AAD/AAD-Authentication/Azure-AD-MFA/Microsoft-Authenticator-App.md` |
| Same-device Authenticator passkey registration | [Microsoft Authenticator Device Bound Passkeys](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/1285389) | `/AzureAD/Authentication/StrongAuth-Passwordless(WHfB-FIDO-phone-based)/FIDO2-passkeys/FIDO2%3A-Microsoft-Authenticator-Device-Bound-Passkeys.md` |
| Passkey troubleshooting and where to collect logs | [Passkey FAQ](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/1899361) | `/AzureAD/Authentication/Device-Registration/Android-Devices/Passkey-FAQ.md` |
| Passkey authentication in brokered native apps | [FIDO2: Authentication Android for Brokered Native Apps](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/1743852) | `/AzureAD/Authentication/StrongAuth-Passwordless(WHfB-FIDO-phone-based)/FIDO2-passkeys/FIDO2%3A-Authentication-Android-for-Brokered-Native-Apps.md` |
| Outlook, Authenticator, and Company Portal log collection | [OneAuth/MSAL: Android](https://dev.azure.com/Supportability/AzureAD/_wiki/wikis/AzureAD/1429533) | `/AzureAD/Authentication/OneAuth-MSAL/Android.md` |
| Android enrollment and management, not Broker ownership | [Intune Android Enterprise](https://dev.azure.com/Supportability/Intune/_wiki/wikis/Intune/2726357) | `Supportability/Intune`: `/Intune/Enroll-Device/Android/Android-Enterprise.md` |

Use the wiki page metadata's `gitItemPath` as the literal repository path.
`%3A` in these filenames is literal: escape `%` when constructing a URL query
value; do not decode the Git path into a colon. Pass the original Git path in
JSON. Keep Support Wiki separate from EngHub and legacy IdentityWiki, and
`SupportWikiDocumentation` separate from product content.
