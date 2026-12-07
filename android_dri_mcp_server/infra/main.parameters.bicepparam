// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.
using './main.bicep'

// ── Required: update these before deploying ────────────────────────────────
param appName = 'android-dri-mcp'
param location = 'eastus'

// Full image path after you've built and pushed to ACR
param imageName = 'androiddrimcp.azurecr.io/android-dri-mcp-server:latest'
param acrLoginServer = 'androiddrimcp.azurecr.io'
param authClientId = readEnvironmentVariable('AUTH_CLIENT_ID')
param allowedGroupIds = readEnvironmentVariable('AUTH_ALLOWED_GROUP_IDS')

// ── Optional: only change if endpoints differ ──────────────────────────────
param azureSearchEndpoint = 'https://msalandroiddricopilotsearch.search.windows.net'
param azureOpenAIEndpoint = 'https://msal-android-dri-copilot-oai.openai.azure.com/'
