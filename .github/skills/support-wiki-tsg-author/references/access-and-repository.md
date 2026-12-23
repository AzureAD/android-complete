<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Access and repository

## Bootstrap sources

Treat these as previously verified discovery anchors, not immutable policy.
Re-read the service page with authenticated internal retrieval when available.

| Item | Discovery anchor |
|---|---|
| Service | Support Wiki |
| Minimum `Supportability/AzureAD` entitlement (Contributors) | https://coreidentity.microsoft.com/manage/entitlement/entitlement/azrureadwiki-zfmi |
| Broader Support Wiki permissions page (alternative) | https://eng.ms/docs/initiatives/1es-permissions-service/perms/_services/1/13c0191f-6c15-467b-bcc7-3c3945f3b223 |
| Platform repository inventory | https://eng.ms/docs/initiatives/1es-permissions-service/perms/supportability/supportwikidocumentation/repositories |
| ADO organization (Support Wiki) | `Supportability` |
| Platform guidance project | https://dev.azure.com/Supportability/SupportWikiDocumentation |
| Android Auth Support Wiki project and repository | [Supportability/AzureAD](https://dev.azure.com/Supportability/AzureAD/_git/AzureAD) (CodeWiki, target branch `master`) |
| ADO organization (Engineering Wiki / EngHub) | `IdentityDivision` |
| Android Auth Engineering Wiki / EngHub backing repository | [IdentityDivision/IdentityWiki](https://dev.azure.com/IdentityDivision/IdentityWiki/_git/IdentityWiki.wiki) (`IdentityWiki.wiki`, repo ID `6cada157-fa66-4493-90e4-a0041cce9d6d`, target branch `wikiMaster`) |
| EngHub published URLs (mirrored from `IdentityWiki.wiki` every 4 hours via `/.pipelines/enghub-push-prod.yml`) | DevEx Android: `https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android` (`ContentId: 9a069199-29ca-4b78-9c44-62582f303a57`); Authenticator: `https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/microsoft-authenticator` (`ContentId: 0866a414-9756-4b20-aa0e-50fcb7dafdc0`) |

Use `SupportWikiDocumentation` for platform guidance, not product articles.
After access, query repository and wiki metadata in the explicit target
organization (`Supportability` for Support Wiki; `IdentityDivision` for
Engineering Wiki) to resolve the Git URL, target branch, and wiki mapping. See
the [Android Auth content map](android-auth-content-map.md) for discovery
anchors. Do not assume the listed branch, content paths, or publishing behavior
are current.

## Engineering Wiki / EngHub access (`IdentityDivision/IdentityWiki`)

`IdentityDivision/IdentityWiki` (`IdentityWiki.wiki`) is the **shared backing
Git repository** for both legacy IDWiki and **EngHub (`eng.ms`)** — changes
merged to `wikiMaster` are automatically pushed to EngHub every 4 hours by
`/.pipelines/enghub-push-prod.yml`. It uses standard `IdentityDivision`
engineering access — no separate CoreIdentity entitlement or Support Wiki
access package is required.

- **Never web-fetch `eng.ms` and never ask for an EngHub Edit/source link:**
  `https://eng.ms/...` redirects to Entra ID sign-in over HTTP, and pages in
  `IdentityWiki.wiki` carry a banner stating edits moved to EngHub. Both views
  render the exact same Markdown files from `IdentityWiki.wiki` (`wikiMaster`).
  Resolve any EngHub URL directly in `IdentityWiki.wiki` via Git APIs using the
  step-by-step procedure in the
  [Android Auth content map](android-auth-content-map.md).
- **Read-only discovery (works even without `wiki`/`search` MCP domains):**
  Use `mcp-ado-identitydivision` `repo_file` (`list_directory` / `get_content`
  with `project="IdentityWiki"`,
  `repositoryId="6cada157-fa66-4493-90e4-a0041cce9d6d"`, `version="wikiMaster"`)
  — or `az rest` against the `IdentityDivision` Azure Repos Git Items API
  (`--resource 499b84ac-1321-427f-aa17-267ca6975798`). When `search_wiki` /
  `wiki` tools are also available in the session, they may be used as a shortcut,
  but never block on their absence.
- **PR-reviewed writes:** Although `IdentityWiki.wiki` is a `ProjectWiki`, its
  backing Git repository supports branches and pull requests targeting
  `refs/heads/wikiMaster`. Use the confirmation-gated branch + Draft PR flow in
  [PR and approval](pull-request-and-approval.md); do **not** call
  `wiki_upsert_page` to write directly to `wikiMaster` without PR review.

## Guide the access request

For scanning `Supportability/AzureAD` and creating documentation branches/PRs,
**only one** of the following is needed (do not request both):

1. **Already covered (check first):** Members of the **`Azure Identity Android SDK`**
   security group are already in `Supportability/AzureAD` `Contributors` and do
   not need an additional entitlement.
2. **Minimum entitlement for `Supportability/AzureAD` (recommended):** Request
   the **Contributors** role on CoreIdentity entitlement
   [azrureadwiki-zfmi](https://coreidentity.microsoft.com/manage/entitlement/entitlement/azrureadwiki-zfmi)
   (maps to `CRG-azrureadwiki-zfmi-Contributors-3vuk` in project `Contributors`).
   This alone is sufficient to read/scan `Supportability/AzureAD`, create
   documentation branches, and submit PRs. (Its Reader role is view-only.)
3. **Alternative for broader Support Wiki access:** Only if you also need access
   to `SupportWikiDocumentation` or other Support Wiki projects, open the 1ES
   Support Wiki permissions page, locate **Request Access**, and select
   **External Contributors -> Corp Tenant** (`TSG Wiki-EC`). Follow the live
   package label/link; do not invent a MyAccess URL or package ID. Explain that
   Readers is view-only, External Contributors is the routine contribution
   choice, Team Contributors is broader team access, and Service Administrators
   is unnecessary for normal documentation changes.
4. Have the engineer submit the identity-bound request and follow the current
   approval/renewal terms shown on the request page.
5. After approval, verify repository read access and the permissions needed for
   the intended operation. Do not test write access by creating a branch.
   Distinguish access to the Support Wiki program from product-project read
   access, branch/push/PR permissions, and authority to approve product content.
   Membership is not proof of merge rights.

Offer this justification with only the engineer's actual purpose filled in:

> Engineering needs to author and update support-facing troubleshooting guides
> for [product/scenario]. Access is needed to create documentation branches and
> submit PRs for review. Tracking work: [work-item link, if supplied].

The service page previously listed `DYOUNG` and `RAYRING` as Dev and PM owners.
Revalidate them before recommending a contact when possible. If live lookup is
unavailable, explicitly label them previously listed fallback contacts for access
or help finding an owner, not guaranteed content approvers.

## Use the right authenticated scope

Inspect the available ADO tool's organization scope. `mcp-ado-identitydivision`
is scoped to `IdentityDivision` (use it for `IdentityDivision/IdentityWiki`),
whereas `Supportability/AzureAD` requires an authorized `Supportability`
connection or `az` with `--organization https://dev.azure.com/Supportability`.
Neither organization can inspect the other simply by supplying a project name;
never silently fall back to the other organization. Do not install tooling or
request tokens unless necessary. Never print secrets.

Distinguish unauthenticated, permission-denied, wrong-scope, network, and missing
resource responses. A project-not-found response from the wrong organization
does not prove the Support Wiki is absent or that the engineer lacks membership.
Do not retry a denied operation via another tool to bypass the denial.

If access or authentication is unavailable, state what could not be checked,
return the request path, and stop repository operations. A sign-in page is not
retrieved service content. Continue a local draft only from approved sources,
labeling canonical location, branch, policy, and reviewer details unverified.
