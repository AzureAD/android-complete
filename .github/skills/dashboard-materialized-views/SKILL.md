---
name: dashboard-materialized-views
description: Inventory, reuse, create and update the materialized views behind the Android Broker and Authenticator OpenTelemetry dashboards. Use for dashboard MV discovery, source or helper-function dependencies, SAW/AME/JIT permissioning, ADX database connection setup, retention policies, and planning safe MV changes. Excludes Funnel UX telemetry and its separate analytics infrastructure.
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Dashboard Materialized Views

Start from the dashboard's dependencies, not every MV in its database. Treat the
bundled inventories as export snapshots; verify current definitions before use.
Keep Funnel UX inventories, facts pipelines and instrumentation out of this skill.
Existing operation pages about registration or authentication remain in scope.

## Route the task

| Task | Read |
|---|---|
| Find Broker dashboard MVs and affected consumers | [Broker inventory](references/broker-inventory.md) |
| Find Authenticator OTel dashboard MVs and affected consumers | [Authenticator inventory](references/authenticator-inventory.md) |
| Establish SAW/AME access, JIT approval or ADX connections | [Access and retention](references/access-and-retention.md) |
| Design, create, evolve or verify an MV | [MV change workflow](references/mv-change-workflow.md) |

Use `kusto-analyst` for broader analysis, `oncall-weekly-telemetry-report` for weekly
reports, and `release-monitoring-report` for version comparisons. Do not copy
legacy Authenticator scenario-MV assumptions into the newer `AuthApp*MV` family.
For adding Authenticator application spans, use that repository's
`.github/skills/android-feature-development/SKILL.md` and its
`references/opentelemetry-spans.md`; this skill does not implement emitters.

## Workflow

1. Select Broker, Authenticator or both. Resolve the dashboard, cluster and database
   from the relevant inventory and the current export. Do not silently substitute
   the older Livesite dashboard or another database.
2. Read the matching inventory. Include tile queries, parameter queries, base
   queries and stored-function dependencies. Distinguish MVs from raw tables,
   query-local aliases and functions; preserve parameter-only legacy dependencies.
3. Use configured Kusto tools for read-only discovery: list entities, describe
   schemas, inspect MV definitions, functions and retention. Discover actual tool
   names rather than assuming an old MCP prefix. Report denied access explicitly.
4. Prefer reuse when the existing source, grain and measures answer the question.
   For changes, prepare reviewable KQL, consumer impact and rollback using the MV
   change reference. Keep unsupported schema assumptions explicit.
5. Have the engineer establish the approved SAW/AME/JIT context before production
   mutations. A dashboard export, this skill, read access, or a request to draft
   KQL is not permission to create/alter a view, change policy, backfill or publish.
   Never transfer AME credentials/tokens to this workstation to bypass SAW.
6. After an explicitly authorized change, verify the definition, enabled/healthy
   state, freshness, retention and bounded source reconciliation. Verify affected
   dashboard tiles and parameter queries separately; publishing needs approval.

## Refresh an inventory

Request fresh exports when the dashboard has changed. Parse JSON instead of
searching only visible titles or `materialized_view('...')` calls:

- Resolve `dataSources` and each query's `dataSourceId` before classifying a name.
- Follow `tiles[].queryRef.queryId` and parameter
  `dataSource.queryRef.queryId` into `queries`; inspect `baseQueries` too.
- Read executable KQL, ignoring comments. Include bare MV names, bracketed
  identifiers, multiline calls, joins, unions and cross-database references.
- Intersect candidate references with the target database's live MV catalog.
  Inspect called stored functions and follow their dependencies transitively.
  Flag dynamic/unresolved references rather than claiming completeness.
- Update names, purpose, consumers, source provenance and verification date.
  Do not remove an MV merely because it has no visible tile: filters may need it.

Keep full dashboard exports, screenshots, JIT receipts and query results outside
the repository. Save only reviewed inventory/runbook information without secrets,
user/device/tenant identifiers or production result payloads.

## Completion evidence

Return the selected dashboard/database, reused or changed MV names, impacted
tiles/parameters/functions, exact KQL/artifact paths, verification results and
blockers. Separate export-derived, live-inspected, drafted, executed and published
claims. Do not claim JIT approval, AME write access or deployment from a successful
read-only query.
