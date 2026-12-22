<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Broker dashboard MV inventory

## Scope and provenance

- Export: `dashboard-New Android Broker Dashboard.json`, supplied 2026-12-09.
- Dashboard: [New Android Broker Dashboard](https://dataexplorer.azure.com/dashboards/3f6536b7-62e6-407d-8071-31575adb78bb).
- Export SHA-256: `c42c5f33b6b6f00c021e4e9de5de127a76b67ba83165eb63dfe78626b2f638ec`.
- Production cluster: `https://idsharedeus2.kusto.windows.net/`.
- Production database in the export: `f9614845898c42639bce0e2b8794b519`.
- Source table: `android_spans` for every MV listed below, verified by read-only
  `.show materialized-views` against that database on 2026-12-09.
- Retention target: **90 days**, recoverability enabled. This was live-verified
  for `ErrorStatsMetrics`, not audited for every inventory entry.

Inventory **28 directly referenced MVs**, plus **three additional MVs reached
through stored functions** inspected on 2026-12-09. Include parameter queries:
`ErrorStats` and `SkuStats` have no tiles but still populate filters. Do not
silently replace them with similarly named newer MVs.

## Direct references

Consumer names below are dashboard page names unless identified as parameters.
Treat purpose labels as navigation aids, not full metric definitions.

| MV | Purpose / dashboard consumers |
|---|---|
| `SilentAuthStatsAllRequestsMetrics` | Silent-auth denominator; Silent Auth, SDM Summary, Error Trends, ATS Reliability Summary, MSAL Silent Caller Validation Rollout |
| `SilentAuthStatsRequestsWithoutErrorMetrics` | Silent requests without errors; MSAL Silent Caller Validation Rollout; also used by reliability helpers |
| `SilentAuthStatsRequestsWithoutExpectedErrorMetrics` | Silent requests excluding expected errors; same rollout page and reliability helpers |
| `InteractiveAuthStatsAllRequestsMetrics` | Interactive-auth denominator; Interactive Auth, SDM Summary, Error Trends |
| `ErrorStatsMetrics` | Error breakdowns; Error Trends, Silent Auth, Interactive Auth, SDM Summary, Resource Account (MV) |
| `ErrorStats` | **Parameters only:** Error Code, Error Type, Span Name |
| `PerfStatsMetrics` | Silent Auth; MSAL Silent Caller Validation Rollout |
| `PerfStatsUpdated` | Perf Summary, SDM Summary, AccountChooser Authorized apps |
| `BrokerAdoptionStatsUpdated` | Broker Adoption |
| `BrokerAdoptionStats` | Perf Summary; **parameters:** Broker Version, Broker Host App Version, Broker Version-1, Broker Version-2 |
| `AndroidDeviceMarketShareStatsUpdated` | Device Summary, SDM Summary |
| `DeviceJoinStatsUpdated` | Device Summary |
| `AppStatsUpdated` | App Breakdown |
| `SkuStatsUpdated` | SKU Breakdown |
| `SkuStats` | **Parameter only:** Client SKU |
| `MonthlyTrendsUpdated` | Monthly Trends |
| `FidoAllRequestsMetrics` | Fido/Passkey (MV); existing operation metrics, not Funnel UX |
| `MamMetrics` | MAM Summary |
| `ProvisionResourceAccountRequests` | Resource Account (MV) |
| `SilentAuthResourceAccountRequests` | Resource Account (MV) |
| `TokenBinding_AT_TeeOnly_TenantId` | Token Binding /w Tenant Filter |
| `TokenBinding_ATS_TeeOnly_TenantId` | Token Binding /w Tenant Filter |
| `TokenBinding_WPJ_TeeOnly_TenantId` | Token Binding /w Tenant Filter |
| `TokenBinding_Error_TeeOnly_TenantId` | Token Binding /w Tenant Filter |
| `ATS_Reliability_Updated` | ATS Reliability Summary |
| `ATSIoErrorDaily` | ATS Reliability Summary |
| `BatteryOptPostSuccessPromptDaily` | ATS Reliability - BatteryOptOutPromptInAuthApp |
| `UpgradeBrokerReconciliationDaily` | ATS Reliability - BrokerDiscoveryOnAppUpgrade |

## Stored-function dependencies

| Additional MV | Dashboard entry point |
|---|---|
| `InteractiveAuthStatsRequestsWithoutErrorMetrics` | `Interactive_GetPercentageOfDevicesPerDayWithoutErrorUpdated(...)` on Interactive Auth |
| `InteractiveAuthStatsRequestsWithoutExpectedErrorMetrics` | `Interactive_GetPercentageOfDevicesPerDayWithoutExpectedErrorUpdated(...)` and `Interactive_GetPercentageOfDevicesPerDayPerBrokerVersionWithoutExpectedErrorUpdated(...)` on Interactive Auth |
| `DeviceRegistrationIpcStats` | `fn_DeviceRegistrationIpc_mv(...)` on Device Registration API IPC |

Also inspect the four `Silent_GetPercentageOf{Devices,Requests}PerDayWithout{Error,ExpectedError}Updated`
functions: they depend on the three silent-auth MVs already in the direct inventory.
`getRecentBrokerVersions(...)` reads `BrokerAdoptionStats`.
The helper notation here abbreviates names; obtain actual definitions with
`.show functions` before editing a dependency.

Do not assume helper semantics from their names. The inspected reliability
helpers apply a shifted denominator time filter and join time bins. Reconcile
their actual windows and normalization when changing underlying MVs.

`fn_SecretKeyGeneration`, `fn_SecretKeyRetrieval` and `fn_DeviceRegistrationIpc`
read raw `android_spans` in the inspected definitions. Do not include
`mv_SecretKeyGen_Daily` or `mv_SecretKeyRet_Daily` merely because those MVs exist.
Query-local names such as `TotalRequests` are not persistent MVs either.

## Connection and query cautions

The export also contains `https://kusto.aria.microsoft.com/` sources: production
database `f9614845898c42639bce0e2b8794b519` and preproduction database
`53df561b1e5543419dda72e556c22de1`. It additionally references
`https://estsbl2.kusto.windows.net/`, database `ESTS`. Preserve those bindings;
the production MV inventory is not authorization to modify preproduction or eSTS.
Do not substitute the friendly database name from another skill without verifying
that it resolves to the same target.

Inspect each view's schema and `Query` for time grain, filters and measures.
Where present, merge `countDevicesHll` before `dcount_hll` and merge TDigest
states before percentile extraction. Never sum per-cell device distincts or
average already-computed percentiles. Preserve `MergeAccountType`,
`MergeIsSharedDevice` and `MergeUiRequiredExceptions` behavior where consumers use
them; helper names do not prove that every MV has the same normalized fields.
