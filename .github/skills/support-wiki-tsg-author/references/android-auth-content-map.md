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
JSON.

## Android Auth Engineering Wiki / EngHub (`IdentityDivision/IdentityWiki`)

Our internal engineering documentation on **EngHub (`eng.ms`)** and legacy
**IDWiki** share the **same backing Git repository**:
[IdentityDivision/IdentityWiki](https://dev.azure.com/IdentityDivision/IdentityWiki/_git/IdentityWiki.wiki)
(`IdentityWiki.wiki`, ProjectWiki repo ID
`6cada157-fa66-4493-90e4-a0041cce9d6d`, target branch `wikiMaster`).
`/.pipelines/enghub-push-prod.yml` automatically publishes `wikiMaster` changes
to EngHub every 4 hours. **Never ask the user for an EngHub Edit/source link**
— map any EngHub page directly to its backing Markdown path in
`IdentityWiki.wiki` using the table below.

Search **all three** Android Auth hubs below read-only to find existing
engineering context and avoid drift:

| Hub | Git path in `IdentityWiki.wiki` (`wikiMaster`) | EngHub published root (`eng.ms`) | Role |
|---|---|---|---|
| DevEx Android Troubleshooting Guides (and sibling `On-Call`) | `/IdentityWiki/Teams/DevEx-Android/Troubleshooting-Guides` (`/IdentityWiki/Teams/DevEx-Android/On-Call`) | `https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/troubleshooting-guides` (`ContentId: 9a069199-29ca-4b78-9c44-62582f303a57`) | **Canonical destination for all new engineering docs** (Broker, MSAL, Authenticator, passkeys, etc.) |
| Microsoft Authenticator Common TSGs | `/IdentityWiki/Services/Microsoft-Authenticator/Common/TSG-Guides` | `https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/microsoft-authenticator/microsoft-authenticator/common/tsg-guides` (`ContentId: 0866a414-9756-4b20-aa0e-50fcb7dafdc0`) | Existing/legacy Authenticator common TSGs (Broker Account Behaviors, SDM, ExP flags) |
| Microsoft Authenticator Android Consolidated Wiki | `/IdentityWiki/Services/Microsoft-Authenticator/Android/Consolidated-Wiki` | `https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/microsoft-authenticator/microsoft-authenticator/android/consolidated-wiki` (`ContentId: 0866a414-9756-4b20-aa0e-50fcb7dafdc0`) | Existing/legacy Android Authenticator wiki (On Call, Telemetry, Flighting, Release, Root Detection, Owners) |

**How to resolve an EngHub (`eng.ms`) URL to its backing Markdown file:**

1. **Do NOT fetch `https://eng.ms/...` over HTTP / web fetch** — it always
   redirects to Entra ID sign-in.
2. **Map the EngHub URL prefix** to the parent folder in `IdentityWiki.wiki`
   using the table above. Because EngHub lowercases every URL segment while
   Azure Repos Git paths are **case-sensitive**, guessing the lowercase `.md`
   path directly returns `404`.
3. **List the parent folder on `wikiMaster` and match case-insensitively:**
   - With `mcp-ado-identitydivision`: call `repo_file` (`action="list_directory"`,
     `project="IdentityWiki"`,
     `repositoryId="6cada157-fa66-4493-90e4-a0041cce9d6d"`,
     `version="wikiMaster"`, `path="<mapped-folder>"`, `recursive=true`,
     `recursionDepth=3`).
     - **Important:** `repo_file` defaults `recursionDepth` to `1` even when
       `recursive=true`, which silently hides nested guides such as
       `Common-issues-and-solutions/Passkey-FAQ.md`. Always pass
       `recursionDepth=3` for compact TSG hubs (`Troubleshooting-Guides`,
       `Common/TSG-Guides`) and recurse further if a returned subfolder still
       has children.
     - For large hubs such as `Consolidated-Wiki` (which contains
       `.attachments/` and deep trees) or when resolving a known EngHub URL,
       list with `recursionDepth=1` first and step into matching subfolders
       (or traverse URL segments folder-by-folder), skipping `.attachments`.
   - Or with Azure CLI (`az rest`, resource
     `499b84ac-1321-427f-aa17-267ca6975798`):
     `GET https://dev.azure.com/IdentityDivision/IdentityWiki/_apis/git/repositories/6cada157-fa66-4493-90e4-a0041cce9d6d/items?scopePath=<mapped-folder>&recursionLevel=Full&versionDescriptor.version=wikiMaster&api-version=7.1`
4. **Read the matched exact-case Git path** via `repo_file`
   (`action="get_content"`, `version="wikiMaster"`) or the Git Items API with
   `path=<exact-case-path>&includeContent=true`. For example,
   `.../android-auth-libraries/troubleshooting-guides/duplicate-device-records-and-conditional-access-failures`
   resolves to
   `/IdentityWiki/Teams/DevEx-Android/Troubleshooting-Guides/Duplicate-Device-Records-and-Conditional-Access-Failures.md`.

Always use the **EngHub (`eng.ms`) URL** for reader-facing links and cross-links
(preferring EngHub over legacy IDWiki web URLs), while authoring changes via PR
against the backing Markdown file in `IdentityWiki.wiki` (`wikiMaster`).

**Migration rule for new engineering docs:** Because we are migrating Android
Auth engineering documentation to the DevEx Android hub, **create any new
engineering document under `/IdentityWiki/Teams/DevEx-Android/` (for example
`/IdentityWiki/Teams/DevEx-Android/Troubleshooting-Guides/...`) regardless of
product**. When updating a legacy page under
`/IdentityWiki/Services/Microsoft-Authenticator/...`, note the option to
migrate it to `DevEx-Android` when appropriate.

**`ProjectWiki` Git path conventions:** In `IdentityWiki.wiki`, conformant
filenames encode spaces as hyphens (e.g., `My-New-Guide.md`, not
`My New Guide.md`, which ADO flags as `isNonConformant: true`), and optional
sidebar ordering is controlled by `.order` files in the parent folder. Always
check `gitItemPath` from `wiki` `get_page` (or `repo_file` `list_directory`)
before editing an existing page.

Keep Support Wiki (`Supportability/AzureAD`) and Engineering Wiki / EngHub
(`IdentityDivision/IdentityWiki` → `eng.ms`) distinct in audience and content —
do not duplicate content across them; cross-link them per
[authoring and validation](authoring-and-validation.md) — and keep
`SupportWikiDocumentation` separate from product content.
