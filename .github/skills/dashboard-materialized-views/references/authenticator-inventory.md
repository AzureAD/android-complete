<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Authenticator OpenTelemetry dashboard MV inventory

## Scope and provenance

- Export: `dashboard-Authenticator Android - OpenTelemetry Dashboard.json`,
  supplied 2026-12-09.
- Dashboard: [Authenticator Android - OpenTelemetry Dashboard](https://dataexplorer.azure.com/dashboards/e6490912-ecae-4c1c-81a3-d4ef8db798e7).
- Export SHA-256: `b2021848d9e56ac75b530f08642e64fb9dd59bc3eedb7d974185932d7cdc831b`.
- Cluster from the export: `https://idsharedeus2.kusto.windows.net/`.
- Database: `d496be22d62a46b0a3cf67ea2e736fd8`.
- Source table: `android_auth_app_spans` for all **seven** directly referenced
  MVs below, live-verified with `.show materialized-views` on 2026-12-09.
- Retention target: **180 days**, recoverability enabled. This was live-verified
  for `AuthAppPerfDailyMV`, not audited for all seven views.

Use this exported dashboard's ID, not the older Livesite dashboard ID from
historical plans. Exclude the separate Funnel UX facts/MV infrastructure.
Registration, passkey and approval **operation** pages remain in scope.

## Inventory

Consumer names below are dashboard page names unless identified as parameters.
Verify live definitions before relying on a measure or filter.

| MV | Purpose / dashboard consumers |
|---|---|
| `AuthAppHealthDailyMV` | Operation volumes and outcomes across Passkey WebAuthN Registration, Passkey In App Registration, Passkey Authentication, Entra MFA QR/non-QR Registration and Authentication, Entra PSI Registration and Authentication, MSA NGC Authentication, MSA SA Registration and Authentication; also Error Statistics and Device Adoption |
| `AuthAppErrorDailyMV` | Operation-page error breakdowns and Error Statistics; **parameters:** Error Code, Error Type, Error Location |
| `AuthAppPerfDailyMV` | Performance: mergeable latency distribution and device measures |
| `AuthAppMonthlyMV` | Monthly Trends |
| `AuthAppDeviceAdoptionDailyMV` | Device Adoption and Version Adoption; **parameters:** Android OS, Manufacturer Name |
| `AuthAppCountryDailyMV` | Country Analysis and Device Adoption; **parameter:** Client Country |
| `AuthAppEcsFlightDailyMV` | ECS Flight Distribution; **parameter:** ECS Flight |

`AuthAppHealthDailyMV` also populates App version, Span Name, Flow Trigger,
Account Type, Broker Version, Power Optimization and User Decision parameters.
Check dropdown queries as well as chart queries when evolving these schemas.

## Measurement contract

The inspected OTel MV definitions use `PipelineInfo_IngestionTime` for daily
`Day` bins or monthly `Month` bins. Do not substitute event time without reviewing
late-arrival behavior and the resulting consumer change.

The general health/error/performance/adoption/country/monthly views expose
`CountOverall` and `CountDevicesHll`; the ECS-flight view uses `DeviceHll`.
Performance and monthly views have `ResponseTimeTDigest`. Inspect current schemas
for exact dimensions, null handling, excluded spans and duration units.
The ECS-flight `__all__` cohort and individual flight cohorts overlap: do not sum
them as disjoint populations.

Merge compatible HLL states across bins/dimensions before estimating devices.
Use sum(numerator)/sum(denominator) for rates; keep the numerator's eligibility
and filters aligned with the denominator. Merge TDigest states for latency.
Do not sum `CountDevices` or average per-bin percentiles.

Do not apply older scenario-MV guidance saying Authenticator has no HLL/TDigest
to these OTel views. Older tables/views such as `passkeyoperations` and
`Passkey_WebAuthN_Registration_MV_V1` serve a different data model and dashboard.
Do not synthesize `Initiated`, `Succeeded` or `Unknown` measures on this family
without verifying the emitted operation contract and the actual consumer query.
