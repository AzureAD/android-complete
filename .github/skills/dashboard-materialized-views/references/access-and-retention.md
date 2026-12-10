<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# SAW, AME, JIT and retention

## Contents

- [Establish approved access](#establish-approved-access)
- [Set up the database connections](#set-up-the-database-connections)
- [Apply and verify retention after creation](#apply-and-verify-retention-after-creation)
- [Sources and evidence limits](#sources-and-evidence-limits)

## Establish approved access

Use this process for production MV creation, definition changes and retention
changes in either dashboard's database. The engineer performs the privileged
steps; do not request credentials or bypass SAW with a local token.

1. Log in to the **SAW machine with the AME account**.
2. Open [JIT requests](https://aka.ms/jitrequest) in that context.
3. Prepare the request using the supplied example below. Use the actual work
   item/change justification, not the screenshot's unrelated S360 justification.
4. Select **Validate Resource**, review the validated target, submit and request
   approval. Wait for approval and active elevation; submission is not approval.
5. Open [Azure Data Explorer](https://dataexplorer.azure.com/) on the SAW while
   signed in with the AME account. Verify the browser identity/directory.
6. Verify that the approved scope covers the exact database and operation.
   Confirm access independently for Broker and Authenticator. If one is denied,
   ask the resource owner for the correct approved scope; do not assume the same
   JIT scenario grants writes to both databases.

### JIT example fields

These values transcribe the engineer-supplied screenshot; verify the current
portal labels and available scopes before submitting.

| Field | Example / required action |
|---|---|
| Work Item Source | `Other` in the example; select the appropriate current source |
| Work Item Id | Supply the applicable work item when required by the process |
| SafeFly Id | Supply when required for the change; blank in the example is not an exemption |
| Operations Category | `Service Dev Operations` |
| Justification | Describe the actual MV, database, change, reason and requested scope/duration |
| Resource Type | `Elevated Security Group(AAD)` |
| Service | `AndroidAuthClient Kusto` |
| Scenario | `AndroidAuthClient telemetry access` |

The resource type refers to **Entra security-group elevation**, not an Azure
resource group. Do not invent a security-group name, tenant ID, subscription,
approver or role assignment from this screenshot.

ADX documents **Database Admin** permission for MV creation and retention-policy
changes, and **Materialized View Admin** for altering an existing definition.
JIT elevation must actually confer the required scoped permission; read-only
metadata/query success does not establish that it does. Request only the approved
scope and duration; do not self-grant additional roles.

## Set up the database connections

On the SAW, in the ADX web UI:

1. Select **Query**, then **Add connection** in the cluster pane.
2. Enter connection URI `https://idsharedeus2.kusto.windows.net/` and a descriptive
   display name, then select **Add**. Reuse an existing connection to this cluster.
3. Expand the cluster and select the target database to set the query context.
   Both dashboard production databases are on this cluster:

| Dashboard | Database identifier | Primary source |
|---|---|---|
| Broker | `f9614845898c42639bce0e2b8794b519` | `android_spans` |
| Authenticator OTel | `d496be22d62a46b0a3cf67ea2e736fd8` | `android_auth_app_spans` |

4. Open separate query tabs and select each database explicitly. Check the
   selected cluster/database before **every** DDL or policy command; a tab can
   retain an earlier context.
5. Run `.show materialized-views` in each database and inspect the expected
   inventory. If a database is absent/denied, recheck AME identity, directory,
   approved scope and active JIT window with the owner. Adding a connection does
   not grant access.

These connection identifiers come from the supplied dashboard JSONs and were
read-only tested on 2026-12-09. SAW/AME write access itself was not tested.

## Apply and verify retention after creation

Inspect the existing policy before changing an existing view. The approved team
targets are **Broker 90d** and **Authenticator 180d**, recoverability enabled.
Replace `NAMEOFMATERIALIZEDVIEW`; run only the command for the selected database
after explicit change authorization. These are mutation templates, not executed
deployment steps:

```kusto
// Broker database only:
.alter-merge materialized-view NAMEOFMATERIALIZEDVIEW policy retention softdelete = 90d recoverability = enabled
```

```kusto
// Authenticator database only:
.alter-merge materialized-view NAMEOFMATERIALIZEDVIEW policy retention softdelete = 180d recoverability = enabled
```

Then verify with read-only commands, one at a time:

```kusto
.show materialized-view NAMEOFMATERIALIZEDVIEW policy retention
```

```kusto
.show materialized-view NAMEOFMATERIALIZEDVIEW
```

Check the effective policy, not just command success. A longer policy does not
reconstruct expired source data or guarantee that the view contains a complete
90/180 days. Retention and historical backfill are separate decisions. Preserve
the previous definition/policy and an approved rollback plan; recoverability is
not a substitute for one.

## Sources and evidence limits

- Engineer-supplied SAW/JIT instructions and screenshot, 2026-12-09.
- [Team MV reference](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/telemetry-and-dashboards/materialized-views-in-broker-telemetry).
  This page required interactive sign-in during authoring; its contents were not
  independently verified. Open it from the approved environment for current policy.
- [ADX web UI connection setup](https://learn.microsoft.com/en-us/azure/data-explorer/web-query-data#add-clusters).
- [Create MV: permissions and backfill](https://learn.microsoft.com/en-us/kusto/management/materialized-views/materialized-view-create).
- [Alter MV: permissions and constraints](https://learn.microsoft.com/en-us/kusto/management/materialized-views/materialized-view-alter).
- [Alter-merge MV retention policy](https://learn.microsoft.com/en-us/kusto/management/alter-merge-materialized-view-retention-policy-command).

Do not store the screenshot, AME identity, access tokens, approval receipts or
privileged-session details in the skill or dashboard JSON.
