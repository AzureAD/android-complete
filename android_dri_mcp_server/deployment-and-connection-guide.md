<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Configuration and connection guide

This guide describes the checked-in Python implementation, not a live deployment
snapshot. Resource URLs and application IDs are identifiers, not credentials.
Keep tokens, private keys, certificates, and customer incident payloads out of Git.

## Configuration

| Variable | Purpose / default |
|---|---|
| `MCP_TRANSPORT` | `stdio` (local) or `streamable-http` (hosted); other values are rejected |
| `MCP_HOST`, `MCP_PORT` | Bind address and port; defaults `0.0.0.0`, `8080` |
| `AUTH_ENABLED` | Must be `true` for hosted transport |
| `AUTH_CLIENT_ID` | Required hosted Entra audience/application ID |
| `AUTH_TENANT_ID` | Token authority tenant; defaults to Microsoft tenant |
| `AUTH_VALID_TENANT_IDS` | Comma-separated accepted tenants; defaults to authority tenant; avoid `*` |
| `AUTH_ALLOWED_APP_IDS` | Optional comma-separated calling application IDs (`azp`/`appid`) |
| `AUTH_REQUIRED_ROLES` | Comma-separated app roles; token must match at least one |
| `AUTH_ALLOWED_GROUP_IDS` | Comma-separated group object IDs; token must match at least one |
| `AZURE_CLIENT_ID` | User-assigned managed identity client ID for downstream Azure access |
| `AZURE_SEARCH_ENDPOINT` | Search endpoint; defaults to the existing Android DRI search service |
| `AZURE_OPENAI_ENDPOINT` | Embedding endpoint; defaults to the existing Android DRI OpenAI service |
| `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` | Embedding model deployment; defaults to `text-embedding-3-large` |
| `ICM_USE_CERTIFICATE` | Defaults to `true`; set `false` for managed-identity IcM `/api/user` calls |
| `ICM_TOKEN_SCOPE` | Managed-identity IcM token scope/audience; defaults to `api://icmapi-prod` |
| `OBO_ENABLED` | Enable delegated Kusto ACL checks; defaults to `false` |
| `OBO_CLIENT_ID`, `OBO_TENANT_ID` | Confidential-client registration and tenant for OBO |
| `OBO_KEYVAULT_URI`, `OBO_CERT_NAME` | Key Vault and certificate used for OBO |

Hosted startup requires at least one nonempty role/group policy. Configuring both
requires both policies to pass. App allow-lists add another restriction; they are
not a substitute for user authorization. Entra must emit the configured groups
or roles in tokens. Missing group claims (including group-overage tokens) deny
access when group policy is configured.

## Identity and downstream permissions

MISE validates incoming Entra tokens; the service applies the configured access
policy. Health/auth-discovery paths do not grant tool access. OAuth metadata is
served under `/.well-known/`; clients connect to `https://<approved-host>/mcp`.
Use an approved MCP client and sign in with the intended tenant identity.

Downstream Search/OpenAI calls use `DefaultAzureCredential`. IcM uses either a
certificate fetched from Key Vault or a managed-identity bearer token. OBO
separately uses a Key Vault certificate to obtain a delegated Kusto token.
Enabling MSI for IcM does **not** make OBO certificate-free.

Grant only the required resource scopes:

- Search: `Search Index Data Reader`.
- OpenAI: `Cognitive Services OpenAI User`.
- Container registry: `AcrPull` for the user-assigned managed identity.
- IcM: explicit service-side permission for the chosen identity/auth mode.
- Key Vault, if used: certificate metadata and secret read permissions.
- OBO: consent and delegated Kusto access for the configured confidential client.

The role helper only assigns Search/OpenAI permissions. It does not configure
IcM, OBO consent, Key Vault, or registry access. Confirm all of these separately.

## Important authorization boundaries

The shared service identity is not the caller's IcM identity. New-format incident
IDs require a delegated user ACL check on every tool path. Without OBO, these
incidents are denied or omitted from search results (reported by
`access_denied_count`). Old-format IDs retain the existing assumption that they
cannot be restricted; this requires owner confirmation before rollout.

MCP sessions must not mix caller identities. Validate this with two approved test
users against the pinned SDK before production rollout; offline request-context
tests alone do not certify SDK session behavior.

Discussion updates use the service identity and can alter real incidents.
Review the write policy and attribution requirements separately, and use only
approved test incidents for any write validation. The offline suite makes no writes.

See [build/deploy](docs/build-and-deploy.md) for native package requirements,
deployment limitations, validation, and rollback.
