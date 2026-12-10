<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Reviewable MV changes

## Inspect and decide

1. Resolve the exact dashboard data source and current consumers from the
   inventory and a fresh export. Read current definitions and policies before
   generating replacement KQL. Example read-only commands, run separately:

```kusto
.show materialized-views
```

```kusto
.show materialized-view AuthAppPerfDailyMV
```

```kusto
.show materialized-view AuthAppPerfDailyMV policy retention
```

```kusto
.show functions
| where Name == "fn_DeviceRegistrationIpc_mv"
| project Name, Parameters, Body
```

Select the Authenticator database for the `AuthAppPerfDailyMV` examples and the
Broker database for the function example. Describe the source and MV schemas
using configured Kusto tools. Inspect referenced functions transitively.

2. Compare existing MVs against the requested population, UTC window, time basis,
   grain, dimensions and measures. Reuse a suitable view instead of creating an
   overlapping aggregate. Establish whether rows count spans, requests or devices.
3. For a new shape, specify typed extraction/null behavior, bounded dimensions,
   additive counts, mergeable device HLL and supported latency sketches. Avoid
   raw identifiers, full payloads and free-text errors as grouping dimensions.
   Estimate cardinality/volume/cost; extra dimensions and sketches are not free.
4. Validate the proposed query against current ADX MV restrictions. An arbitrary
   reporting query with joins/expansion is not automatically a legal MV definition.
   A normalization table/update policy is additional architecture, not a silent
   workaround; require its own approval and failure/retention plan.

## Prepare the change

Return this compact change contract before privileged execution:

| Field | Required content |
|---|---|
| Target | Dashboard, exact cluster/database, source and MV name |
| Measurement | Population, time basis/units, grain, dimensions, counts, HLL/sketch contracts |
| Decision | Reuse, compatible alteration or versioned replacement, with reason |
| Consumers | Affected tiles, parameters and stored functions; compatibility plan |
| History/cost | Available source retention, effective start, backfill scope/estimate and approval |
| Access | Approved SAW/AME/JIT scope and required ADX permission, or explicit blocker |
| Artifacts | Reviewed DDL and app-specific retention command; validation KQL |
| Rollback | Saved definition/policy; consumer revert and data/history limitations |

For new views, use reviewed `.create materialized-view` KQL. Default creation
without backfill includes only newly ingested records. Historical creation uses
the documented `async`/`backfill` options; do not enable an expensive backfill
implicitly. Match supported aggregation patterns to verified source fields.

For existing views, check the documented `.alter materialized-view` restrictions.
Do not drop/recreate to force an incompatible schema, or use create-or-alter to
overwrite an uninspected definition. Prefer a versioned replacement with parallel
validation and explicit consumer migration when compatibility cannot be preserved.
Altering a filter does not retroactively recompute historical aggregates.

Follow the access reference before execution. Apply and verify **90d Broker** or
**180d Authenticator** retention separately after creation.

## Validate and hand back

- Check `Query`, `SourceTable`, `IsEnabled`, `IsHealthy`, `MaterializedTo` and
  operation status where applicable. A healthy flag alone does not establish
  freshness, successful backfill or complete historical coverage.
- Compare raw and MV aggregates over a small, completed, aligned UTC window.
  Match source filters, time basis, dimensions, null handling and excluded spans.
  Account for the not-yet-materialized delta and late arrivals.
- Use a bare MV name to read the full view (materialized data plus source delta).
  `materialized_view('Name')` reads only the materialized portion; the optional
  max-age form can fall back to the full view. Preserve existing consumer choices
  deliberately and report freshness implications.
- Reconcile additive counts exactly where appropriate, and use documented
  approximation tolerance for HLL/TDigest. Never sum device distinct counts,
  average percentiles, or average rates without their underlying denominators.
- Check no data versus measured zero, zero denominators, partial bins, missing
  dimensions, sampling and the earliest available retained period. Do not claim
  population totals or causality from sampled span aggregates.
- Validate affected tile and dropdown queries with dashboard parameters, including
  empty/all and single/multiple selections. Preserve unrelated pages, filters,
  data sources and permissions. Do not import a stale full-dashboard export over
  concurrent edits. Treat dashboard publication as a separate approved action.

Report drafted versus executed checks explicitly. If blocked by schema, access,
SAW availability or tooling, provide the reviewed artifacts and blocker instead
of claiming deployment.
