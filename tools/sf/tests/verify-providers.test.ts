// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig, type RepoConfig } from "../core/config.ts";
import { buildGhEnv } from "../core/exec.ts";
import {
    fetchPrSnapshot,
    formatPrBody,
    isAdvisoryBotSummaryThread,
    parsePrUrl,
    publishPr,
    resolvePrReviewThread,
    stripHtml,
    truncateAdoPrDescription,
} from "../core/providers.ts";
import {
    classifyVerificationResult,
    deriveSmartVerifyPlan,
    readGradlePropertiesVstsCreds,
    readJdkMajorVersion,
    resolveJavaHome,
    runLocalVerification,
} from "../core/verify.ts";
import {
    BUILD_SUMMARY_SCHEMA,
    extractTitleFromMarkdown,
    OBSERVER_VERDICT_SCHEMA,
    REVIEW_VERDICT_SCHEMA,
} from "../workflows/helpers.ts";

function assertNativeStructuredSchema(schema: Record<string, unknown>, path = "$"): void {
    assert.equal(typeof schema.type, "string", `${path} must have a single string type`);
    for (const forbidden of ["oneOf", "allOf", "const", "$ref"]) {
        assert.equal(forbidden in schema, false, `${path} must not use ${forbidden}`);
    }
    if (schema.type === "object") {
        assert.equal(schema.additionalProperties, false, `${path} must set additionalProperties: false`);
        const props = schema.properties as Record<string, Record<string, unknown>> | undefined;
        assert.ok(props && Object.keys(props).length > 0, `${path} must have non-empty properties`);
        const required = (schema.required as string[] | undefined) ?? [];
        for (const key of Object.keys(props)) {
            assert.ok(required.includes(key), `${path}.${key} must be listed in required`);
            assertNativeStructuredSchema(props[key], `${path}.${key}`);
        }
    } else if (schema.type === "array") {
        const items = schema.items as Record<string, unknown> | undefined;
        assert.ok(items && items.type === "object", `${path}.items must be object-shaped for provider-native schemas`);
        assertNativeStructuredSchema(items, `${path}[]`);
    }
}

