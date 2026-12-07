# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
FROM mcr.microsoft.com/azurelinux/base/python:3.12

# Patch ALL OS-level packages to latest available versions.
# This eliminates the need to chase individual CVEs (libarchive, nghttp2, etc.)
# every time a new scan fires. The layer cache will rebuild when the base image
# or Dockerfile changes.
#
# `icu` is REQUIRED by the MISE Adapter for Python: its NativeAOT (.NET) native
# library needs ICU for globalization init. Without it, the first token
# validation FailFasts ("Couldn't find a valid ICU package") and crash-loops the
# container — and because /healthz serves fine before the first token, the
# failure stays hidden until the first authenticated call.
RUN tdnf update -y && tdnf install -y icu && tdnf clean all

WORKDIR /app

# Install dependencies first (layer cached unless requirements.txt changes)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy package source (Dockerfile lives at the package root). This also brings in
# the vendored MISE wheel under android_dri_mcp_server/wheels/.
COPY . ./android_dri_mcp_server/

# --- MISE Adapter for Python (native token validator) -----------------------
# `mise` is installed OFFLINE from the vendored wheel
# (android_dri_mcp_server/wheels/mise-<ver>-py3-none-any.whl, ~84 MB — it bundles
# the native libraries for all platforms) that was downloaded from the Microsoft
# feed IdentityDivision/IDDP@Release. Installing from the local wheel means the
# build needs NO feed credentials, so it works with `az acr build` (which cannot
# use BuildKit `--mount=type=secret`). The package is kept out of requirements.txt
# and lazy-imported at runtime (android_dri_mcp_server.auth).
#
# SECURITY: --no-index guarantees the unrelated public-PyPI `mise` can never be
# pulled; cffi (its only runtime dependency) is installed from PyPI first, so we
# use --no-deps for the offline mise install.
#
# To refresh the vendored wheel (needs IDDP read access):
#   pip download "mise==<ver>" --no-deps --only-binary=:all: --index-url \
#     https://pkgs.dev.azure.com/IdentityDivision/_packaging/IDDP@Release/pypi/simple/ -d wheels
ARG MISE_VERSION=2.5.3
RUN pip install --no-cache-dir "cffi>=1.16.0" && \
    pip install --no-cache-dir --no-index --no-deps \
      --find-links=android_dri_mcp_server/wheels "mise==${MISE_VERSION}"
RUN python3 -m pip check
# ----------------------------------------------------------------------------

ENV PYTHONPATH=/app
ENV MCP_TRANSPORT=streamable-http
ENV MCP_HOST=0.0.0.0
ENV MCP_PORT=8080

EXPOSE 8080

CMD ["python3", "-m", "android_dri_mcp_server"]
