// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import type { RepoConfig } from "../core/config.ts";
import { buildGhEnv } from "../core/exec.ts";
import { formatPrBody, parsePrUrl, stripHtml } from "../core/providers.ts";
import {
    classifyVerificationResult,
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

    it("formats Fixes AB#<id> on its own line with no trailing punctuation", () => {
        const body = formatPrBody({
            summary: "Fix ordering.",
            workItemId: 3859763,
            verificationSummary: "Passed.",
            reviewSummary: "GO",
        });
        assert.equal(body.split("\n")[0], "Fixes AB#3859763");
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
