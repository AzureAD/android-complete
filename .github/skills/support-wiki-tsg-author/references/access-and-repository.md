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
| ADO organization | `Supportability` |
| Platform guidance project | https://dev.azure.com/Supportability/SupportWikiDocumentation |
| Android Auth product project and repository | [Supportability/AzureAD](https://dev.azure.com/Supportability/AzureAD/_git/AzureAD) |

Use `SupportWikiDocumentation` for platform guidance, not product articles.
After access, query repository and wiki metadata in the explicit `Supportability`
organization to resolve the Git URL, default branch, and wiki mapping. See the
[Android Auth content map](android-auth-content-map.md) for discovery anchors.
Do not assume the listed branch, content paths, or publishing behavior are current.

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

Inspect the available ADO tool's organization scope. A connection fixed to
`IdentityDivision` cannot inspect `Supportability` simply by supplying a project
name. Use an authorized Supportability connection or authenticated tooling with
an explicit organization URL; never silently fall back to another organization.
Do not install tooling or request tokens unless necessary. Never print secrets.

Distinguish unauthenticated, permission-denied, wrong-scope, network, and missing
resource responses. A project-not-found response from the wrong organization
does not prove the Support Wiki is absent or that the engineer lacks membership.
Do not retry a denied operation via another tool to bypass the denial.

If access or authentication is unavailable, state what could not be checked,
return the request path, and stop repository operations. A sign-in page is not
retrieved service content. Continue a local draft only from approved sources,
labeling canonical location, branch, policy, and reviewer details unverified.
