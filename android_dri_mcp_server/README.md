<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Android DRI MCP server

Source import of the existing deployed Python service. Exposes `get_incident`,
`search_tsgs`, `batch_search`, and `post_icm_discussion`. The indexer is separate
and is not included. No service behavior or production configuration is changed.

## Verified source provenance

On 2026-12-08 UTC, the active, healthy Container App revision
`android-dri-mcp--deps-20261026-1213` was serving 100% of traffic from:

```text
androiddrimcp.azurecr.io/android-dri-mcp@sha256:85757cca2a246bd40ca90b30840e3074229b0c3caabc6b62e94789ecaec1661f
```

All 11 imported runtime Python files and `requirements.txt` match the source
extracted from that immutable image byte for byte. Layer SHA-256 digests were
verified while reading the image. This verifies application-source parity,
not reproducibility of the complete OS/native/dependency image.

Dockerfile and infrastructure templates are imported from the existing source
worktree without behavioral changes. They are historical build/deploy inputs,
not a claim that the infrastructure template describes the live environment.

## Offline validation

Python 3.10+ is required; the container uses Python 3.12. From the repository root:

```powershell
python -m venv .\android_dri_mcp_server\.venv
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pip install -r .\android_dri_mcp_server\requirements.txt pytest
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pytest .\android_dri_mcp_server -q
.\android_dri_mcp_server\.venv\Scripts\python.exe -m pip check
```

The offline tests verify imported tool schemas, native configuration shape,
content formatting, and search output contracts with mocked backends. They do
not modify the service to impose new policies.

`python -m android_dri_mcp_server.smoke_test` optionally exercises read-only live
TSG/embedding searches using an approved Azure identity. It makes no IcM updates.
The smoke helper is corrected for the current tool interfaces; old ad-hoc scripts
with real incident IDs and obsolete proxy experiments are not included.

See [configuration](deployment-and-connection-guide.md) and
[build/deploy notes](docs/build-and-deploy.md). Credentials, native wheels, bytecode,
and debug artifacts are excluded. Content formatting is not PII redaction;
authorized incident responses remain subject to normal incident-data handling.
