<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Existing service configuration

This source import preserves the deployed implementation, including its current
authentication, authorization, session, and transport behavior. It does not roll
out the separately proposed improvements.

| Variable | Existing implementation |
|---|---|
| `MCP_TRANSPORT` | Defaults to `stdio`; supports `streamable-http` and `sse` |
| `MCP_HOST`, `MCP_PORT` | Defaults to `0.0.0.0`, `8080` |
| `AUTH_ENABLED` | Enables the hosted streamable-HTTP auth middleware when `true` |
| `AUTH_CLIENT_ID`, `AUTH_TENANT_ID` | Entra audience and authority tenant |
| `AUTH_VALID_TENANT_IDS` | Accepted tenants; defaults to the authority tenant |
| `AUTH_ALLOWED_APP_IDS` | Optional comma-separated calling application IDs |
| `AUTH_REQUIRED_ROLES` | Optional comma-separated app-role policy |
| `AZURE_CLIENT_ID` | Managed identity client ID for downstream Azure access |
| `AZURE_SEARCH_ENDPOINT`, `AZURE_OPENAI_ENDPOINT` | Search and embedding resource endpoints |
| `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` | Defaults to `text-embedding-3-large` |
| `ICM_USE_CERTIFICATE` | Defaults to `true`; `false` selects MSI IcM `/api/user` calls |
| `ICM_TOKEN_SCOPE` | Defaults to `api://icmapi-prod` |
| `OBO_ENABLED` | Defaults to `false`; enables delegated Kusto token exchange |
| `OBO_CLIENT_ID`, `OBO_TENANT_ID` | OBO confidential-client registration |
| `OBO_KEYVAULT_URI`, `OBO_CERT_NAME` | Key Vault certificate used for OBO |

MISE validates incoming bearer tokens in the existing authenticated HTTP path.
Calling-app and role policies are implemented. The imported source does not
implement an `AUTH_ALLOWED_GROUP_IDS` check.

Search/OpenAI use `DefaultAzureCredential`. IcM uses either a runtime Key Vault
certificate or managed identity. OBO separately retrieves a Key Vault certificate.
Certificate/private-key values are not embedded in source.

The existing restriction checker allows access when delegation is unavailable.
Discussion updates execute under the service identity. These existing semantics
are preserved here, not newly introduced or certified as an authorization design.

The role helper grants Search/OpenAI roles only. Registry, IcM, Key Vault and OBO
permissions are separate. Do not infer the live deployment's permissions or
settings from the bootstrap template.

Connect an approved MCP client to the configured HTTPS `/mcp` endpoint. Keep
credential material and incident payloads out of repository files.