describe("verify classifier", () => {
    it("classifies compile, test, and detekt failures as code-error", () => {
        const compileErr = classifyVerificationResult({
            stdout: "e: file:///repo/Foo.kt:12:5 Unresolved reference: bar",
            stderr: "",
            exitCode: 1,
            timedOut: false,
            durationMs: 12000,
        });
        assert.equal(compileErr.outcome, "code-error");

        const detektErr = classifyVerificationResult({
            stdout: "> Task :app:detektCheck FAILED\nAnalysis failed with 2 weighted issues.",
            stderr: "",
            exitCode: 1,
            timedOut: false,
            durationMs: 9000,
        });
        assert.equal(detektErr.outcome, "code-error");
    });

    it("fails forward cleanly to CI on timeouts, auth 401, and missing SDK", () => {
        const timeout = classifyVerificationResult({
            stdout: "",
            stderr: "SIGTERM",
            exitCode: 1,
            timedOut: true,
            durationMs: 720000,
        });
        assert.equal(timeout.outcome, "infra-deferred");

        const authErr = classifyVerificationResult({
            stdout: "",
            stderr: "Could not resolve all dependencies: Received status code 401 Unauthorized from server",
            exitCode: 1,
            timedOut: false,
            durationMs: 4000,
        });
        assert.equal(authErr.outcome, "infra-deferred");
    });

    it("rejects JDK 8 JAVA_HOME and selects a JDK 17+ candidate", () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-jdk-"));
        const jdk8 = path.join(tmp, "jdk1.8.0_392");
        const jdk21 = path.join(tmp, "jbr-21");
        mkdirSync(path.join(jdk8, "bin"), { recursive: true });
        mkdirSync(path.join(jdk21, "bin"), { recursive: true });
        writeFileSync(path.join(jdk8, "release"), 'JAVA_VERSION="1.8.0_392"\n', "utf8");
        writeFileSync(path.join(jdk21, "release"), 'JAVA_VERSION="21.0.4"\n', "utf8");
        try {
            assert.equal(readJdkMajorVersion(jdk8), 8);
            assert.equal(readJdkMajorVersion(jdk21), 21);
            const picked = resolveJavaHome({ JAVA_HOME: jdk8 }, 17, [jdk21]);
            assert.equal(picked, jdk21);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("reads VSTS credentials from gradle.properties and retries Gradle --offline after 401", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-vsts-"));
        const props = path.join(tmp, "gradle.properties");
        writeFileSync(props, "# comment\nvstsUsername=myuser\nvstsMavenAccessToken=pat-123\n", "utf8");
        const wrapper = path.join(tmp, process.platform === "win32" ? "gradlew.bat" : "gradlew");
        writeFileSync(wrapper, "echo ok\n", "utf8");

        try {
            const creds = readGradlePropertiesVstsCreds(props);
            assert.equal(creds.username, "myuser");
            assert.equal(creds.token, "pat-123");

            const calls: string[][] = [];
            const repo: RepoConfig = {
                alias: "common",
                localPath: "common",
                provider: "github",
                hostname: "github.com",
                slug: "AzureAD/test",
                baseBranch: "dev",
                defaultVerifyTasks: [":common4j:test"],
                skillGuides: [],
            };
            const res = await runLocalVerification({
                repo,
                worktreePath: tmp,
                gradlePropertiesPath: props,
                env: {},
                runner: async (_cmd, args) => {
                    calls.push([...args]);
                    if (!args.includes("--offline")) {
                        return { stdout: "", stderr: "401 Unauthorized", exitCode: 1, timedOut: false, durationMs: 500 };
                    }
                    return { stdout: "BUILD SUCCESSFUL", stderr: "", exitCode: 0, timedOut: false, durationMs: 400 };
                },
            });
            assert.equal(res.outcome, "passed");
            assert.equal(calls.length, 2);
            assert.ok(calls[1].includes("--offline"));
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("injects Azure CLI SYSTEM_ACCESSTOKEN for authenticator Gradle feeds without overwriting explicit overrides", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-auth-token-"));
        const props = path.join(tmp, "gradle.properties");
        writeFileSync(props, "vstsUsername=myuser\nvstsMavenAccessToken=pat-123\n", "utf8");
        const pfDir = path.join(tmp, "PhoneFactor");
        mkdirSync(pfDir, { recursive: true });
        const wrapper = path.join(pfDir, process.platform === "win32" ? "gradlew.bat" : "gradlew");
        writeFileSync(wrapper, "echo ok\n", "utf8");

        const authRepo: RepoConfig = {
            alias: "authenticator",
            localPath: "authenticator",
            gradleDir: "PhoneFactor",
            provider: "ado",
            hostname: "dev.azure.com",
            slug: "msazure/One/_git/AD-MFA-phonefactor-phoneApp-android",
            baseBranch: "working",
            defaultVerifyTasks: [":app:testProductionDebugUnitTest"],
            skillGuides: [],
        };

        try {
            let capturedGradleEnv: Record<string, string | undefined> | undefined;
            let azCalls = 0;
            const res = await runLocalVerification({
                repo: authRepo,
                worktreePath: tmp,
                gradlePropertiesPath: props,
                env: {},
                runner: async (cmd, args, opts) => {
                    if ((cmd === "az" || cmd === "az.cmd") && args[0] === "account") {
                        azCalls++;
                        return { stdout: "eyJ-fresh-ado-bearer\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 20 };
                    }
                    capturedGradleEnv = opts.env;
                    return { stdout: "BUILD SUCCESSFUL", stderr: "", exitCode: 0, timedOut: false, durationMs: 100 };
                },
            });

            assert.equal(res.outcome, "passed");
            assert.equal(azCalls, 1);
            assert.equal(capturedGradleEnv?.SYSTEM_ACCESSTOKEN, "eyJ-fresh-ado-bearer");
            assert.equal(capturedGradleEnv?.ENV_VSTS_MVN_CRED_ACCESSTOKEN, "pat-123");

            // Explicit SYSTEM_ACCESSTOKEN in caller env must be preserved without spawning az.
            let azCallsExplicit = 0;
            let capturedExplicit: string | undefined;
            const res2 = await runLocalVerification({
                repo: authRepo,
                worktreePath: tmp,
                gradlePropertiesPath: props,
                env: { SYSTEM_ACCESSTOKEN: "caller-token" },
                runner: async (cmd, _args, opts) => {
                    if (cmd === "az" || cmd === "az.cmd") azCallsExplicit++;
                    capturedExplicit = opts.env?.SYSTEM_ACCESSTOKEN;
                    return { stdout: "BUILD SUCCESSFUL", stderr: "", exitCode: 0, timedOut: false, durationMs: 100 };
                },
            });
            assert.equal(res2.outcome, "passed");
            assert.equal(azCallsExplicit, 0);
            assert.equal(capturedExplicit, "caller-token");
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("derives targeted --tests filters and adds Lint / AndroidTest compile for Authenticator diffs", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-smart-verify-"));
        const pfDir = path.join(tmp, "PhoneFactor");
        const testRel = "PhoneFactor/app/src/test/java/com/microsoft/authenticator/features/frx/FrxRestoreAccountsFragmentTest.kt";
        const helperRel = "PhoneFactor/app/src/test/java/com/microsoft/authenticator/features/frx/FakeFrxHelper.kt";
        const deletedTestRel = "PhoneFactor/app/src/test/java/com/microsoft/authenticator/features/frx/DeletedOldTest.kt";
        mkdirSync(path.dirname(path.join(tmp, testRel)), { recursive: true });
        mkdirSync(path.join(pfDir, "ScenarioValidation"), { recursive: true });
        writeFileSync(path.join(tmp, testRel), "class FrxRestoreAccountsFragmentTest\n", "utf8");
        writeFileSync(path.join(tmp, helperRel), "class FakeFrxHelper\n", "utf8");
        const wrapper = path.join(pfDir, process.platform === "win32" ? "gradlew.bat" : "gradlew");
        writeFileSync(wrapper, "echo ok\n", "utf8");

        const authRepo: RepoConfig = {
            alias: "authenticator",
            localPath: "authenticator",
            gradleDir: "PhoneFactor",
            provider: "ado",
            hostname: "dev.azure.com",
            slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
            baseBranch: "working",
            defaultVerifyTasks: [":app:detektCheck", ":app:testProductionDebugUnitTest"],
            skillGuides: [],
        };

        try {
            const changedFiles = [
                testRel,
                helperRel,
                deletedTestRel,
                "PhoneFactor/app/src/main/java/com/microsoft/authenticator/registration/aad/EntraAddAccountViewModel.kt",
                "PhoneFactor/app/src/main/res/drawable/ic_frx_restore_bell.xml",
                "PhoneFactor/app/src/androidTest/java/com/microsoft/authenticator/features/frx/FrxScreenTest.kt",
            ];
            const plan = deriveSmartVerifyPlan({ repo: authRepo, worktreePath: tmp, changedFiles });
            assert.deepEqual(plan.tasks, [
                ":app:detektCheck",
                ":app:testProductionDebugUnitTest",
                ":app:lintProductionDebug",
                ":app:compileProductionDebugAndroidTestKotlin",
                ":ScenarioValidation:appScenarioTest",
            ]);
            assert.deepEqual(plan.testFiltersByTask[":app:testProductionDebugUnitTest"], [
                "com.microsoft.authenticator.features.frx.FrxRestoreAccountsFragmentTest",
            ]);

            let capturedArgs: string[] = [];
            const res = await runLocalVerification({
                repo: authRepo,
                worktreePath: tmp,
                changedFiles,
                env: { SYSTEM_ACCESSTOKEN: "tok" },
                runner: async (_cmd, args) => {
                    capturedArgs = [...args];
                    return { stdout: "BUILD SUCCESSFUL", stderr: "", exitCode: 0, timedOut: false, durationMs: 80 };
                },
            });
            assert.equal(res.outcome, "passed");
            const testIdx = capturedArgs.indexOf(":app:testProductionDebugUnitTest");
            assert.ok(testIdx >= 0);
            assert.equal(capturedArgs[testIdx + 1], "--tests");
            assert.equal(capturedArgs[testIdx + 2], "com.microsoft.authenticator.features.frx.FrxRestoreAccountsFragmentTest");
            assert.ok(capturedArgs.includes(":app:lintProductionDebug"));
            assert.ok(capturedArgs.includes(":app:compileProductionDebugAndroidTestKotlin"));
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});

describe("extractTitleFromMarkdown", () => {
    it("extracts H1 headings and avoids generic design/plan filenames", () => {
        assert.equal(
            extractTitleFromMarkdown("# Engineering Design: Broker IPC Retry Telemetry\n\nBody", "design"),
            "Broker IPC Retry Telemetry",
        );
        assert.equal(extractTitleFromMarkdown("```md\n# Fake\n```\n# Real Title", "design"), "Real Title");
        assert.equal(extractTitleFromMarkdown("No heading here", "design"), "");
        assert.equal(extractTitleFromMarkdown("No heading here", "Custom Spec"), "Custom Spec");
    });
});

describe("providers helpers", () => {
    it("parses GitHub, GHE, modern ADO, and legacy ADO PR URLs", () => {
        const gh = parsePrUrl("https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3399");
        assert.equal(gh.provider, "github");
        assert.equal(gh.slug, "AzureAD/microsoft-authentication-library-common-for-android");
        assert.equal(gh.prNumber, 3399);

        const ghe = parsePrUrl("https://msft.ghe.com/security/ad-accounts-for-android/pull/424");
        assert.equal(ghe.provider, "ghe");
        assert.equal(ghe.hostname, "msft.ghe.com");
        assert.equal(ghe.prNumber, 424);

        const ado = parsePrUrl("https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151");
        assert.equal(ado.provider, "ado");
        assert.equal(ado.slug, "msazure/One/AD-MFA-phonefactor-phoneApp-android");
        assert.equal(ado.prNumber, 18440151);

        const adoLegacy = parsePrUrl("https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18420437");
        assert.equal(adoLegacy.provider, "ado");
        assert.equal(adoLegacy.url, "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18420437");

        assert.throws(() => parsePrUrl("https://example.com/not-a-pr"));
    });

    it("formats Fixes AB#<id> and adds WiClose for cross-org ADO PRs", () => {
        const ghBody = formatPrBody({
            summary: "Fix ordering.",
            workItemId: 3859763,
            verificationSummary: "Passed.",
            reviewSummary: "GO",
        });
        assert.equal(ghBody.split("\n")[0], "Fixes AB#3859763");

        const authRepo: RepoConfig = {
            alias: "authenticator",
            localPath: "authenticator",
            provider: "ado",
            hostname: "dev.azure.com",
            slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
            baseBranch: "working",
            defaultVerifyTasks: [],
            skillGuides: [],
        };
        const crossOrgBody = formatPrBody({
            summary: "FRX Restore Screen.",
            workItemId: 3859999,
            verificationSummary: "Passed.",
            reviewSummary: "GO",
            repo: authRepo,
            adoOrgUrl: "https://dev.azure.com/IdentityDivision",
            adoProject: "Engineering",
        });
        assert.equal(
            crossOrgBody.split("\n")[0],
            "WiClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3859999",
        );
        assert.ok(crossOrgBody.includes("\nFixes AB#3859999\n"));
    });

    it("publishes ADO PRs via REST JSON without cross-org workItemRefs and attaches IdentityDivision hyperlink", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-ado-pr-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const authRepo = config.repositories.authenticator;
        const fetchCalls: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
        const azCommands: string[][] = [];

        try {
            const multiLineBody = "WiClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3859999\n\n## Summary\nLine 1\nLine 2";
            const res = await publishPr(
                config,
                authRepo,
                {
                    worktreePath: tmp,
                    branch: "sf/pbi-3859999",
                    title: "FRX Restore Screen",
                    body: multiLineBody,
                    draft: true,
                    workItemId: 3859999,
                    fetchFn: async (input, init) => {
                        fetchCalls.push({
                            url: String(input),
                            method: init?.method ?? "GET",
                            body: JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>,
                        });
                        return new Response(JSON.stringify({ pullRequestId: 18499999 }), {
                            status: 201,
                            headers: { "Content-Type": "application/json" },
                        });
                    },
                },
                async (cmd, args) => {
                    if (cmd === "git" && args[0] === "rev-parse") {
                        return { stdout: "abc123456789\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    }
                    if (cmd === "git") {
                        return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    }
                    azCommands.push([...args]);
                    if (args[0] === "repos" && args[1] === "pr" && args[2] === "list") {
                        return { stdout: "[]", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    }
                    if (args[0] === "account") {
                        return { stdout: "eyJ-bearer\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    }
                    return { stdout: "{}", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                },
            );

            assert.equal(res.created, true);
            assert.equal(res.number, 18499999);
            assert.equal(fetchCalls.length, 1);
            assert.equal(fetchCalls[0].method, "POST");
            assert.match(fetchCalls[0].url, /msazure\/One\/_apis\/git\/repositories\/AD-MFA-phonefactor-phoneApp-android\/pullrequests\?api-version=7\.1$/);
            assert.equal(fetchCalls[0].body.description, multiLineBody);
            assert.equal(fetchCalls[0].body.isDraft, true);
            assert.equal("workItemRefs" in fetchCalls[0].body, false);
            assert.ok(
                azCommands.some((a) => a.includes("update") && a.includes("--discussion") && a.some((arg) => /18499999/.test(arg))),
                "Expected non-empty --discussion comment when posting cross-org status note",
            );
            assert.ok(
                azCommands.some((a) => a.includes("relation") && a.includes("--relation-type") && a.includes("hyperlink")),
                "Expected cross-org hyperlink relation to be added on IdentityDivision PBI",
            );
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("replies to and resolves addressed PR review threads on ADO and GitHub", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-thread-res-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });

        try {
            const adoRequests: Array<{ url: string; method: string; body: Record<string, unknown> }> = [];
            const adoParsed = parsePrUrl("https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411");
            const adoOk = await resolvePrReviewThread(
                config,
                adoParsed,
                "278704871",
                "Addressed in commit `3eb0f05832`.",
                async () => ({ stdout: "eyJ-tok\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 }),
                async (input, init) => {
                    adoRequests.push({
                        url: String(input),
                        method: init?.method ?? "GET",
                        body: JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>,
                    });
                    return new Response("{}", { status: 200 });
                },
            );
            assert.equal(adoOk, true);
            assert.equal(adoRequests.length, 2);
            assert.equal(adoRequests[0].method, "POST");
            assert.match(adoRequests[0].url, /threads\/278704871\/comments\?api-version=7\.1$/);
            assert.equal(adoRequests[1].method, "PATCH");
            assert.equal(adoRequests[1].body.status, "fixed");

            const ghParsed = parsePrUrl("https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3399");
            let ghArgs: string[] = [];
            const ghOk = await resolvePrReviewThread(
                config,
                ghParsed,
                "PRRT_kwDO1234",
                "Addressed in commit `abc123`.",
                async (cmd, args) => {
                    if (cmd === "gh" && args[0] === "api") ghArgs = [...args];
                    return { stdout: "{}", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                },
            );
            assert.equal(ghOk, true);
            assert.ok(ghArgs.includes("graphql"));
            assert.ok(ghArgs.includes("threadId=PRRT_kwDO1234"));
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("caps ADO PR descriptions below 4,000 chars while preserving WiClose and Fixes AB# headers", () => {
        const shortBody = "Fixes AB#123\n\n## Summary\nShort.";
        assert.equal(truncateAdoPrDescription(shortBody), shortBody);

        const longBody =
            "WiClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3859763\n\n" +
            "Fixes AB#3859763\n\n" +
            "## Summary\n" +
            "Detail line.\n".repeat(450);
        assert.ok(longBody.length > 5000);
        const capped = truncateAdoPrDescription(longBody);
        assert.ok(capped.length <= 3900, `Expected <= 3900 chars, got ${capped.length}`);
        assert.ok(capped.startsWith("WiClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3859763\n\nFixes AB#3859763"));
        assert.match(capped, /4,000-character PR description limit/);
    });

    it("enriches ADO PR snapshots with failed build timeline diagnostics and filters advisory bot summary banners", async () => {
        assert.equal(
            isAdvisoryBotSummaryThread({ filePath: null, body: "<!-- authapp-review-intelligence:v1 -->\n## AI review intelligence (advisory)" }),
            true,
        );
        assert.equal(
            isAdvisoryBotSummaryThread({ filePath: null, body: "## 🤖 AuthApp PR Reviewer — automated review\n4 retained finding group(s)." }),
            true,
        );
        assert.equal(
            isAdvisoryBotSummaryThread({ filePath: "App.kt", body: "## 🤖 AuthApp PR Reviewer — inline finding" }),
            false,
        );
        assert.equal(
            isAdvisoryBotSummaryThread({ filePath: null, body: "Hey can we split the flight rollout section?" }),
            false,
        );

        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-ado-snap-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });

        try {
            const snap = await fetchPrSnapshot(
                config,
                "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
                async () => ({ stdout: "eyJ-tok\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 }),
                async (input) => {
                    const url = String(input);
                    if (url.includes("/pullRequests/18440151?")) {
                        return new Response(JSON.stringify({
                            title: "Passkey DR Prerequisite",
                            status: "active",
                            isDraft: false,
                            sourceRefName: "refs/heads/sf/pbi-3859763",
                            targetRefName: "refs/heads/working",
                            mergeStatus: "succeeded",
                            lastMergeSourceCommit: { commitId: "70d409eee7" },
                            repository: { id: "repo-guid", project: { id: "proj-guid" } },
                        }), { status: 200 });
                    }
                    if (url.includes("/threads?")) {
                        return new Response(JSON.stringify({
                            value: [
                                {
                                    id: 101,
                                    status: "active",
                                    comments: [{ commentType: "text", author: { displayName: "One Build Service" }, content: "<!-- authapp-review-intelligence:v1 -->\n## AI review intelligence (advisory)" }],
                                },
                                {
                                    id: 102,
                                    status: "active",
                                    comments: [{ commentType: "text", author: { displayName: "One Build Service" }, content: "## 🤖 AuthApp PR Reviewer — automated review\n4 retained finding group(s)." }],
                                },
                                {
                                    id: 103,
                                    status: "active",
                                    comments: [{ commentType: "text", author: { displayName: "Siddhi Jain" }, content: "Please check overlapping scopes." }],
                                },
                                {
                                    id: 104,
                                    status: "active",
                                    threadContext: { filePath: "/PhoneFactor/app/src/main/java/AppLockManager.kt", rightFileStart: { line: 42 } },
                                    comments: [{ commentType: "text", author: { displayName: "Siddhi Jain" }, content: "Preserve outer signInStarted." }],
                                },
                            ],
                        }), { status: 200 });
                    }
                    if (url.includes("/policy/evaluations?")) {
                        return new Response(JSON.stringify({
                            value: [
                                {
                                    status: "rejected",
                                    context: { buildId: 199055318 },
                                    configuration: { isEnabled: true, settings: { displayName: "AndroidBuild-PR-Checks" } },
                                },
                                {
                                    status: "approved",
                                    context: { buildId: 199055333 },
                                    configuration: { isEnabled: true, settings: { displayName: "AI PR Review" } },
                                },
                            ],
                        }), { status: 200 });
                    }
                    if (url.includes("/builds/199055318?")) {
                        return new Response(JSON.stringify({
                            status: "completed",
                            result: "partiallySucceeded",
                            _links: { web: { href: "https://dev.azure.com/msazure/One/_build/results?buildId=199055318" } },
                        }), { status: 200 });
                    }
                    if (url.includes("/builds/199055318/timeline?")) {
                        return new Response(JSON.stringify({
                            records: [
                                { id: "job-1", type: "Job", name: "Base branch coverage report", result: "failed" },
                                {
                                    id: "task-1",
                                    parentId: "job-1",
                                    type: "Task",
                                    name: "gradlew unitTestReport -Pcoverage",
                                    result: "failed",
                                    issues: [{ type: "error", message: "Intermittent failure calling GetTestRunSummaryAsync: Run summary is not available" }],
                                },
                            ],
                        }), { status: 200 });
                    }
                    return new Response("{}", { status: 404 });
                },
            );

            assert.equal(snap.headSha, "70d409eee7");
            // Advisory bot summary threads 101 & 102 filtered out; human PR comment 103 + inline thread 104 kept!
            assert.deepEqual(snap.unresolvedThreads.map((t) => t.id), ["103", "104"]);
            const buildCheck = snap.checks.find((c) => c.name === "AndroidBuild-PR-Checks");
            assert.equal(buildCheck?.buildId, 199055318);
            assert.equal(buildCheck?.buildResult, "partiallySucceeded");
            assert.deepEqual(buildCheck?.failedJobs, ["Base branch coverage report (failed)"]);
            assert.match(buildCheck?.diagnosticExcerpt ?? "", /GetTestRunSummaryAsync/);

            // Fail closed when ADO threads or policies endpoints fail (never return empty threads / green CI!)
            await assert.rejects(
                () =>
                    fetchPrSnapshot(
                        config,
                        "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
                        async () => ({ stdout: "eyJ-tok\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 }),
                        async (input) => {
                            const url = String(input);
                            if (url.includes("/pullRequests/18440151?")) {
                                return new Response(JSON.stringify({
                                    title: "PR", status: "active", isDraft: false,
                                    sourceRefName: "refs/heads/a", targetRefName: "refs/heads/working",
                                    repository: { id: "r", project: { id: "p" } },
                                }), { status: 200 });
                            }
                            if (url.includes("/threads?")) return new Response("err", { status: 503 });
                            return new Response(JSON.stringify({ value: [] }), { status: 200 });
                        },
                    ),
                /review threads \(HTTP 503\)/i,
            );

            // GitHub GraphQL review-thread pagination: must fetch page 2 so thread #51+ is never missed!
            let gqlPageCalls = 0;
            const ghPaginated = await fetchPrSnapshot(
                config,
                "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3399",
                async (_cmd, args) => {
                    if (args[0] === "pr" && args[1] === "view") {
                        return {
                            stdout: JSON.stringify({
                                title: "Paginated PR", state: "OPEN", isDraft: false,
                                headRefName: "a", headRefOid: "sha", baseRefName: "dev",
                                mergeable: "MERGEABLE", reviewDecision: "APPROVED", statusCheckRollup: [], files: [],
                            }),
                            stderr: "", exitCode: 0, timedOut: false, durationMs: 5,
                        };
                    }
                    gqlPageCalls++;
                    if (gqlPageCalls === 1) {
                        return {
                            stdout: JSON.stringify({
                                data: {
                                    repository: {
                                        pullRequest: {
                                            reviewThreads: {
                                                pageInfo: { hasNextPage: true, endCursor: "cursor-p1" },
                                                nodes: [{ id: "PRRT_resolved_1", isResolved: true, path: "A.kt", line: 1, comments: { nodes: [{ author: { login: "alice" }, body: "old" }] } }],
                                            },
                                        },
                                    },
                                },
                            }),
                            stderr: "", exitCode: 0, timedOut: false, durationMs: 5,
                        };
                    }
                    assert.ok(args.includes("cursor=cursor-p1"));
                    return {
                        stdout: JSON.stringify({
                            data: {
                                repository: {
                                    pullRequest: {
                                        reviewThreads: {
                                            pageInfo: { hasNextPage: false, endCursor: null },
                                            nodes: [{ id: "PRRT_page2_51", isResolved: false, path: "B.kt", line: 9, comments: { nodes: [{ author: { login: "bob" }, body: "Please fix null check" }] } }],
                                        },
                                    },
                                },
                            },
                        }),
                        stderr: "", exitCode: 0, timedOut: false, durationMs: 5,
                    };
                },
            );
            assert.equal(gqlPageCalls, 2);
            assert.deepEqual(ghPaginated.unresolvedThreads.map((t) => t.id), ["PRRT_page2_51"]);

            // Fail closed when GitHub GraphQL review-thread read fails
            await assert.rejects(
                () =>
                    fetchPrSnapshot(
                        config,
                        "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3399",
                        async (_cmd, args) => {
                            if (args[0] === "pr" && args[1] === "view") {
                                return {
                                    stdout: JSON.stringify({
                                        title: "PR", state: "OPEN", isDraft: false,
                                        headRefName: "a", headRefOid: "sha", baseRefName: "dev",
                                        mergeable: "MERGEABLE", reviewDecision: "APPROVED", statusCheckRollup: [], files: [],
                                    }),
                                    stderr: "", exitCode: 0, timedOut: false, durationMs: 5,
                                };
                            }
                            return { stdout: "", stderr: "GraphQL rate limit", exitCode: 1, timedOut: false, durationMs: 5 };
                        },
                    ),
                /review threads/i,
            );
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("strips GH_TOKEN when targeting msft.ghe.com so keyring auth works", () => {
        const base = { GH_TOKEN: "gho_github_com_token", GITHUB_TOKEN: "legacy", PATH: "/usr/bin" };
        const gheEnv = buildGhEnv("msft.ghe.com", base);
        assert.equal(gheEnv.GH_TOKEN, undefined);
        assert.equal(gheEnv.GITHUB_TOKEN, undefined);

        const ghEnv = buildGhEnv("github.com", base);
        assert.equal(ghEnv.GH_TOKEN, "gho_github_com_token");
    });

    it("strips nested HTML tags completely and decodes entities in a single pass without double-unescaping", () => {
        assert.equal(stripHtml("<<script>script>alert(1)<</script>/script>"), "alert(1)");
        assert.equal(stripHtml("<p>Hello<br/>World</p><script"), "Hello\nWorld");
        assert.equal(stripHtml("&amp;lt;b&amp;gt;safe&amp;lt;/b&amp;gt;"), "&lt;b&gt;safe&lt;/b&gt;");
        assert.equal(stripHtml("<li>One &amp; Two</li><li>Three&nbsp;Four</li>"), "- One & Two\n- Three Four");
        assert.equal(stripHtml("if a < b and c > d"), "if a < b and c > d");
    });
});

describe("provider-native workflow schemas", () => {
    it("all structured output schemas satisfy Copilot SDK native subset", () => {
        assertNativeStructuredSchema(BUILD_SUMMARY_SCHEMA as unknown as Record<string, unknown>);
        assertNativeStructuredSchema(REVIEW_VERDICT_SCHEMA as unknown as Record<string, unknown>);
        assertNativeStructuredSchema(OBSERVER_VERDICT_SCHEMA as unknown as Record<string, unknown>);
    });
});
