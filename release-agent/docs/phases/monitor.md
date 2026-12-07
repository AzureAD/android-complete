# Reference — Phase 6 (Monitoring & Ring Advancement)

Phase 6 (`monitor`) drives the staged Google Play Production rollout for Microsoft Authenticator
(`com.azure.authenticator`) on the exact pipeline-397224 build pinned by `rollout_start.beta_play_store`:

`bake_beta` -> `prod_5_play_store` -> `bake_prod_5` -> `prod_25_play_store` -> `bake_prod_25` -> `prod_50_play_store` -> `bake_prod_50` -> `prod_100_play_store` -> `bake_prod_100`

`Progress_Prod_10` (10%) is intentionally skipped per team convention.

## `bake_*` steps (automated read-only `agent` with early HOLD)

Each `bake_*` step (`LONG_RUNNING_IN_FLIGHT = True`, `RECHECK_WHEN_BLOCKED = True`) runs on every
`release-drainer` tick:

1. Verifies the current ring's canonical YAML stage (`Progress_Beta_100`, `Progress_Prod_5`,
   `Progress_Prod_25`, `Progress_Prod_50`, `Progress_Prod_100`) completed with `succeeded` on the
   pinned pipeline-397224 build and anchors the **2-business-day** bake timer to `stage_finish_time`
   in the release owner's timezone.
2. Evaluates non-redundant rollout health signals (without duplicating `release-monitoring-report`):
   - **Active Release IcMs (team 78848):** any active Sev 0-2 or version-attributed IcM immediately
     transitions `bake_*` to `Blocked` (`HOLD`) with emergency halt guidance.
   - **Google Play Console API (`tools/play_console.py` — live via [OSGS #65536890](https://dev.azure.com/microsoft/OSGS/_workitems/edit/65536890)):** signs a short-lived Google OAuth JWT
     remotely inside Azure Key Vault (`mobilebuildvault`) via `az login` (**requires MSFT VPN / corporate network**;
     off-VPN returns `HTTP 401`) using the non-secret `monitoring.play_console_kv`
     coordinates in `config/coordinates.yaml` (with optional env/local overrides), checking track
     review state (`NOT_APPROVED` -> immediate `HOLD`) and user-perceived ANR rate (`>= 0.47%` ->
     immediate `HOLD`, clamped to Google's `America/Los_Angeles` daily Vitals freshness boundary).
   - **Eligible-Pool Adoption % (Kusto MV):** for `bake_prod_5` (`>= 20%`), `bake_prod_25` (`>= 15%`),
     and `bake_prod_50` (`>= 15%`), keeps the step `in_flight` after 2 business days until adoption
     reaches the threshold (owner can override via `complete-manually`).

## `prod_*_play_store` steps (owner-approved checked writes)

- `start-prod-5-play-store` (`Progress_Prod_5`) — Friday starts require `--manager-approved-by`.
- `start-prod-25-play-store` (`Progress_Prod_25`, skipping 10%) — Friday starts require `--manager-approved-by`.
- `start-prod-50-play-store` (`Progress_Prod_50`) — allowed on Fridays (release already >= 25%).
- `start-prod-100-play-store` (`Progress_Prod_100`) — allowed on Fridays; completing `Progress_Prod_100`
  automatically triggers `Publish_To_nGMS` in `AndroidRelease.yml`.

Every promotion preview embeds the preceding `bake_*` scorecard, Play Console / App Center / ADX links,
and a reminder to run `/release-monitoring-report` for a full Kusto + App Center deep-dive before approving.

