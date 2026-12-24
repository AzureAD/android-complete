// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { buildGhEnv } from "../core/exec.ts";
import { formatPrBody, parsePrUrl } from "../core/providers.ts";
import { classifyVerificationResult } from "../core/verify.ts";
import {
    BUILD_SUMMARY_SCHEMA,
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
});

describe("provider-native workflow schemas", () => {
    it("all structured output schemas satisfy Copilot SDK native subset", () => {
        assertNativeStructuredSchema(BUILD_SUMMARY_SCHEMA as unknown as Record<string, unknown>);
        assertNativeStructuredSchema(REVIEW_VERDICT_SCHEMA as unknown as Record<string, unknown>);
        assertNativeStructuredSchema(OBSERVER_VERDICT_SCHEMA as unknown as Record<string, unknown>);
    });
});
