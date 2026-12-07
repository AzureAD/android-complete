# Reference — Phase 7 (Partner Stores)

Phase 7 (`partner`) is the final phase of the monthly release, unlocking automatically after `monitor.bake_prod_100` completes (100% Google Play Production reached + >= 2 business days clean with zero active Sev 0-2 / version-attributed IcMs).

All 6 steps are human-owned actions (`kind: human_action`). When the release owner confirms a step is complete, record it with `done --release <id> --phase partner --step <step> --note "<details>" --json` (or `complete-manually`), then run `next --release <id> --deliver --json`. Once `partner.review_times` finishes, the release reaches `complete` and `release-drainer` cleans up automatically (`cleanup_when: release_done`).

## Parallel Store Submissions & Announcements (depend on `monitor.bake_prod_100`)

1. **`china` — China publish flow**
   - Upload the final Authenticator APKs to the China app stores following [Publish to China Store](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/publish-to-china-store).
2. **`samsung` — Samsung portal upload**
   - Upload the final Authenticator APKs to Samsung Galaxy Store following [Publish to Samsung Galaxy Store](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/publish-to-samsung-galaxy-store).
3. **`ngms` — Verify nGMS upload**
   - Open the [AOSPManagement nGMS feed](https://msazure.visualstudio.com/DefaultCollection/One/_artifacts/feed/AOSPManagement) and confirm the latest Authenticator APKs are published. Completing `Progress_Prod_100` in pipeline `397224` triggers `Publish_To_nGMS` automatically; run manually per [Publish to AOSP (nGMS)](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/publish-to-aosp-aka-ngms) only if that stage failed.
4. **`teams_dev` — Teams Devices announcement**
   - Post the Authenticator release announcement in the [Teams Devices Authenticator Release channel](https://teams.microsoft.com/l/channel/19%3A1c4033319ad246399756e4ea90a726ca%40thread.tacv2/Authenticator%20Release?groupId=7b7c97d7-b302-4261-9f40-db48a1be4bfc&tenantId=72f988bf-86f1-41af-91ab-2d7cd011db47) using the [Announcement Template](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/teams-devices-authenticator-release-channel-announcement-template).

## Sequential Close-Out Steps

5. **`approvals` — Track partner approvals + final notice** *(depends on `china`, `samsung`, `ngms`)*
   - Confirm third-party store approvals (may take a few days), then send the final Authenticator release notice email (`To: MAuthenticatorRel@microsoft.com`, `Cc: windevxeng@microsoft.com`) using the [Release Notice Email Template](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/release-notice-email-template).
6. **`review_times` — Maintain review-times table** *(depends on `approvals`)*
   - Record this release's Google Play Console and partner-store review durations in the [Table of Google Play Console Review Times](https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/table-of-google-play-console-review-times).

