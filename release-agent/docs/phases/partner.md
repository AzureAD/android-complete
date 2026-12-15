# Reference — Phase 7 (Partner Stores)

Phase 7 (`partner`) is the final publishing phase of the monthly release, unlocking automatically after `monitor.bake_prod_100` completes (100% Google Play Production reached + >= 2 business days clean).

## Topology

```
monitor.bake_prod_100
  ├── china      (approval_write) — auto-stage signed APKs locally + preview & email CodeNGo
  ├── samsung    (human_action)   — upload signed APKs in Samsung Seller Portal
  └── ngms       (auto_step)      — verify Publish_To_nGMS on 397224 + AOSPManagement feed
        └── teams_dev (auto_notify) — post [AOSP] announcement to Teams Devices channel
              └── (all 4) → approvals (human_action) — confirm China & Samsung approvals live
                              └── final_notice (auto_notify) — send closing email to MAuthenticatorRel
                                    └── Phase 8: cleanup.remove_local_autostart
```

## Steps

1. **`china` (`approval_write`, `send-china-store-email`)** — First Preview downloads & SHA-256-verifies all 5 signed APKs from `AndroidBuild-1ES` (`355246`) into `~/android-release-drops/`. After uploading that folder to OneDrive (`authapp@outlook.com` → `APK Drops`), paste the **Anyone can view** link into `share_url`, Preview, and **Approve & Execute** to email CodeNGo (`jason@codengo.com`, `ray@codengo.com`, `jt@codengo.com`, CC `msidappeng@microsoft.com` in `prod`; `@owner` in `test`).
2. **`samsung` (`human_action`)** — Sign in to [Samsung Seller Portal](https://seller.samsungapps.com/) (`SAMGRAuthenticator@microsoft.com`), upload the signed APKs from `355246`, submit for review, and click **Mark Complete**.
3. **`ngms` (`auto_step`)** — Automatically verifies `Publish_To_nGMS` succeeded on the pinned pipeline `397224` run and checks that the SemVer-normalized `com.azure.authenticator` Universal Package is published in the `msazure/One` [AOSPManagement feed](https://msazure.visualstudio.com/DefaultCollection/One/_artifacts/feed/AOSPManagement).
4. **`teams_dev` (`auto_notify`, depends on `ngms`)** — Automatically posts the `[AOSP] Authenticator App Release` announcement (version, nGMS feed link, build link, Payload Wiki link) to the **Teams Devices → Authenticator Release** channel (`test` profile redirects to Notes to Self).
5. **`approvals` (`human_action`, depends on `china`, `samsung`, `ngms`, `teams_dev`)** — Confirm China and Samsung partner store reviews are approved and live.
6. **`final_notice` (`auto_notify`, depends on `approvals`)** — Automatically renders and sends the closing 8-row Authenticator Release Progression HTML email (`To: MAuthenticatorRel@microsoft.com`, `Cc: windevxeng@microsoft.com` in `prod`; `@owner` with `[TEST] ` prefix in `test`), unlocking Phase 8 (`cleanup.remove_local_autostart`).


