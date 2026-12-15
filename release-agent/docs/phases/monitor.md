# Reference — Phase 6 (Monitoring & Ring Advancement)

Phase 6 (`monitor`) drives the staged Google Play Production rollout for Microsoft Authenticator
(`com.azure.authenticator`) on the exact pipeline-397224 build pinned by `rollout_start.beta_play_store`:

`bake_beta` -> `prod_5_play_store` -> `bake_prod_5` -> `prod_25_play_store` -> `bake_prod_25` -> `prod_50_play_store` -> `bake_prod_50` -> `prod_100_play_store` -> `bake_prod_100`

`Progress_Prod_10` (10%) is intentionally skipped per team convention.

## `bake_*` steps (automated read-only `auto_step` staying `in_flight` until conditions clear)

Each `bake_*` step (`LONG_RUNNING_IN_FLIGHT = True`, `RECHECK_WHEN_BLOCKED = True`) runs on every
`release-drainer` tick:

1. Verifies the current ring's canonical YAML stage (`Progress_Beta_100`, `Progress_Prod_5`,
   `Progress_Prod_25`, `Progress_Prod_50`, `Progress_Prod_100`) completed with `succeeded` on the
   pinned pipeline-397224 build and anchors the **2-business-day** bake timer to `stage_finish_time`
   in the release owner's timezone.
2. Evaluates all unified rollout health signals in parallel and regenerates the owner's self-contained
   HTML Rollout Health Report (`~/android-release-reports/<release>-rollout-<step>.html`, surfaced in
   the **`📊 Rollout Report`** Console tab and inline Step Inspector scorecard) plus append-only
   drain-over-drain history:
   - **Active Release IcMs & Aria Alerts (team 78848):** any active Sev 0-2 or version-attributed IcM
     flags an anomaly (`Aria detected...` incidents are explicitly tagged).
   - **Google Play Console API (`tools/play_console.py` — live via [OSGS #65536890](https://dev.azure.com/microsoft/OSGS/_workitems/edit/65536890)):** signs a short-lived Google OAuth JWT
     remotely inside Azure Key Vault (`mobilebuildvault`) via `az login` (**requires MSFT VPN / corporate network**;
     off-VPN returns `HTTP 401` and flags a `degraded` VPN alert), checking track review state
     (`NOT_APPROVED` → anomaly), user-perceived ANR (`>= 0.47%` → anomaly), user-perceived Crash
     (`>= 1.09%` or `>= 1.5x` baseline → anomaly), slow-start/rendering, top ANR/Crash `errorIssues`
     clusters (tagging net-new `firstAppVersion` clusters), and best-effort Play Store reviews.
   - **Kusto Adoption + Full Authenticator (13 MVs) & Broker (Host-Scoped + Fleet) Parity (`tools/rollout_signals.py`):**
     eligible-pool adoption % (`prod_5 >= 20%`, `prod_25 >= 15%`, `prod_50 >= 15%`), all 13 Authenticator
     scenarios vs. auto-resolved baseline, and Broker (`com.azure.authenticator` host-scoped + fleet
     `broker_version` reliability, device error rate, P50–P99 latency, and top error-code movers) with
     volume-floor guards (`>= 500` devices).
   - **Optional App Center Crashes:** best-effort crashes-per-1k-devices + `newcrashes` anti-join
     whenever `~/.android-release-reports/appcenter.token` exists (never blocks or degrades if absent).
3. **State & Alerting Contract:**
   - Stays **`in_flight`** throughout the bake with structured `verdict` (`healthy | watch | degraded | anomaly`).
   - Any new **anomaly** or **degraded signal** (e.g., off-VPN Key Vault 401) immediately emails
     **only the release owner** (deduplicated by `alert_signature`; partner-facing HOLD notices in
     `auth_rollout_email.py` remain manual / owner-confirmed).
   - Transitions to **`Done`** only once 2 business days + adoption target are met AND both `anomalies`
     and `degraded` are empty (owner can always override via **Mark Complete**).
   - **Tier 2 AI Causal Synthesis & PR Attribution (`release-bridge.mjs`):** automatically runs once per
     business day during bake and immediately on any new anomaly (plus on-demand via **✨ Run AI Deep-Dive**),
     merging its verdict & suspect PRs straight into the same Rollout Health Report.

## `prod_*_play_store` steps (owner-approved checked writes)

- `start-prod-5-play-store` (`Progress_Prod_5`) — Friday starts require `--manager-approved-by`.
- `start-prod-25-play-store` (`Progress_Prod_25`, skipping 10%) — Friday starts require `--manager-approved-by`.
- `start-prod-50-play-store` (`Progress_Prod_50`) — allowed on Fridays (release already >= 25%).
- `start-prod-100-play-store` (`Progress_Prod_100`) — allowed on Fridays; completing `Progress_Prod_100`
  automatically triggers `Publish_To_nGMS` in `AndroidRelease.yml`.

Every promotion preview embeds the preceding `bake_*` scorecard, Play Console / App Center / ADX links,
and a reminder to inspect **📊 Rollout Report** (or run `/release-monitoring-report`) before approving.

## Emergency Halt & Hotfix Procedures

### Emergency Halt (Unilateral Release-Owner Authority — Halt First, Notify After)
1. **Halt in Google Play Console** *(required — the Release Console header `⏸ Halt` button pauses local automation only and does NOT halt Google Play, because our Play API SA is read-only)*:
   open Google Play Console → **Production** (or **Beta**) → **Releases** → click the active release → **Halt rollout**.
   Halting stops new installs but does not roll back devices that already installed; if full rollback is needed, promote the previous stable version to 100%.
2. **Pause Release Console:** click **⏸ Halt** in the top header to stop Auto-Drain and notifications.
3. **Notify within 30 minutes:**
   - Post in **Android Core Team** Teams chat (version halted, reason, crash signature, rollout %).
   - Send `[HALTED] Auth App v<version> — <reason>` to `MAuthenticatorRel@microsoft.com` (CC `windevxeng@microsoft.com`) from **📣 Communications**.
   - Notify On-Call (IcM team `78848`) and team lead / engineering manager.

### Hotfix Procedure (P0/P1 Release Regressions or Customer Blockers with an IcM Only)
- **Authenticator App hotfix:** cherry-pick the fix onto the `AD-MFA-phonefactor-phoneApp-android` release/hotfix branch, queue `AndroidBuild-1ES` (`355246`) → auto-triggers a new `AndroidBuildRelease` (`397224`) run → **Rerun** `rollout_start.identify_auth_build` with `build_id=<new_355246_id>` to re-pin the hotfix build and roll out Alpha → Beta → Prod.
- **Broker / MSAL / Common hotfix:** follow the *Cherry-Pick Process for Broker Libraries* guide on EngHub, publish the patched SDK, and ingest it into the Authenticator release/hotfix branch before rebuilding `355246`.

