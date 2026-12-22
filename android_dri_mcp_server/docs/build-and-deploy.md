<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Existing build/deployment inputs

Checking in this source does not deploy or alter the running Container App.
Application-source parity with the serving image is recorded in the
[README](../README.md).

The imported Dockerfile uses Azure Linux/Python 3.12 and requires ICU and the
approved private `mise==2.5.3` wheel. The wheel is intentionally not tracked.
Obtain it through the approved IdentityDivision `IDDP@Release` feed and place it
under `android_dri_mcp_server/wheels/` in your local build context.
The Dockerfile installs it offline with `--no-index`; do not substitute the
unrelated public-PyPI package named `mise`.

Use the package directory, not the multi-repository root, as build context.
Credentials, key material, virtual environments, and debug files are excluded
by `.dockerignore`. Do not disable TLS verification.

The infrastructure files are historical bootstrap inputs. They retain their
original SSE transport and registry-admin parameters and do not describe the
current live revision. Do not apply them to the running service as part of this
source import.

Future deployment changes require their own review and relevant testing.
Record the current image digest, revision mode, and traffic allocation before
an authorized rollout; preserve the previous revision and rollback checkpoint.
