<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Android DRI MCP server

Python service exposing four tools over MCP: `get_incident`, `search_tsgs`,
`batch_search`, and `post_icm_discussion`. Searches use Azure AI Search and Azure
OpenAI embeddings; incident reads and discussion updates use the IcM OData API.
This directory is the source. The indexer is separate and is not included here.
Existing provisioned indexes are required.

## Local development and offline tests

Python 3.10+ is required; the container uses Python 3.12. Run from the repository root:

```powershell
python -m venv .\android_dri_mcp_server\.venv
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pip install -r .\android_dri_mcp_server\requirements.txt pytest
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pytest .\android_dri_mcp_server -q
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pip check
```

Tests mock downstream APIs and the native token validator; they require no Azure
login, private MISE wheel, incident data, or production writes. They do not prove
live Entra/MISE validation or downstream permissions.

For local stdio, run `python -m android_dri_mcp_server` with an approved Azure
identity. The server may attempt read-only IcM credential warm-up at startup.
The optional `python -m android_dri_mcp_server.smoke_test` makes read-only search
calls against configured Azure resources; it is not part of offline testing.

## Access and behavior

- Hosted transport supports **streamable HTTP only**. It requires
  `AUTH_ENABLED=true`, `AUTH_CLIENT_ID`, and at least one of
  `AUTH_ALLOWED_GROUP_IDS` or `AUTH_REQUIRED_ROLES`; incomplete config fails startup.
- MISE validates bearer tokens. Configured calling-app, role, and group lists are
  enforced in the application. Role and group lists, when both set, must both pass.
  Group-overage tokens without explicit matching groups are denied; there is no
  Graph membership fallback.
- Certificates/private keys are fetched from Key Vault at runtime when certificate
  auth or OBO is enabled. No credentials or certificate material belong in source.
  MSI mode (`ICM_USE_CERTIFICATE=false`) avoids a certificate for IcM OData calls.
- Potentially restricted (14+ digit) incident IDs require a user identity and
  successful OBO/Kusto authorization. Missing delegation or failed ACL verification
  denies reads, context enrichment, search results, and discussion updates.
  Older IDs retain the existing non-restricted-ID assumption; confirm this contract
  with IcM owners before rollout.
- `OBO_ENABLED` defaults to false. Consequently, new-format incident access is
  unavailable until delegation is configured. Do not bypass these checks to restore
  availability. Stdio does not populate hosted user context.
- Search results are bounded to 20 per search, with up to 10 batch entries and
  8192 characters per query. Legacy index aliases select the same unified indexes.
- Incident index fallback is labeled `source=search-index-fallback`; it may be stale.
  Live responses list missing discussion/RCA fetches in `partial_errors`.
- Discussion updates require explicit user intent. Inputs over 8000 characters are
  rejected rather than silently truncated. Updates execute under the service
  identity, not as the caller; confirm write authorization and attribution before
  enabling this tool for users.
- HTML cleanup and image removal are **not PII redaction**. Authorized live responses
  can contain customer data. Follow incident-data handling and approved-client rules.

See the [configuration guide](deployment-and-connection-guide.md) and
[build/deploy checklist](docs/build-and-deploy.md).

## Rollout concerns

Do not treat offline tests as production approval. Validate the Linux native MISE
wheel, Entra sign-in and group/role enforcement, session isolation across users,
OBO restricted-incident behavior, IcM MSI permissions, and container startup using
an approved test environment. Confirm managed-identity resource scopes and write
policy. No production deployment is part of adding this source to the repository.
