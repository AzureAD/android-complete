<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Build and deployment checklist

No commands in this guide are authorization to deploy to production.

## Build

The Dockerfile uses Azure Linux/Python 3.12, updates OS packages, installs ICU for
MISE, installs Python dependencies, and runs `pip check`. The private MISE native
wheel is deliberately **not tracked**. Obtain the approved `mise==2.5.3` wheel from
the IdentityDivision `IDDP@Release` feed using your normal authenticated tooling,
then place it in `android_dri_mcp_server/wheels/` locally. Never install an unrelated
public-PyPI package named `mise`. Installation in the Dockerfile uses `--no-index`.

Use only this package directory as the build context, not the multi-repo root:

```powershell
Set-Location .\android_dri_mcp_server
az acr build --registry <registry> --image android-dri-mcp:<new-immutable-tag> --file Dockerfile .
```

Docker must receive the private wheel, but must not receive certificates, tokens,
local virtual environments, or debug artifacts. Check `.dockerignore` and the
resolved build context before submitting. Do not disable TLS verification.

Dependency ranges other than the MCP pin resolve at build time. Record the
resulting package versions and image digest; a successful earlier build does not
certify a later dependency resolution. Refresh OS/dependency layers with an
approved uncached build procedure rather than reusing a stale image layer.

## Infrastructure

The Bicep template is a **bootstrap template**, not a snapshot of the existing
Container App. It uses authenticated streamable HTTP and managed-identity registry
pull, with MSI IcM calls and OBO disabled. Set `AUTH_CLIENT_ID` and
`AUTH_ALLOWED_GROUP_IDS` in the deployment shell before using the parameter file.
Supply the intended registry/image and resource endpoints.

Review the deployment plan before applying it. Grant registry `AcrPull` to the
created user-assigned identity before expecting the container revision to start
(a staged identity/role-assignment bootstrap may be required). The Search/OpenAI
role helper does not grant registry, IcM, or Key Vault permissions.
New-format incident access remains unavailable until OBO is configured.
Do not apply this template to an existing production app without reconciling its
identity, environment, networking, probes, scaling, and revision settings.

## Before rollout

1. Run the offline suite and `pip check` from the [README](../README.md).
2. Build the Linux image with the approved private wheel. Confirm native MISE/ICU
   initialization, token validation, MCP initialization, and all four tool schemas.
3. Check missing/invalid-token rejection, configured role/group rejection and
   success, tenant/audience checks, and cross-user session isolation.
4. Verify read-only Search, OpenAI, IcM MSI, and OBO calls using approved test data.
   Verify restricted-incident denial, including unavailable delegation.
5. Review the separate write-tool permission/attribution policy before exercising
   `post_icm_discussion`; never use a real customer incident as a smoke test.
6. Record the live image digest, revisions, traffic weights, and revision mode.
   Preserve the old image/tag and verify that the old traffic allocation can be
   restored. Roll back to that checkpoint if validation fails.

Adding the source does not deploy it or prove service-side permissions.
