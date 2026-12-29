// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import test from "node:test";
import {
    maxFixIterations,
    parseDesignOutput,
    parseEvidenceOutput,
    parseReviewOutput,
    readyRecommendation,
    runDesignFeature,
    splitMarkdownAndMetadata,
    validateDesign,
    validateEvidence,
    validateStage0,
    workflowDefinition,
} from "./workflow.mjs";

const revA = "0123456789abcdef0123456789abcdef01234567";
const revB = "fedcba9876543210fedcba9876543210fedcba98";

function baseArgs(overrides = {}) {
    return {
        stage0: {
            title: "Retry-After Backoff Compliance",
            revision: "rev-1",
            approval: {
                approvedRevision: "rev-1",
                approvedBy: "engineer@contoso.com",
                reference: "ado://feature/123#rev-1",
            },
            requirements: [
                { id: "R1", text: "Honor HTTP Retry-After headers on 429 and 503 responses." },
                { id: "R2", text: "Guard new throttling behavior behind a default-off feature flag." },
            ],
            blockingUnknowns: [],
            designTasks: [
                { id: "DT1", text: "Define bounded in-memory throttle cache capacity and eviction policy." },
            ],
        },
        sourceManifest: [
            { repository: "common", revision: revA },
            { repository: "broker", revision: revB },
        ],
        ...overrides,
    };
}

function makeCtx(args, handler) {
    const calls = [];
    const phases = [];
    const logs = [];
    return {
        calls,
        phases,
        logs,
        ctx: {
            args,
            log: (msg) => logs.push(msg),
            phase: (title, detail) => phases.push({ title, detail }),
            step: async (_key, fn) => fn(),
            agent: async (prompt, options = {}) => {
                calls.push({ label: options.label || "", prompt });
                return handler(options.label || "", prompt, calls.length);
            },
        },
    };
}

const sampleEvidenceJson = {
    status: "verified",
    summary: "Verified HTTP response parsing and flight providers in common and broker.",
    verifiedRepos: [
        { repository: "common", revision: revA },
        { repository: "broker", revision: revB },
    ],
    blockingReason: null,
    evidenceMarkdown: [
        "## Verified Pins",
        `- common: \`${revA}\``,
        `- broker: \`${revB}\``,
        "",
        "## Findings",
        "- `common:OAuth2Client.java:100-145`: Parses HTTP status codes and headers.",
        "- `broker:FlightProvider.kt:20-50`: Exposes default-off boolean flight flags.",
    ].join("\n"),
};

const sampleDesignJson = {
    title: "Retry-After Backoff Compliance",
    summary: "Honor HTTP Retry-After headers with bounded LRU state gated behind a default-off flight.",
    designMarkdown: [
        "# Retry-After Backoff Compliance",
        "",
        "## Problem & Goals",
        "Honor eSTS Retry-After headers on 429/503 responses (R1) behind a default-off flight (R2).",
        "",
        "## Architecture & Data Flow",
        "HttpResponse -> RetryAfterParser -> BoundedThrottleCache (LRU max 256 entries) -> OAuth2Client.",
        "",
        "## Telemetry & Feature Flags",
        "- Flag `enable_retry_after_backoff` defaults OFF in `broker` and `common`.",
    ].join("\n"),
    briefMarkdown: "# Executive Brief\n\nAdd default-off Retry-After handling across common and broker with bounded LRU state.",
    targetRepos: ["common", "broker"],
    assumptions: ["Clock skew under 5 seconds is acceptable for delta-seconds headers."],
    openDecisions: ["Confirm telemetry event name with OCE dashboard owner."],
    blockingUnknowns: [],
    featureFlags: [
        { name: "enable_retry_after_backoff", repo: "common", purpose: "Gate Retry-After throttling", defaultState: "off" },
    ],
};

test("workflowDefinition exposes expected metadata and phases", () => {
    assert.equal(workflowDefinition.meta.name, "design-feature");
    assert.equal(workflowDefinition.meta.phases.length, 5);
    assert.equal(maxFixIterations, 2);
});

test("happy-path Markdown-first design reaches GO in one review round with zero repair loops", async () => {
    const { ctx, calls } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author") return sampleDesignJson;
        if (label === "Independent design reviewer") {
            return {
                verdict: "GO",
                summary: "Design is well-grounded, compatible, and satisfies R1, R2, and DT1.",
                findings: [],
                reviewMarkdown: "All requirements verified against pinned evidence.",
            };
        }
        throw new Error(`Unexpected label: ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, readyRecommendation);
    assert.equal(packet.verdict, "GO");
    assert.equal(packet.humanApproval, "pending");
    assert.equal(packet.fixIterations, 0);
    assert.equal(packet.reviews.length, 1);
    assert.equal(packet.reviews[0].pass, true);
    assert.equal(packet.evidence.status, "verified");
    assert.ok(packet.evidence.summaryMarkdown.includes("OAuth2Client.java"));
    assert.equal(packet.design.title, "Retry-After Backoff Compliance");
    assert.deepEqual(packet.design.targetRepos, ["common", "broker"]);
    assert.equal(packet.design.featureFlags.length, 1);
    assert.equal(packet.pairedDocuments.detailedDesignMarkdown, packet.design.markdown);
    assert.equal(packet.pairedDocuments.humanReviewBriefMarkdown, packet.design.briefMarkdown);
    assert.deepEqual(calls.map((c) => c.label), [
        "Repository evidence",
        "Design author",
        "Independent design reviewer",
    ]);
});

test("independent reviewer blocking finding triggers revision and reaches GO", async () => {
    let reviewCount = 0;
    const { ctx, calls } = makeCtx(baseArgs(), (label, prompt) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author") return sampleDesignJson;
        if (label === "Independent design reviewer") {
            reviewCount++;
            if (reviewCount === 1) {
                return {
                    verdict: "REVISE",
                    summary: "Missing HTTP-date parsing fallback and negative delta handling.",
                    findings: [
                        {
                            severity: "blocking",
                            area: "Error Handling",
                            issue: "Does not specify behavior for malformed or past HTTP-date Retry-After headers.",
                            recommendation: "Clamp past dates to 0s and ignore unparseable headers without throwing.",
                        },
                    ],
                };
            }
            return { verdict: "GO", summary: "Blocking finding resolved cleanly.", findings: [] };
        }
        if (label === "Design revision") {
            assert.ok(prompt.includes("malformed or past HTTP-date"));
            return {
                ...sampleDesignJson,
                designMarkdown: `${sampleDesignJson.designMarkdown}\n\n## Error Handling & Edge Cases\nClamp past HTTP-date values to 0s and ignore malformed headers.\n`,
            };
        }
        throw new Error(`Unexpected label: ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, readyRecommendation);
    assert.equal(packet.fixIterations, 1);
    assert.equal(packet.reviews.length, 2);
    assert.equal(packet.reviews[0].verdict, "REVISE");
    assert.equal(packet.reviews[1].verdict, "GO");
    assert.ok(packet.reviews[0].candidate.markdown !== packet.reviews[1].candidate.markdown);
    assert.ok(packet.design.markdown.includes("Clamp past HTTP-date"));
    assert.deepEqual(calls.map((c) => c.label), [
        "Repository evidence",
        "Design author",
        "Independent design reviewer",
        "Design revision",
        "Independent design reviewer",
    ]);
});

test("exhausting 2-round revision budget ends in NO-GO / Needs clarification", async () => {
    const { ctx, calls } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author" || label === "Design revision") return sampleDesignJson;
        if (label === "Independent design reviewer") {
            return {
                verdict: "REVISE",
                summary: "IPC contract break still unresolved.",
                findings: ["Blocking: IPC response breaks legacy OneAuth callers."],
            };
        }
        throw new Error(`Unexpected label: ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, "Needs clarification");
    assert.equal(packet.verdict, "NO-GO");
    assert.equal(packet.fixIterations, 2);
    assert.equal(packet.reviews.length, 3);
    assert.equal(calls.filter((c) => c.label === "Design revision").length, 2);
    assert.equal(calls.filter((c) => c.label === "Independent design reviewer").length, 3);
});

test("blocked evidence fails closed without invoking design author or reviewer", async () => {
    const { ctx, calls } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") {
            return {
                status: "blocked",
                summary: "Required broker checkout is missing.",
                verifiedRepos: [{ repository: "common", revision: revA }],
                blockingReason: "Repository broker is not checked out at the pinned commit.",
                evidenceMarkdown: "## Blocked\nBroker checkout missing.",
            };
        }
        throw new Error(`Should not call ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, "Blocked");
    assert.equal(packet.verdict, "NO-GO");
    assert.equal(packet.evidence.status, "blocked");
    assert.equal(packet.design, null);
    assert.equal(packet.reviews.length, 0);
    assert.deepEqual(calls.map((c) => c.label), ["Repository evidence"]);
});

test("invalid Stage 0 fails closed before any agent calls", async () => {
    const badArgs = baseArgs({
        stage0: {
            title: "Unapproved",
            revision: "rev-2",
            approval: { approvedRevision: "rev-1", approvedBy: "eng", reference: "ref" },
            requirements: [{ id: "R1", text: "Do thing" }],
            blockingUnknowns: ["Missing security sign-off"],
        },
    });
    assert.ok(validateStage0(badArgs).length >= 2);
    const { ctx, calls } = makeCtx(badArgs, () => {
        throw new Error("Must not call any agent on invalid Stage 0");
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, "Blocked");
    assert.equal(packet.design, null);
    assert.equal(calls.length, 0);
});

test("continuation reuses verified evidence and prior design Markdown directly via Design revision", async () => {
    const args = baseArgs({
        continuation: {
            evidence: {
                status: "verified",
                summary: "Cached evidence",
                summaryMarkdown: "## Verified Pins\n- common\n- broker\nVerified OAuth2Client.",
                verifiedRepos: [{ repository: "common", revision: revA }, { repository: "broker", revision: revB }],
                blockingReason: null,
            },
            design: {
                title: "Prior Design",
                summary: "Prior summary",
                markdown: "# Prior Design\n\nExisting architecture.",
                briefMarkdown: "# Prior Brief\n\nSummary.",
                targetRepos: ["common"],
                assumptions: [],
                openDecisions: [],
                blockingUnknowns: [],
                featureFlags: [],
            },
        },
    });
    const { ctx, calls } = makeCtx(args, (label, prompt) => {
        if (label === "Design revision") {
            assert.ok(prompt.includes("Existing architecture."));
            return {
                ...sampleDesignJson,
                designMarkdown: "# Updated Design\n\nRefined architecture from prior draft.",
            };
        }
        if (label === "Independent design reviewer") {
            return { verdict: "GO", summary: "Looks good.", findings: [] };
        }
        throw new Error(`Unexpected label: ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, readyRecommendation);
    assert.deepEqual(calls.map((c) => c.label), ["Design revision", "Independent design reviewer"]);
    assert.ok(packet.design.markdown.includes("Refined architecture"));
});

test("forgiving Markdown/JSON parsing accepts plain Markdown with optional trailing metadata and never fails on brief length", async () => {
    const hugeBrief = "# Huge Executive Brief\n\n" + "Detailed narrative sentence for human reviewers. ".repeat(500);
    const plainEvidence = [
        "## Verified Repository Pins",
        `- common: ${revA}`,
        "",
        "## Architecture",
        "- `common:TokenCache.java:10-40`: Stores refresh tokens.",
        "",
        "```json",
        JSON.stringify({ status: "verified", summary: "Plain markdown evidence" }),
        "```",
    ].join("\n");

    const plainDesign = [
        "# Plain Markdown Design",
        "",
        "## Problem & Goals",
        "Keep things simple and readable.",
        "",
        "```json",
        JSON.stringify({ briefMarkdown: hugeBrief, targetRepos: ["common"] }),
        "```",
    ].join("\n");

    const { ctx } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return plainEvidence;
        if (label === "Design author") return plainDesign;
        if (label === "Independent design reviewer") return "Verdict: GO\n\nClean, well-structured Markdown design.";
        throw new Error(`Unexpected label: ${label}`);
    });

    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, readyRecommendation);
    assert.equal(packet.evidence.summary, "Plain markdown evidence");
    assert.ok(packet.design.markdown.includes("# Plain Markdown Design"));
    assert.equal(packet.design.briefMarkdown, hugeBrief.trim());
    assert.deepEqual(packet.design.targetRepos, ["common"]);
    assert.deepEqual(packet.design.featureFlags, []);
});

test("parsers handle edge cases: blocking findings override GO verdict, empty review fails closed, legacy sections normalize", () => {
    const split = splitMarkdownAndMetadata("# Doc\nBody\n```json\n{\"title\":\"T\"}\n```");
    assert.equal(split.markdown, "# Doc\nBody");
    assert.deepEqual(split.data, { title: "T" });

    const ev = parseEvidenceOutput("Just plain markdown findings with no JSON block.", [{ repository: "common", revision: revA }]);
    assert.equal(ev.status, "verified");
    assert.ok(ev.summaryMarkdown.includes("Just plain markdown"));
    assert.equal(ev.verifiedRepos.length, 1);

    const legacyDesign = parseDesignOutput({
        sections: { problemAndScope: "Legacy problem text", testsAndEvals: "Legacy tests text" },
    }, { title: "Legacy Feature" });
    assert.ok(legacyDesign.markdown.includes("Legacy problem text"));
    assert.ok(legacyDesign.markdown.includes("Legacy tests text"));

    const conflictingReview = parseReviewOutput({
        verdict: "GO",
        findings: [{ severity: "blocking", issue: "Real safety bug" }],
    });
    assert.equal(conflictingReview.verdict, "REVISE");
    assert.equal(conflictingReview.pass, false);

    const suggestionOnlyReview = parseReviewOutput({
        verdict: "GO",
        findings: [{ severity: "suggestion", issue: "Could add a diagram" }],
    });
    assert.equal(suggestionOnlyReview.verdict, "GO");
    assert.equal(suggestionOnlyReview.pass, true);

    const emptyReview = parseReviewOutput("");
    assert.equal(emptyReview.verdict, "NO-GO");
    assert.equal(emptyReview.pass, false);
    assert.equal(emptyReview.unparseable, true);
});

test("parseEvidenceOutput and validateEvidence preserve explicit verification failures and never promote unverified repos", async () => {
    const manifest = [
        { repository: "common", revision: revA },
        { repository: "broker", revision: revB },
    ];

    const soleFailure = parseEvidenceOutput({
        sourceVerification: [{ repository: "common", revision: revA, verified: false, rationale: "checkout missing" }],
        references: [{ id: "ref-1", repository: "common", path: "OAuth2Client.java", locator: "1-20" }],
    }, manifest);
    assert.equal(soleFailure.status, "blocked");
    assert.deepEqual(soleFailure.verifiedRepos, []);
    assert.deepEqual(soleFailure.unverifiedRepos, ["common"]);
    assert.match(soleFailure.blockingReason, /common/);
    assert.match(soleFailure.blockingReason, /checkout missing/);
    assert.match(soleFailure.summaryMarkdown, /Unverified/);
    assert.doesNotMatch(soleFailure.summaryMarkdown, /\*\*common@.*?\*\*:\s*Verified\b/);
    assert.ok(validateEvidence(soleFailure).length > 0);

    // Idempotent when re-parsed (as lifecycle continuation reuse does)
    const reparsed = parseEvidenceOutput(soleFailure, manifest);
    assert.equal(reparsed.status, "blocked");
    assert.deepEqual(reparsed.verifiedRepos, []);
    assert.deepEqual(reparsed.unverifiedRepos, ["common"]);

    // Mixed verified + unverified strips unverified repo even if listed with @rev in verifiedRepos
    const mixedFailure = parseEvidenceOutput({
        status: "verified",
        verifiedRepos: ["common", `broker@${revB.slice(0, 8)}`],
        sourceVerification: [
            { repository: "common", revision: revA, verified: true },
            { repository: "broker", revision: revB, verified: false, reason: "dirty worktree" },
        ],
        evidenceMarkdown: "## Findings\nChecked common; broker failed.",
    }, manifest);
    assert.equal(mixedFailure.status, "blocked");
    assert.deepEqual(mixedFailure.verifiedRepos, ["common"]);
    assert.deepEqual(mixedFailure.unverifiedRepos, ["broker"]);
    assert.match(mixedFailure.blockingReason, /broker \(dirty worktree\)/);
    assert.ok(validateEvidence(mixedFailure).length > 0);

    // Explicit verified: false inside verifiedRepos or non-verified status string blocks
    const failedStatus = parseEvidenceOutput({
        status: "failed",
        verifiedRepos: [{ repository: "common", verified: false, error: "pin mismatch" }],
        evidenceMarkdown: "## Findings\nPin mismatch.",
    }, manifest);
    assert.equal(failedStatus.status, "blocked");
    assert.deepEqual(failedStatus.verifiedRepos, []);
    assert.deepEqual(failedStatus.unverifiedRepos, ["common"]);

    // validateEvidence rejects unverifiedRepos even if status was forced to "verified"
    assert.ok(validateEvidence({
        status: "verified",
        summaryMarkdown: "## Findings\nSomething",
        verifiedRepos: ["common"],
        unverifiedRepos: ["broker"],
        blockingReason: "",
    }).length > 0);

    // End-to-end: runDesignFeature blocks and skips design author/reviewer
    const { ctx, calls } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") {
            return {
                sourceVerification: [{ repository: "common", revision: revA, verified: false }],
                evidenceMarkdown: "## Findings\nUnable to verify common.",
            };
        }
        throw new Error(`Should not call ${label}`);
    });
    const packet = await runDesignFeature(ctx);
    assert.equal(packet.recommendation, "Blocked");
    assert.equal(packet.verdict, "NO-GO");
    assert.equal(packet.evidence.status, "blocked");
    assert.deepEqual(packet.evidence.verifiedRepos, []);
    assert.deepEqual(packet.evidence.unverifiedRepos, ["common"]);
    assert.equal(packet.design, null);
    assert.deepEqual(calls.map((c) => c.label), ["Repository evidence"]);
});

test("parseReviewOutput fails closed on ambiguous output and reconciles GO with explicit blocking findings", async () => {
    // VERDICT: GO followed by explicit blocking bullets downgrades to REVISE
    for (const bullet of [
        "- Blocking: Missing rollback kill switch.",
        "- [blocking] Missing rollback kill switch.",
        "- **Blocker:** Missing rollback kill switch.",
        "- [critical] Missing rollback kill switch.",
        "- Major: Missing rollback kill switch.",
    ]) {
        const parsed = parseReviewOutput(`VERDICT: GO\n\n${bullet}`);
        assert.equal(parsed.verdict, "REVISE", `expected REVISE for ${bullet}`);
        assert.equal(parsed.pass, false);
        assert.equal(parsed.unparseable, false);
        assert.ok(parsed.findings.some((f) => f.severity === "blocking" && /rollback kill switch/i.test(f.issue)));
    }

    // VERDICT: GO with ## Blocking Findings section downgrades to REVISE
    const headingBlocked = parseReviewOutput("VERDICT: GO\n\n## Blocking Findings\n- Missing default-off flight gate.");
    assert.equal(headingBlocked.verdict, "REVISE");
    assert.equal(headingBlocked.pass, false);
    assert.ok(headingBlocked.findings.some((f) => f.severity === "blocking" && /flight gate/i.test(f.issue)));

    // JSON { verdict: "GO", findings: [] } paired with blocking prose or stricter prose verdict downgrades
    const jsonWithBlockingProse = parseReviewOutput({
        verdict: "GO",
        findings: [],
        reviewMarkdown: "Verdict: GO\n\n- [blocking] Breaks OneAuth IPC compatibility.",
    });
    assert.equal(jsonWithBlockingProse.verdict, "REVISE");
    assert.equal(jsonWithBlockingProse.pass, false);
    assert.ok(jsonWithBlockingProse.findings.some((f) => f.severity === "blocking"));

    const jsonWithStricterProse = parseReviewOutput({
        verdict: "GO",
        findings: [],
        reviewMarkdown: "## Verdict: NO-GO\n\nIncompatible protocol change.",
    });
    assert.equal(jsonWithStricterProse.verdict, "NO-GO");
    assert.equal(jsonWithStricterProse.pass, false);

    // Conflicting verdict & pass fields cannot pass
    const conflictPassFalse = parseReviewOutput({ verdict: "GO", pass: false, findings: [] });
    assert.equal(conflictPassFalse.verdict, "REVISE");
    assert.equal(conflictPassFalse.pass, false);

    const conflictPassTrue = parseReviewOutput({ verdict: "REVISE", pass: true, findings: [] });
    assert.equal(conflictPassTrue.verdict, "REVISE");
    assert.equal(conflictPassTrue.pass, false);

    // Fail closed on missing/unrecognized verdict or malformed fields
    for (const bad of [
        "Looks reasonable overall, double check caching edge cases.",
        "Verdict: MAYBE\n\nNeeds more thought.",
        { summary: "Looks fine", findings: [] },
        { verdict: "MAYBE", findings: [] },
        { verdict: "GO", pass: "yes", findings: [] },
        { verdict: "GO", findings: "none" },
        { verdict: "GO", findings: [{}] },
    ]) {
        const parsed = parseReviewOutput(bad);
        assert.equal(parsed.verdict, "NO-GO");
        assert.equal(parsed.pass, false);
        assert.equal(parsed.unparseable, true);
        assert.ok(parsed.findings.some((f) => f.severity === "blocking"));
    }

    // Valid GO cases remain passing: suggestion-only bullets, summary bullets, trivial None under Blocking Findings, non-review JSON snippet
    const goWithSuggestions = parseReviewOutput([
        "VERDICT: GO",
        "",
        "## Summary",
        "- Preserves OneAuth IPC contract",
        "",
        "## Blocking Findings",
        "- None",
        "",
        "## Suggestions",
        "- Consider adding a sequence diagram",
        "",
        "- [nit] Fix minor typo in heading",
    ].join("\n"));
    assert.equal(goWithSuggestions.verdict, "GO");
    assert.equal(goWithSuggestions.pass, true);
    assert.equal(goWithSuggestions.unparseable, false);
    assert.equal(goWithSuggestions.findings.filter((f) => f.severity === "blocking").length, 0);
    assert.equal(goWithSuggestions.findings.filter((f) => f.severity === "suggestion").length, 2);

    const goWithExampleJson = parseReviewOutput([
        "Verdict: GO",
        "",
        "Example telemetry payload looks good:",
        "```json",
        JSON.stringify({ event: "retry_after_throttled", count: 1 }),
        "```",
    ].join("\n"));
    assert.equal(goWithExampleJson.verdict, "GO");
    assert.equal(goWithExampleJson.pass, true);
    assert.equal(goWithExampleJson.unparseable, false);

    // End-to-end: VERDICT: GO with blocking bullet triggers revision instead of approving
    let round = 0;
    const { ctx: reviseCtx, calls: reviseCalls } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author" || label === "Design revision") return sampleDesignJson;
        if (label === "Independent design reviewer") {
            round++;
            if (round === 1) return "VERDICT: GO\n\n- Blocking: Missing default-off flight rollback note.";
            return "Verdict: GO\n\n- [suggestion] Optional diagram would help.";
        }
        throw new Error(`Unexpected label: ${label}`);
    });
    const revisedPacket = await runDesignFeature(reviseCtx);
    assert.equal(revisedPacket.recommendation, readyRecommendation);
    assert.equal(revisedPacket.fixIterations, 1);
    assert.equal(revisedPacket.reviews[0].verdict, "REVISE");
    assert.equal(revisedPacket.reviews[1].verdict, "GO");
    assert.equal(reviseCalls.filter((c) => c.label === "Design revision").length, 1);

    // End-to-end: verdictless prose fails closed and never approves
    const { ctx: ambiguousCtx } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author" || label === "Design revision") return sampleDesignJson;
        if (label === "Independent design reviewer") return "Interesting design, please review caching details.";
        throw new Error(`Unexpected label: ${label}`);
    });
    const ambiguousPacket = await runDesignFeature(ambiguousCtx);
    assert.equal(ambiguousPacket.recommendation, "Needs clarification");
    assert.equal(ambiguousPacket.verdict, "NO-GO");
    assert.equal(ambiguousPacket.reviews.every((r) => r.unparseable === true), true);
});

test("parseDesignOutput reliably parses raw/fenced JSON with unescaped interior quotes and never silently persists raw JSON or '{' summaries", async () => {
    // Raw JSON with unescaped interior quotes inside designMarkdown (reproduces artifact efe56859 Round 2)
    const rawJsonWithUnescapedQuotes = [
        "{",
        '  "title": "Passkey-only 1st-MFA Registration",',
        '  "summary": "Enables passkey-only registration behind a default-off ECS flight.",',
        '  "targetRepos": ["authenticator"],',
        '  "assumptions": ["Existing telemetry pipeline accepts "passkey" labels."],',
        '  "openDecisions": ["Confirm fallback copy with PM."],',
        '  "blockingUnknowns": ["Verify PasskeyRegistrationUseCase entry point."],',
        '  "featureFlags": [{ "name": "passkey_only_mfa", "repo": "authenticator", "purpose": "Gate flow", "defaultState": "false" }],',
        '  "designMarkdown": "# Engineering Design\\n\\nSpec is marked *"Proposed integration; implementation pending"* and emits (`"true"`, `"false"`, or `{"k": "v"}`).",',
        '  "briefMarkdown": "# Human Review Brief\\n\\nConcise summary for reviewers."',
        "}",
    ].join("\n");

    const parsedRaw = parseDesignOutput(rawJsonWithUnescapedQuotes);
    assert.deepEqual(validateDesign(parsedRaw), []);
    assert.equal(parsedRaw.title, "Passkey-only 1st-MFA Registration");
    assert.equal(parsedRaw.summary, "Enables passkey-only registration behind a default-off ECS flight.");
    assert.ok(parsedRaw.markdown.startsWith("# Engineering Design"));
    assert.ok(parsedRaw.markdown.includes('*"Proposed integration; implementation pending"*'));
    assert.equal(parsedRaw.briefMarkdown, "# Human Review Brief\n\nConcise summary for reviewers.");
    assert.deepEqual(parsedRaw.targetRepos, ["authenticator"]);
    assert.deepEqual(parsedRaw.assumptions, ['Existing telemetry pipeline accepts "passkey" labels.']);
    assert.deepEqual(parsedRaw.openDecisions, ["Confirm fallback copy with PM."]);
    assert.deepEqual(parsedRaw.blockingUnknowns, ["Verify PasskeyRegistrationUseCase entry point."]);
    assert.equal(parsedRaw.featureFlags.length, 1);
    assert.equal(parsedRaw.featureFlags[0].name, "passkey_only_mfa");

    // Fenced JSON design output with embedded backticks and unescaped quotes (reproduces Round 1)
    const fencedDesign = `\`\`\`json\n${rawJsonWithUnescapedQuotes}\n\`\`\``;
    const parsedFenced = parseDesignOutput(fencedDesign);
    assert.deepEqual(validateDesign(parsedFenced), []);
    assert.equal(parsedFenced.title, parsedRaw.title);
    assert.equal(parsedFenced.summary, parsedRaw.summary);
    assert.deepEqual(parsedFenced.targetRepos, ["authenticator"]);

    // Markdown body with an earlier ```json code example PLUS a trailing ```json metadata block
    const mdWithEarlierJsonBlock = [
        "# Feature Design",
        "",
        "## Telemetry Payload",
        "```json",
        '{ "event": "passkey_started", "ok": true }',
        "```",
        "",
        "## Rollout",
        "Default off.",
        "",
        "```json",
        JSON.stringify({
            title: "Feature Design",
            summary: "Adds passkey telemetry.",
            targetRepos: ["authenticator"],
            briefMarkdown: "# Brief\n\nAdds passkey telemetry.",
        }),
        "```",
    ].join("\n");
    const parsedTrailing = parseDesignOutput(mdWithEarlierJsonBlock);
    assert.deepEqual(validateDesign(parsedTrailing), []);
    assert.ok(parsedTrailing.markdown.includes('"event": "passkey_started"'));
    assert.equal(parsedTrailing.summary, "Adds passkey telemetry.");
    assert.deepEqual(parsedTrailing.targetRepos, ["authenticator"]);

    // Corrupted persisted object carrying raw JSON in .markdown is rejected by validateDesign directly
    const corruptedPersisted = {
        title: "Corrupted",
        summary: "{",
        markdown: '{\n  "title": "Corrupted",\n  "designMarkdown": "# Unterminated',
        briefMarkdown: "# Corrupted\n\n{",
        targetRepos: [],
        assumptions: [],
        openDecisions: [],
        blockingUnknowns: [],
        featureFlags: [],
    };
    assert.ok(validateDesign(corruptedPersisted).length > 0);

    // Truncated unparseable raw JSON must fail closed instead of persisting "{" summary or raw JSON markdown
    const truncatedJson = '{\n  "title": "Truncated Design",\n  "summary": "Cut off mid-stream",\n  "designMarkdown": "# Heading\\nPartial body';
    const parsedTruncated = parseDesignOutput(truncatedJson, { title: "Stage 0 Title" });
    assert.notEqual(parsedTruncated.summary, "{");
    assert.equal(parsedTruncated.markdown, "");
    assert.equal(parsedTruncated.briefMarkdown, "");
    assert.ok(validateDesign(parsedTruncated).length > 0);

    // End-to-end: truncated raw JSON from Design author blocks the run instead of persisting corrupted markdown
    const { ctx: truncatedCtx } = makeCtx(baseArgs(), (label) => {
        if (label === "Repository evidence") return sampleEvidenceJson;
        if (label === "Design author") return truncatedJson;
        throw new Error(`Unexpected label: ${label}`);
    });
    const blockedPacket = await runDesignFeature(truncatedCtx);
    assert.equal(blockedPacket.recommendation, "Blocked");
    assert.equal(blockedPacket.verdict, "NO-GO");
    assert.notEqual(blockedPacket.design?.summary, "{");
    assert.equal(blockedPacket.design?.markdown, "");
});

test("parseReviewOutput parses fenced JSON verdicts containing backticks, unescaped interior quotes, and embedded code blocks", () => {
    // Reproduces artifact efe56859 Round 2 fenced JSON review with unescaped quotes inside backtick spans
    const fencedNoGo = [
        "```json",
        "{",
        '  "verdict": "NO-GO",',
        '  "summary": "Cannot approve because `[worker_source_unpinned]` blocks `authenticator/PhoneFactor/**`.",',
        '  "findings": [',
        "    {",
        '      "severity": "blocking",',
        '      "area": "Host Read Guard",',
        '      "issue": "Reads under `authenticator/PhoneFactor/**` fail with `[worker_source_unpinned]`.",',
        '      "recommendation": "Fix gitlink prefix matching in `sources.ts`."',
        "    },",
        "    {",
        '      "severity": "blocking",',
        '      "area": "Design Persistence",',
        '      "issue": "Persisted `DATA.design.summary` is still `"{"`, `briefMarkdown` is still `"# ...\\\\n\\\\n{"`, and arrays are `[]`.",',
        '      "recommendation": "Repair design JSON parsing before persisting."',
        "    }",
        "  ],",
        '  "reviewMarkdown": "## Round 2 Review\\n\\n| Check | Status | Notes |\\n|---|---|---|\\n| Persistence | Blocking | Summary is `"{"` and snippet is `{"verdict": "GO"}` inside prose. |"',
        "}",
        "```",
    ].join("\n");

    const parsed = parseReviewOutput(fencedNoGo);
    assert.equal(parsed.unparseable, false);
    assert.equal(parsed.verdict, "NO-GO");
    assert.equal(parsed.pass, false);
    assert.match(parsed.summary, /\[worker_source_unpinned\]/);
    assert.equal(parsed.findings.length, 2);
    assert.equal(parsed.findings[0].area, "Host Read Guard");
    assert.equal(parsed.findings[1].area, "Design Persistence");
    assert.match(parsed.findings[1].issue, /DATA\.design\.summary/);
    assert.match(parsed.reviewMarkdown, /Round 2 Review/);

    // Fenced JSON with short preamble and trailing note still parses cleanly
    const withPreambleAndEpilogue = [
        "Here is my independent review:",
        "",
        "```json",
        JSON.stringify({
            verdict: "REVISE",
            summary: "Missing telemetry attribution details.",
            findings: [{ severity: "blocking", area: "Telemetry", issue: "Missing flight-off metric.", recommendation: "Document counter." }],
        }, null, 2),
        "```",
        "",
        "Please address before Round 2.",
    ].join("\n");
    const parsedWrapped = parseReviewOutput(withPreambleAndEpilogue);
    assert.equal(parsedWrapped.unparseable, false);
    assert.equal(parsedWrapped.verdict, "REVISE");
    assert.equal(parsedWrapped.pass, false);
    assert.equal(parsedWrapped.findings.length, 1);
    assert.equal(parsedWrapped.findings[0].area, "Telemetry");

    // Truncated / genuinely broken fenced JSON review still fails closed
    const truncatedReview = '```json\n{\n  "verdict": "GO",\n  "summary": "cut off';
    const parsedBroken = parseReviewOutput(truncatedReview);
    assert.equal(parsedBroken.unparseable, true);
    assert.equal(parsedBroken.verdict, "NO-GO");
    assert.equal(parsedBroken.pass, false);
});

test("JSON parsing and design validation fail closed on ambiguous repairs, arbitrary-key truncated JSON, adjacent fences, bounded examples, and corrupted summaries", () => {
    // 1. Truncated JSON with arbitrary first property and short prose preamble before truncated fenced JSON must block
    const arbitraryFirstKeyTruncated = '{"version":1,"title":"Feature","designMarkdown":"# Unfinished';
    const parsedArbitrary = parseDesignOutput(arbitraryFirstKeyTruncated, { title: "Stage 0" });
    assert.equal(parsedArbitrary.markdown, "");
    assert.ok(validateDesign(parsedArbitrary).length > 0);
    assert.ok(validateDesign({ title: "T", summary: "ok", markdown: arbitraryFirstKeyTruncated }).length > 0);

    const preambleTruncatedFence = 'Here is the updated design:\n\n```json\n{"version":1,"title":"Feature","designMarkdown":"# Unfinished';
    const parsedPreambleTruncated = parseDesignOutput(preambleTruncatedFence, { title: "Stage 0" });
    assert.equal(parsedPreambleTruncated.markdown, "");
    assert.ok(validateDesign(parsedPreambleTruncated).length > 0);

    // 2a. Unescaped inline JSON inside multiline review string fails closed (never overwrites verdict to GO);
    // valid escaped inline JSON parses cleanly with NO-GO and findings preserved.
    const multilineReviewWithUnescapedInlineJson = [
        "{",
        '  "verdict": "NO-GO",',
        '  "summary": "Blocking issue found.",',
        '  "findings": [',
        "    {",
        '      "severity": "blocking",',
        '      "area": "Contract",',
        '      "issue": "Design claims {"verdict": "GO", "pass": true} is accepted.",',
        '      "recommendation": "Reject invalid payload."',
        "    }",
        "  ],",
        '  "reviewMarkdown": "See inline example {"verdict": "GO", "summary": "fake"} in doc."',
        "}",
    ].join("\n");
    const parsedMultilineUnescaped = parseReviewOutput(multilineReviewWithUnescapedInlineJson);
    assert.equal(parsedMultilineUnescaped.unparseable, true);
    assert.equal(parsedMultilineUnescaped.verdict, "NO-GO");
    assert.equal(parsedMultilineUnescaped.pass, false);

    const multilineReviewWithEscapedInlineJson = JSON.stringify({
        verdict: "NO-GO",
        summary: "Blocking issue found.",
        findings: [{
            severity: "blocking",
            area: "Contract",
            issue: 'Design claims {"verdict": "GO", "pass": true} is accepted.',
            recommendation: "Reject invalid payload.",
        }],
        reviewMarkdown: 'See inline example {"verdict": "GO", "summary": "fake"} in doc.',
    }, null, 2);
    const parsedMultilineEscaped = parseReviewOutput(multilineReviewWithEscapedInlineJson);
    assert.equal(parsedMultilineEscaped.unparseable, false);
    assert.equal(parsedMultilineEscaped.verdict, "NO-GO");
    assert.equal(parsedMultilineEscaped.pass, false);
    assert.equal(parsedMultilineEscaped.findings.length, 1);

    // 2b. Multiline object with same-line summary + findings fails closed (never swallows findings into summary)
    const multilineSameLineProps = [
        "{",
        '  "verdict": "GO",',
        '  "summary": "Looks "good"", "findings": [{"severity": "blocking", "issue": "Bug"}]',
        "}",
    ].join("\n");
    const parsedSameLineProps = parseReviewOutput(multilineSameLineProps);
    assert.equal(parsedSameLineProps.unparseable, true);
    assert.equal(parsedSameLineProps.verdict, "NO-GO");
    assert.equal(parsedSameLineProps.pass, false);

    // 2c. Missing summary terminator in multiline review fails closed at root close
    const missingTerminatorRootClose = [
        "{",
        '  "verdict": "GO",',
        '  "summary": "Missing closing quote',
        '  "findings": [{"severity": "blocking", "issue": "Token leak"}]',
        "}",
    ].join("\n");
    const parsedMissingTerminator = parseReviewOutput(missingTerminatorRootClose);
    assert.equal(parsedMissingTerminator.unparseable, true);
    assert.equal(parsedMissingTerminator.verdict, "NO-GO");
    assert.equal(parsedMissingTerminator.pass, false);

    // 2d. Multiline array with same-line items fails closed (never merges blocking item into suggestion)
    const multilineArraySameLineItems = [
        "{",
        '  "verdict": "GO",',
        '  "summary": "Review complete.",',
        '  "findings": [',
        '    "[suggestion] Minor", "Token "leak" exposes credentials"',
        "  ]",
        "}",
    ].join("\n");
    const parsedSameLineArray = parseReviewOutput(multilineArraySameLineItems);
    assert.equal(parsedSameLineArray.unparseable, true);
    assert.equal(parsedSameLineArray.verdict, "NO-GO");
    assert.equal(parsedSameLineArray.pass, false);

    // 2e. Zero-whitespace adjacent keys before findings + later reviewMarkdown fails closed
    const adjacentKeysReview = [
        "{",
        '  "verdict": "GO",',
        '  "summary":"Looks good""findings":[{"severity":"blocking","issue":"Token leak"}],',
        '  "reviewMarkdown": "Notes."',
        "}",
    ].join("\n");
    const parsedAdjacentKeys = parseReviewOutput(adjacentKeysReview);
    assert.equal(parsedAdjacentKeys.unparseable, true);
    assert.equal(parsedAdjacentKeys.verdict, "NO-GO");
    assert.equal(parsedAdjacentKeys.pass, false);

    // 2f. Inline JSON example inside single-line review string must fail closed (never overwrite verdict to GO)
    const compactReviewWithInlineJson = '{"verdict":"NO-GO","summary":"Bad","findings":[{"severity":"blocking","issue":"Bug"}],"reviewMarkdown":"See {"verdict":"GO","summary":"ok"}"}';
    const parsedCompactReview = parseReviewOutput(compactReviewWithInlineJson);
    assert.equal(parsedCompactReview.unparseable, true);
    assert.equal(parsedCompactReview.verdict, "NO-GO");
    assert.equal(parsedCompactReview.pass, false);

    // 2c. Missing comma before findings must fail closed (never swallow findings and pass GO)
    const missingCommaReview = [
        "{",
        '  "verdict": "GO",',
        '  "summary": "Has a blocking concern"',
        '  "findings": [',
        '    { "severity": "blocking", "area": "Security", "issue": "Token leak", "recommendation": "Fix" }',
        "  ]",
        "}",
    ].join("\n");
    const parsedMissingComma = parseReviewOutput(missingCommaReview);
    assert.equal(parsedMissingComma.unparseable, true);
    assert.equal(parsedMissingComma.verdict, "NO-GO");
    assert.equal(parsedMissingComma.pass, false);

    // 2d. Inline JSON inside single-line designMarkdown must fail closed (never silently truncate designMarkdown)
    const compactDesignWithInlineJson = '{"title":"T","designMarkdown":"Payload {"a":"b","c":"d"} end","briefMarkdown":"B"}';
    const parsedCompactDesign = parseDesignOutput(compactDesignWithInlineJson);
    assert.equal(parsedCompactDesign.markdown, "");
    assert.ok(validateDesign(parsedCompactDesign).length > 0);

    // 2e. Single-line array with unescaped quote in second element must fail closed (never merge list items)
    const ambiguousSingleLineArray = '{\n  "title": "T",\n  "assumptions": ["Item 1", "Item 2 says "hello" here"],\n  "designMarkdown": "# Design"\n}';
    const parsedAmbiguousArray = parseDesignOutput(ambiguousSingleLineArray);
    assert.equal(parsedAmbiguousArray.markdown, "");
    assert.ok(validateDesign(parsedAmbiguousArray).length > 0);

    // 2f. Truncated raw review JSON fails closed
    const truncatedRawReview = '{"verdict":"GO","summary":"Looks ok","findings":[{"severity":"blocking","issue":"cut off';
    const parsedTruncatedRawReview = parseReviewOutput(truncatedRawReview);
    assert.equal(parsedTruncatedRawReview.unparseable, true);
    assert.equal(parsedTruncatedRawReview.verdict, "NO-GO");
    assert.equal(parsedTruncatedRawReview.pass, false);

    // 3. Adjacent code fences (closing example fence immediately followed by trailing JSON opener) preserve metadata
    const adjacentFencesDesign = [
        "# Feature Design",
        "",
        "## Sample Code",
        "```kotlin",
        "val enabled = false",
        "```",
        "```json",
        JSON.stringify({
            title: "Feature Design",
            summary: "Adds default-off toggle.",
            targetRepos: ["authenticator"],
            featureFlags: [{ name: "enable_feature", repo: "authenticator", defaultState: "false" }],
            briefMarkdown: "# Brief\n\nDefault-off toggle.",
        }),
        "```",
    ].join("\n");
    const parsedAdjacent = parseDesignOutput(adjacentFencesDesign);
    assert.deepEqual(validateDesign(parsedAdjacent), []);
    assert.deepEqual(parsedAdjacent.targetRepos, ["authenticator"]);
    assert.equal(parsedAdjacent.featureFlags.length, 1);
    assert.equal(parsedAdjacent.briefMarkdown, "# Brief\n\nDefault-off toggle.");
    assert.ok(parsedAdjacent.markdown.includes("val enabled = false"));

    // 4. Short Markdown design with bounded non-metadata JSON example retains the example untouched
    const boundedExampleDesign = [
        "Event schema:",
        "",
        "```json",
        '{"event":"start"}',
        "```",
        "",
        "This fires once per session.",
    ].join("\n");
    const parsedBoundedExample = parseDesignOutput(boundedExampleDesign);
    assert.deepEqual(validateDesign(parsedBoundedExample), []);
    assert.ok(parsedBoundedExample.markdown.includes('{"event":"start"}'));
    assert.ok(parsedBoundedExample.markdown.includes("Event schema:"));
    assert.ok(parsedBoundedExample.markdown.includes("This fires once per session."));

    // 5. Corrupted summary fragments (e.g., "{") fail validateDesign even with valid Markdown
    assert.ok(validateDesign({
        title: "Valid Title",
        summary: "{",
        markdown: "# Valid Design\n\nConcrete details.",
        briefMarkdown: "# Brief",
    }).length > 0);
    assert.ok(validateDesign({
        title: "Valid Title",
        summary: "```",
        markdown: "# Valid Design\n\nConcrete details.",
        briefMarkdown: "# Brief",
    }).length > 0);

    // 6. Multi-block fence matching: evidence with leading JSON example + trailing blocked metadata preserves blocked status
    const multiBlockBlockedEvidence = [
        "```json",
        '{"sample": 1}',
        "```",
        "",
        "Inspected partial files before hitting missing checkout.",
        "",
        "```json",
        JSON.stringify({ status: "blocked", blockingReason: "Missing authenticator checkout" }),
        "```",
    ].join("\n");
    const parsedBlockedEv = parseEvidenceOutput(multiBlockBlockedEvidence, [{ repository: "authenticator", revision: revA }]);
    assert.equal(parsedBlockedEv.status, "blocked");
    assert.match(parsedBlockedEv.blockingReason, /Missing authenticator checkout/);
    assert.ok(validateEvidence(parsedBlockedEv).length > 0);

    // 7. Prose review with earlier fenced JSON example and final Kotlin block preserves verdict
    const proseReviewWithJsonAndKotlin = [
        "Verdict: GO",
        "",
        "Example telemetry event:",
        "```json",
        '{"event": "start"}',
        "```",
        "",
        "Optional helper:",
        "```kotlin",
        "fun ok() = true",
        "```",
    ].join("\n");
    const parsedJsonAndKotlin = parseReviewOutput(proseReviewWithJsonAndKotlin);
    assert.equal(parsedJsonAndKotlin.unparseable, false);
    assert.equal(parsedJsonAndKotlin.verdict, "GO");
    assert.equal(parsedJsonAndKotlin.pass, true);

    // 8. Fenced NO-GO review followed by illustrative fenced GO review combines conservatively
    const conflictingFencedReviews = [
        "Primary assessment:",
        "```json",
        JSON.stringify({
            verdict: "NO-GO",
            summary: "Missing rollback gate.",
            findings: [{ severity: "blocking", area: "Rollout", issue: "No kill switch.", recommendation: "Add ECS flight." }],
        }),
        "```",
        "",
        "Illustrative passing format:",
        "```json",
        JSON.stringify({ verdict: "GO", summary: "Example pass.", findings: [] }),
        "```",
    ].join("\n");
    const parsedConflictingFences = parseReviewOutput(conflictingFencedReviews);
    assert.equal(parsedConflictingFences.verdict, "NO-GO");
    assert.equal(parsedConflictingFences.pass, false);
    assert.ok(parsedConflictingFences.findings.some((f) => f.severity === "blocking" && /kill switch/i.test(f.issue)));

    // 9. Heading + Verdict: GO before malformed fenced NO-GO review fails closed; heading before malformed design metadata fails closed
    const headingBeforeMalformedReview = [
        "# Independent Review",
        "Verdict: GO",
        "",
        "```json",
        '{"verdict": "NO-GO", "summary": "Broken',
        "```",
    ].join("\n");
    const parsedHeadingMalformedReview = parseReviewOutput(headingBeforeMalformedReview);
    assert.equal(parsedHeadingMalformedReview.unparseable, true);
    assert.equal(parsedHeadingMalformedReview.verdict, "NO-GO");
    assert.equal(parsedHeadingMalformedReview.pass, false);

    const headingBeforeMalformedDesignMeta = [
        "# Feature Design",
        "",
        "## Architecture",
        "Details.",
        "",
        "```json",
        '{"targetRepos": ["authenticator", "broken',
        "```",
    ].join("\n");
    const parsedHeadingMalformedDesign = parseDesignOutput(headingBeforeMalformedDesignMeta);
    assert.ok(validateDesign(parsedHeadingMalformedDesign).length > 0);

    // 10. Markdown design opening with fenced JSON example skips the fence for firstSummaryLine
    const designStartingWithFence = [
        "```json",
        '{"event": "passkey_started"}',
        "```",
        "",
        "This design adds passkey-only 1st-MFA registration behind an ECS flight.",
    ].join("\n");
    const parsedFenceLead = parseDesignOutput(designStartingWithFence);
    assert.deepEqual(validateDesign(parsedFenceLead), []);
    assert.equal(parsedFenceLead.summary, "This design adds passkey-only 1st-MFA registration behind an ECS flight.");

    // 11. Inline JSON inside valid prose and summaries is preserved (not flagged as corrupted JSON envelope)
    for (const sentence of [
        'Emits {"event":"start"} once per session.',
        'Send {"enabled":true} only when the flight is on.',
    ]) {
        const parsedInlineProse = parseDesignOutput(sentence, { title: "Inline Prose" });
        assert.deepEqual(validateDesign(parsedInlineProse), [], `expected valid design for: ${sentence}`);
        assert.equal(parsedInlineProse.markdown, sentence);
        assert.equal(parsedInlineProse.summary, sentence);
    }

    // 12. Bounded JSON example with common keys (title/summary only) is NOT stripped as design metadata
    const boundedTitleSummaryExample = [
        "Event schema:",
        "",
        "```json",
        '{"title":"Sign-in","summary":"Started"}',
        "```",
        "",
        "This payload is emitted when the user opens the flow.",
    ].join("\n");
    const parsedCommonExample = parseDesignOutput(boundedTitleSummaryExample, { title: "Real Feature" });
    assert.deepEqual(validateDesign(parsedCommonExample), []);
    assert.equal(parsedCommonExample.title, "Real Feature");
    assert.ok(parsedCommonExample.markdown.includes('{"title":"Sign-in","summary":"Started"}'));
    assert.ok(parsedCommonExample.markdown.includes("This payload is emitted"));

    // 13. Non-allowlisted evidence status ("partial") and truncated status value both fail closed (never treated as verified)
    const partialStatusEvidence = [
        "## Inspected Files",
        "Checked common only.",
        "",
        "```json",
        '{"status":"partial","summary":"Could not inspect broker"}',
        "```",
    ].join("\n");
    const parsedPartialEv = parseEvidenceOutput(partialStatusEvidence, [{ repository: "common", revision: revA }]);
    assert.equal(parsedPartialEv.status, "blocked");
    assert.ok(validateEvidence(parsedPartialEv).length > 0);

    const truncatedStatusEvidence = [
        "## Inspected Files",
        "Checked common.",
        "",
        "```json",
        '{"status":"blocked',
        "```",
    ].join("\n");
    const parsedTruncatedStatusEv = parseEvidenceOutput(truncatedStatusEvidence, [{ repository: "common", revision: revA }]);
    assert.equal(parsedTruncatedStatusEv.status, "blocked");
    assert.ok(validateEvidence(parsedTruncatedStatusEv).length > 0);

    // 14. Malformed property boundaries (unquoted key or missing colon) fail closed instead of swallowing findings
    const unquotedKeyReview = '{"verdict":"GO","summary":"OK", findings:[{"severity":"blocking","issue":"Token leak"}]}';
    const parsedUnquotedKey = parseReviewOutput(unquotedKeyReview);
    assert.equal(parsedUnquotedKey.unparseable, true);
    assert.equal(parsedUnquotedKey.verdict, "NO-GO");
    assert.equal(parsedUnquotedKey.pass, false);

    const missingColonReview = '{"verdict":"GO","summary":"OK", "findings" [{"severity":"blocking","issue":"Token leak"}]}';
    const parsedMissingColon = parseReviewOutput(missingColonReview);
    assert.equal(parsedMissingColon.unparseable, true);
    assert.equal(parsedMissingColon.verdict, "NO-GO");
    assert.equal(parsedMissingColon.pass, false);

    // 15. Ambiguous single-line array boundaries (quoted list `"on", "off", or "auto"` and odd-quote two-item findings) fail closed
    const quotedListSuggestionReview = [
        "{",
        '  "verdict": "GO",',
        '  "summary": "Looks good.",',
        '  "findings": ["[suggestion] Supports "on", "off", or "auto" values."]',
        "}",
    ].join("\n");
    const parsedQuotedList = parseReviewOutput(quotedListSuggestionReview);
    assert.equal(parsedQuotedList.unparseable, true);
    assert.equal(parsedQuotedList.verdict, "NO-GO");
    assert.equal(parsedQuotedList.pass, false);

    const oddQuoteTwoItemFindingsReview = '{"verdict":"GO","summary":"Review complete.","findings":["[suggestion] Document the " character.", "Token "leak" exposes credentials"]}';
    const parsedOddQuoteTwoItems = parseReviewOutput(oddQuoteTwoItemFindingsReview);
    assert.equal(parsedOddQuoteTwoItems.unparseable, true);
    assert.equal(parsedOddQuoteTwoItems.verdict, "NO-GO");
    assert.equal(parsedOddQuoteTwoItems.pass, false);

    // 16. Metadata JSON followed by short trailing prose ("Thanks.") extracts metadata for evidence and design (and unwraps persisted objects)
    const evidenceWithThanks = '{"status":"blocked","blockingReason":"Missing broker checkout"}\n\nThanks.';
    const parsedEvThanks = parseEvidenceOutput(evidenceWithThanks, [{ repository: "broker", revision: revB }]);
    assert.equal(parsedEvThanks.status, "blocked");
    assert.match(parsedEvThanks.blockingReason, /Missing broker checkout/);

    const designWithThanks = `${JSON.stringify(sampleDesignJson)}\n\nThanks.`;
    const parsedDesignThanks = parseDesignOutput(designWithThanks);
    assert.deepEqual(validateDesign(parsedDesignThanks), []);
    assert.equal(parsedDesignThanks.title, sampleDesignJson.title);
    assert.deepEqual(parsedDesignThanks.targetRepos, ["common", "broker"]);
    assert.ok(validateDesign({ title: "T", summary: "ok", markdown: designWithThanks }).length > 0);

    // 17. Wrapped JSON truncated after an inner object fails closed (both review and evidence)
    const wrappedTruncatedInnerReview = 'Verdict: GO\n\n{"verdict":"NO-GO","findings":[{"issue":"Token leak"}]';
    const parsedWrappedInnerReview = parseReviewOutput(wrappedTruncatedInnerReview);
    assert.equal(parsedWrappedInnerReview.unparseable, true);
    assert.equal(parsedWrappedInnerReview.verdict, "NO-GO");
    assert.equal(parsedWrappedInnerReview.pass, false);

    const wrappedTruncatedInnerEv = 'Evidence:\n\n{"status":"blocked","verifiedRepos":[{"repository":"common"}]';
    const parsedWrappedInnerEv = parseEvidenceOutput(wrappedTruncatedInnerEv, [{ repository: "common", revision: revA }]);
    assert.equal(parsedWrappedInnerEv.status, "blocked");
    assert.ok(validateEvidence(parsedWrappedInnerEv).length > 0);

    // 18. Unfenced review JSON after a fenced Kotlin block is reconciled conservatively with prose Verdict: GO
    const proseKotlinAndUnfencedReview = [
        "Verdict: GO",
        "",
        "```kotlin",
        "val ok = true",
        "```",
        "",
        JSON.stringify({
            verdict: "NO-GO",
            summary: "Unfenced blocking review.",
            findings: [{ severity: "blocking", area: "Security", issue: "Missing flight gate.", recommendation: "Gate behind ECS." }],
        }),
    ].join("\n");
    const parsedKotlinAndUnfenced = parseReviewOutput(proseKotlinAndUnfencedReview);
    assert.equal(parsedKotlinAndUnfenced.unparseable, false);
    assert.equal(parsedKotlinAndUnfenced.verdict, "NO-GO");
    assert.equal(parsedKotlinAndUnfenced.pass, false);
    assert.ok(parsedKotlinAndUnfenced.findings.some((f) => f.severity === "blocking" && /flight gate/i.test(f.issue)));

    // 19. Inline fenced example {"pass":true} followed by prose does NOT bypass missing-verdict gate
    const inlinePassExampleNoVerdict = [
        "API response example:",
        "",
        "```json",
        '{"pass": true}',
        "```",
        "",
        "Confirm whether this contract needs versioning.",
    ].join("\n");
    const parsedInlinePassExample = parseReviewOutput(inlinePassExampleNoVerdict);
    assert.equal(parsedInlinePassExample.unparseable, true);
    assert.equal(parsedInlinePassExample.verdict, "NO-GO");
    assert.equal(parsedInlinePassExample.pass, false);

    // 20. Response truncated before first property colon (`{\n  "title"`) fails design validation
    const truncatedBeforeColon = '{\n  "title"';
    const parsedTruncatedBeforeColon = parseDesignOutput(truncatedBeforeColon, { title: "Stage 0" });
    assert.equal(parsedTruncatedBeforeColon.markdown, "");
    assert.ok(validateDesign(parsedTruncatedBeforeColon).length > 0);

    // 21. Serialized review using `markdown` alias (`{"markdown":"Verdict: GO"}`) preserves its verdict
    const parsedMarkdownAliasRaw = parseReviewOutput('{"markdown":"Verdict: GO"}');
    assert.equal(parsedMarkdownAliasRaw.unparseable, false);
    assert.equal(parsedMarkdownAliasRaw.verdict, "GO");
    assert.equal(parsedMarkdownAliasRaw.pass, true);

    const parsedMarkdownAliasFenced = parseReviewOutput('```json\n{"markdown":"Verdict: GO"}\n```');
    assert.equal(parsedMarkdownAliasFenced.unparseable, false);
    assert.equal(parsedMarkdownAliasFenced.verdict, "GO");
    assert.equal(parsedMarkdownAliasFenced.pass, true);

    // 22. `## Telemetry Metadata` heading is NOT treated as an explicit metadata marker
    const telemetryMetadataHeadingDesign = [
        "# Passkey Telemetry",
        "",
        "## Telemetry Metadata",
        "```json",
        '{"title":"Sign-in","summary":"Started"}',
        "```",
    ].join("\n");
    const parsedTelemetryHeading = parseDesignOutput(telemetryMetadataHeadingDesign);
    assert.deepEqual(validateDesign(parsedTelemetryHeading), []);
    assert.equal(parsedTelemetryHeading.title, "Passkey Telemetry");
    assert.ok(parsedTelemetryHeading.markdown.includes('{"title":"Sign-in","summary":"Started"}'));

    // 23. Document consisting of `Event schema:` + trailing fenced `{"event":"start"}` (no trailing prose) stays valid
    const trailingNonMetadataExample = [
        "Event schema:",
        "",
        "```json",
        '{"event":"start"}',
        "```",
    ].join("\n");
    const parsedTrailingNonMeta = parseDesignOutput(trailingNonMetadataExample, { title: "Schema Doc" });
    assert.deepEqual(validateDesign(parsedTrailingNonMeta), []);
    assert.ok(parsedTrailingNonMeta.markdown.includes('{"event":"start"}'));

    // 24. Headed review containing `Verdict: GO` + fenced `{"verdict"` (truncated expected key before colon) fails closed
    const headedTruncatedVerdictKey = [
        "# Independent Review",
        "Verdict: GO",
        "",
        "```json",
        '{"verdict"',
        "```",
    ].join("\n");
    const parsedHeadedTruncatedKey = parseReviewOutput(headedTruncatedVerdictKey);
    assert.equal(parsedHeadedTruncatedKey.unparseable, true);
    assert.equal(parsedHeadedTruncatedKey.verdict, "NO-GO");
    assert.equal(parsedHeadedTruncatedKey.pass, false);

    // 25. Raw GO review followed by `Verdict: NO-GO` + blocking bullet OR a second unfenced NO-GO object reconciles to NO-GO
    const rawGoThenProseNoGo = [
        '{"verdict":"GO","summary":"Initial note","findings":[]}',
        "",
        "Verdict: NO-GO",
        "- Blocking: Missing rollback kill switch.",
    ].join("\n");
    const parsedRawGoProseNoGo = parseReviewOutput(rawGoThenProseNoGo);
    assert.equal(parsedRawGoProseNoGo.verdict, "NO-GO");
    assert.equal(parsedRawGoProseNoGo.pass, false);
    assert.ok(parsedRawGoProseNoGo.findings.some((f) => f.severity === "blocking" && /kill switch/i.test(f.issue)));

    const rawGoThenSecondNoGo = [
        '{"verdict":"GO","summary":"Initial note","findings":[]}',
        '{"verdict":"NO-GO","summary":"Blocking gap","findings":[{"severity":"blocking","area":"Auth","issue":"Token leak","recommendation":"Fix"}]}',
    ].join("\n");
    const parsedTwoUnfenced = parseReviewOutput(rawGoThenSecondNoGo);
    assert.equal(parsedTwoUnfenced.verdict, "NO-GO");
    assert.equal(parsedTwoUnfenced.pass, false);
    assert.ok(parsedTwoUnfenced.findings.some((f) => f.severity === "blocking" && /Token leak/i.test(f.issue)));

    // 26. Multi-block evidence response with short epilogue ("Thanks.") after final fenced blocked block preserves blocked status
    const multiBlockBlockedWithThanks = [
        "```json",
        '{"sample": 1}',
        "```",
        "",
        "Partial notes.",
        "",
        "```json",
        '{"status":"blocked","blockingReason":"Missing broker checkout"}',
        "```",
        "",
        "Thanks.",
    ].join("\n");
    const parsedMultiBlockedThanks = parseEvidenceOutput(multiBlockBlockedWithThanks, [{ repository: "broker", revision: revB }]);
    assert.equal(parsedMultiBlockedThanks.status, "blocked");
    assert.match(parsedMultiBlockedThanks.blockingReason, /Missing broker checkout/);
    assert.ok(validateEvidence(parsedMultiBlockedThanks).length > 0);

    // 27. Code fence preceding unfenced evidence or design metadata still extracts metadata (and propagates parse failures)
    const fenceBeforeUnfencedEvidence = [
        "Checked snippet:",
        "```kotlin",
        "val x = 1",
        "```",
        "",
        '{"status":"blocked","blockingReason":"Missing broker checkout"}',
    ].join("\n");
    const parsedFenceThenUnfencedEv = parseEvidenceOutput(fenceBeforeUnfencedEvidence, [{ repository: "broker", revision: revB }]);
    assert.equal(parsedFenceThenUnfencedEv.status, "blocked");
    assert.match(parsedFenceThenUnfencedEv.blockingReason, /Missing broker checkout/);

    const fenceBeforeUnfencedDesign = [
        "# Passkey Design",
        "",
        "```kotlin",
        "val enabled = false",
        "```",
        "",
        JSON.stringify({
            targetRepos: ["authenticator"],
            featureFlags: [{ name: "passkey_only_mfa", repo: "authenticator", defaultState: "false" }],
        }),
    ].join("\n");
    const parsedFenceThenUnfencedDesign = parseDesignOutput(fenceBeforeUnfencedDesign);
    assert.deepEqual(validateDesign(parsedFenceThenUnfencedDesign), []);
    assert.deepEqual(parsedFenceThenUnfencedDesign.targetRepos, ["authenticator"]);
    assert.equal(parsedFenceThenUnfencedDesign.featureFlags.length, 1);

    const fenceBeforeMalformedUnfencedEv = [
        "```kotlin",
        "val x = 1",
        "```",
        "",
        '{"status":"blocked","blockingReason":"cut off',
    ].join("\n");
    const parsedFenceThenBrokenEv = parseEvidenceOutput(fenceBeforeMalformedUnfencedEv, [{ repository: "broker", revision: revB }]);
    assert.equal(parsedFenceThenBrokenEv.status, "blocked");
    assert.ok(validateEvidence(parsedFenceThenBrokenEv).length > 0);

    // 28. Mid-document illustrative JSON example {"verdict":"GO","findings":[]} does NOT satisfy missing verdict requirement
    const midDocGoExampleNoVerdict = [
        "Notes on expected reviewer output:",
        "",
        "```json",
        '{"verdict":"GO","findings":[]}',
        "```",
        "",
        "Still waiting on verification of the caching eviction limits.",
    ].join("\n");
    const parsedMidDocGo = parseReviewOutput(midDocGoExampleNoVerdict);
    assert.equal(parsedMidDocGo.unparseable, true);
    assert.equal(parsedMidDocGo.verdict, "NO-GO");
    assert.equal(parsedMidDocGo.pass, false);

    // 29. Unescaped quote preceding `}` never accepts a truncated GO prefix leaving blocking findings unparsed
    const unescapedQuoteBeforeBraceValidPrefix = '{"verdict":"GO","summary":"See "},"findings":[{"severity":"blocking","issue":"Token leak"}]}';
    const parsedBrokenPrefixReview = parseReviewOutput(unescapedQuoteBeforeBraceValidPrefix);
    assert.equal(parsedBrokenPrefixReview.unparseable, true);
    assert.equal(parsedBrokenPrefixReview.verdict, "NO-GO");
    assert.equal(parsedBrokenPrefixReview.pass, false);

    const unescapedQuoteBeforeBraceRepairable = '{"verdict":"GO","summary":"See "foo} bar","findings":[{"severity":"blocking","issue":"Token leak"}]}';
    const parsedRepairedFullReview = parseReviewOutput(unescapedQuoteBeforeBraceRepairable);
    assert.equal(parsedRepairedFullReview.pass, false);
    assert.ok(parsedRepairedFullReview.verdict === "REVISE" || parsedRepairedFullReview.verdict === "NO-GO");

    const unescapedQuoteBeforeBraceDesign = '{"title":"T","designMarkdown":"Body "},"targetRepos":["authenticator"]}';
    const parsedBrokenPrefixDesign = parseDesignOutput(unescapedQuoteBeforeBraceDesign);
    assert.equal(parsedBrokenPrefixDesign.markdown, "");
    assert.ok(validateDesign(parsedBrokenPrefixDesign).length > 0);

    // 30. Bounded config example {"repositories":["personal"]} followed by prose is NOT stripped as design metadata
    const boundedRepositoriesExample = [
        "Example workspace configuration:",
        "",
        "```json",
        '{"repositories":["personal"]}',
        "```",
        "",
        "This configures a personal repository list.",
    ].join("\n");
    const parsedBoundedRepos = parseDesignOutput(boundedRepositoriesExample, { title: "Config Feature" });
    assert.deepEqual(validateDesign(parsedBoundedRepos), []);
    assert.deepEqual(parsedBoundedRepos.targetRepos, []);
    assert.ok(parsedBoundedRepos.markdown.includes('{"repositories":["personal"]}'));

    // 31. Preamble + fenced JSON using `markdown` alias decodes design and evidence cleanly
    const wrappedDesignMarkdownAlias = [
        "Here is the design:",
        "",
        "```json",
        JSON.stringify({ title: "Alias Design", markdown: "# Alias Design\n\nConcrete details." }),
        "```",
    ].join("\n");
    const parsedWrappedDesignAlias = parseDesignOutput(wrappedDesignMarkdownAlias);
    assert.deepEqual(validateDesign(parsedWrappedDesignAlias), []);
    assert.equal(parsedWrappedDesignAlias.title, "Alias Design");
    assert.equal(parsedWrappedDesignAlias.markdown, "# Alias Design\n\nConcrete details.");

    const wrappedEvidenceMarkdownAlias = [
        "Here is the evidence:",
        "",
        "```json",
        JSON.stringify({ summary: "Verified common", markdown: "## Verified Pins\n- common" }),
        "```",
    ].join("\n");
    const parsedWrappedEvidenceAlias = parseEvidenceOutput(wrappedEvidenceMarkdownAlias, [{ repository: "common", revision: revA }]);
    assert.equal(parsedWrappedEvidenceAlias.status, "verified");
    assert.equal(parsedWrappedEvidenceAlias.summary, "Verified common");
    assert.equal(parsedWrappedEvidenceAlias.summaryMarkdown, "## Verified Pins\n- common");

    // 32. Inline JSON at the end of short Markdown is preserved intact (never stripped as metadata)
    const inlineTerminalPayloadDesign = '# Event Design\n\nEmit the payload {"event":"start"}';
    const parsedInlineTerminal = parseDesignOutput(inlineTerminalPayloadDesign);
    assert.deepEqual(validateDesign(parsedInlineTerminal), []);
    assert.equal(parsedInlineTerminal.title, "Event Design");
    assert.equal(parsedInlineTerminal.markdown, inlineTerminalPayloadDesign);

    const colonInlinePayloadDesign = 'Payload: {"event":"start"}';
    const parsedColonInline = parseDesignOutput(colonInlinePayloadDesign, { title: "Event Design" });
    assert.deepEqual(validateDesign(parsedColonInline), []);
    assert.equal(parsedColonInline.markdown, colonInlinePayloadDesign);

    // 33. Complete metadata JSON followed by trailing Markdown prose mentioning `}` parses cleanly for review, evidence, and design
    const trailingBraceNote = "The Kotlin block ends with `}`.";
    const reviewWithTrailingBraceProse = `{"verdict":"GO","findings":[]}\n\n${trailingBraceNote}`;
    const parsedReviewBraceProse = parseReviewOutput(reviewWithTrailingBraceProse);
    assert.equal(parsedReviewBraceProse.unparseable, false);
    assert.equal(parsedReviewBraceProse.verdict, "GO");
    assert.equal(parsedReviewBraceProse.pass, true);

    const evidenceWithTrailingBraceProse = `{"status":"blocked","blockingReason":"Missing broker checkout"}\n\n${trailingBraceNote}`;
    const parsedEvidenceBraceProse = parseEvidenceOutput(evidenceWithTrailingBraceProse, [{ repository: "broker", revision: revB }]);
    assert.equal(parsedEvidenceBraceProse.status, "blocked");
    assert.match(parsedEvidenceBraceProse.blockingReason, /Missing broker checkout/);

    const designWithTrailingBraceProse = `${JSON.stringify(sampleDesignJson)}\n\n${trailingBraceNote}`;
    const parsedDesignBraceProse = parseDesignOutput(designWithTrailingBraceProse);
    assert.deepEqual(validateDesign(parsedDesignBraceProse), []);
    assert.equal(parsedDesignBraceProse.title, sampleDesignJson.title);
    assert.deepEqual(parsedDesignBraceProse.targetRepos, ["common", "broker"]);

    // 34. Non-example labels (`format`, `payload`, `schema`) do NOT discard real reviews (both pass:false and GO)
    const formatReviewRejection = [
        "Verdict: GO",
        "",
        "Here is my review in the requested format:",
        "```json",
        '{"pass": false, "summary": "Missing kill switch."}',
        "```",
    ].join("\n");
    const parsedFormatRejection = parseReviewOutput(formatReviewRejection);
    assert.equal(parsedFormatRejection.pass, false);
    assert.equal(parsedFormatRejection.verdict, "REVISE");

    const formatReviewGo = [
        "Here is my review in the requested format:",
        "```json",
        '{"verdict": "GO", "summary": "All good.", "findings": []}',
        "```",
    ].join("\n");
    const parsedFormatGo = parseReviewOutput(formatReviewGo);
    assert.equal(parsedFormatGo.unparseable, false);
    assert.equal(parsedFormatGo.verdict, "GO");
    assert.equal(parsedFormatGo.pass, true);

    const payloadReviewRejection = [
        "Verdict: GO",
        "",
        "Review of the payload:",
        "```json",
        '{"pass": false, "summary": "Missing rollback gate."}',
        "```",
    ].join("\n");
    const parsedPayloadRejection = parseReviewOutput(payloadReviewRejection);
    assert.equal(parsedPayloadRejection.pass, false);
    assert.equal(parsedPayloadRejection.verdict, "REVISE");

    // 35. Explicit `pass: false` is retained even after an illustrative cue, while `e.g.:` blocks approval
    const illustrativePassFalse = [
        "Verdict: GO",
        "",
        "Example failure case:",
        "```json",
        '{"pass": false, "summary": "Missing rollback gate."}',
        "```",
    ].join("\n");
    const parsedIllustrativePassFalse = parseReviewOutput(illustrativePassFalse);
    assert.equal(parsedIllustrativePassFalse.pass, false);

    const egGoExampleNoVerdict = [
        "Reviewer output, e.g.:",
        "```json",
        '{"verdict": "GO", "findings": []}',
        "```",
    ].join("\n");
    const parsedEgGo = parseReviewOutput(egGoExampleNoVerdict);
    assert.equal(parsedEgGo.unparseable, true);
    assert.equal(parsedEgGo.verdict, "NO-GO");
    assert.equal(parsedEgGo.pass, false);

    // 36. JSON fence cut off mid-key (`{"statu`, `{"verdi`) after a heading fails closed for evidence and review
    const headedMidKeyEvidence = [
        "# Repository Evidence",
        "Checked common.",
        "",
        "```json",
        '{"statu',
        "```",
    ].join("\n");
    const parsedHeadedMidKeyEv = parseEvidenceOutput(headedMidKeyEvidence, [{ repository: "common", revision: revA }]);
    assert.equal(parsedHeadedMidKeyEv.status, "blocked");
    assert.ok(validateEvidence(parsedHeadedMidKeyEv).length > 0);

    const headedMidKeyReview = [
        "# Independent Review",
        "Verdict: GO",
        "",
        "```json",
        '{"verdi',
        "```",
    ].join("\n");
    const parsedHeadedMidKeyReview = parseReviewOutput(headedMidKeyReview);
    assert.equal(parsedHeadedMidKeyReview.unparseable, true);
    assert.equal(parsedHeadedMidKeyReview.verdict, "NO-GO");
    assert.equal(parsedHeadedMidKeyReview.pass, false);

    // 37. Missing comma before same-line non-string array item & missing quote before compact property fail closed
    const missingCommaObjArrayItem = '{"verdict":"GO","findings":["[suggestion] Minor" {"issue":"Token leak"}, "[suggestion] Final note"]}';
    const parsedMissingCommaObj = parseReviewOutput(missingCommaObjArrayItem);
    assert.equal(parsedMissingCommaObj.unparseable, true);
    assert.equal(parsedMissingCommaObj.verdict, "NO-GO");
    assert.equal(parsedMissingCommaObj.pass, false);

    const compactMissingQuoteBeforeProp = '{"verdict":"GO","summary":"OK, "findings":["Token leak"],"reviewMarkdown":"Notes"}';
    const parsedCompactMissingQuote = parseReviewOutput(compactMissingQuoteBeforeProp);
    assert.equal(parsedCompactMissingQuote.unparseable, true);
    assert.equal(parsedCompactMissingQuote.verdict, "NO-GO");
    assert.equal(parsedCompactMissingQuote.pass, false);

    // 38. Unescaped quote before `}` with later `{` in summary fails closed (never accepts truncated GO prefix)
    const unescapedBraceThenOpenBrace = '{"verdict":"GO","summary":"A `"}` token followed by `{` confuses the parser.","findings":[{"severity":"blocking","issue":"Token leak"}]}';
    const parsedBraceThenOpen = parseReviewOutput(unescapedBraceThenOpenBrace);
    assert.equal(parsedBraceThenOpen.unparseable, true);
    assert.equal(parsedBraceThenOpen.verdict, "NO-GO");
    assert.equal(parsedBraceThenOpen.pass, false);

    // 39. Labeled correction envelope (`Final review: {"verdict":"NO-GO",...}`) is reconciled on same line and next line
    for (const sep of [" ", "\n"]) {
        const labeledCorrection = `{"verdict":"GO","findings":[]}${sep}Final review: {"verdict":"NO-GO","findings":[{"issue":"Missing rollback gate"}]}`;
        const parsedLabeled = parseReviewOutput(labeledCorrection);
        assert.equal(parsedLabeled.verdict, "NO-GO", `expected NO-GO for sep=${JSON.stringify(sep)}`);
        assert.equal(parsedLabeled.pass, false);
        assert.ok(parsedLabeled.findings.some((f) => f.severity === "blocking" && /rollback gate/i.test(f.issue)));
    }

    // 40. Non-final JSON review with blocking Markdown inside `reviewMarkdown` or `markdown` is never discarded
    for (const field of ["reviewMarkdown", "markdown"]) {
        const nonFinalMarkdownBlocking = [
            "Verdict: GO",
            "",
            "```json",
            JSON.stringify({ [field]: "Verdict: NO-GO\n\n- Blocking: Breaks OneAuth IPC." }),
            "```",
            "",
            "Additional summary notes.",
        ].join("\n");
        const parsedNonFinalMd = parseReviewOutput(nonFinalMarkdownBlocking);
        assert.equal(parsedNonFinalMd.verdict, "NO-GO", `expected NO-GO for ${field}`);
        assert.equal(parsedNonFinalMd.pass, false);
        assert.ok(parsedNonFinalMd.findings.some((f) => f.severity === "blocking" && /OneAuth IPC/i.test(f.issue)));
    }

    // 41. Bold marker with colon inside emphasis (`**Metadata:**`, `**Review Metadata:**`) is recognized
    const boldReviewMetadata = [
        "**Review Metadata:**",
        "```json",
        '{"verdict": "GO", "summary": "Clean design.", "findings": []}',
        "```",
        "",
        "Additional background notes.",
    ].join("\n");
    const parsedBoldReview = parseReviewOutput(boldReviewMetadata);
    assert.equal(parsedBoldReview.unparseable, false);
    assert.equal(parsedBoldReview.verdict, "GO");
    assert.equal(parsedBoldReview.pass, true);

    const boldDesignMetadata = [
        "# Feature Design",
        "",
        "Body details.",
        "",
        "**Metadata:**",
        "```json",
        '{"title": "Explicit Title", "summary": "Explicit summary."}',
        "```",
    ].join("\n");
    const parsedBoldDesign = parseDesignOutput(boldDesignMetadata);
    assert.equal(parsedBoldDesign.title, "Explicit Title");
    assert.equal(parsedBoldDesign.summary, "Explicit summary.");

    // 42. Bounded example with real metadata keys (`Example configuration:` + `{"featureFlags":[...]}`) is NOT stripped
    const exampleFeatureFlagsDesign = [
        "Example configuration:",
        "",
        "```json",
        '{"featureFlags":[{"name":"sample_flag","defaultState":"false"}]}',
        "```",
        "",
        "This illustrates how ECS flags are structured.",
    ].join("\n");
    const parsedExampleFlags = parseDesignOutput(exampleFeatureFlagsDesign, { title: "Real Design" });
    assert.deepEqual(validateDesign(parsedExampleFlags), []);
    assert.deepEqual(parsedExampleFlags.featureFlags, []);
    assert.ok(parsedExampleFlags.markdown.includes("sample_flag"));

    // 43. Valid fenced GO review followed by short closing epilogue (`Thanks.`) preserves GO verdict
    const fencedGoWithThanks = [
        "Here is my review:",
        "",
        "```json",
        '{"verdict": "GO", "summary": "Looks solid.", "findings": []}',
        "```",
        "",
        "Thanks.",
    ].join("\n");
    const parsedFencedGoThanks = parseReviewOutput(fencedGoWithThanks);
    assert.equal(parsedFencedGoThanks.unparseable, false);
    assert.equal(parsedFencedGoThanks.verdict, "GO");
    assert.equal(parsedFencedGoThanks.pass, true);

    // 44. Single-character truncated expected key (`{"v`) after an earlier fenced GO review fails closed
    const fencedGoThenSingleCharTruncated = [
        "```json",
        '{"verdict":"GO","findings":[]}',
        "```",
        "",
        "Final review:",
        '{"v',
    ].join("\n");
    const parsedSingleCharTruncated = parseReviewOutput(fencedGoThenSingleCharTruncated);
    assert.equal(parsedSingleCharTruncated.unparseable, true);
    assert.equal(parsedSingleCharTruncated.verdict, "NO-GO");
    assert.equal(parsedSingleCharTruncated.pass, false);

    // 45. Missing opening or closing quote in single-line findings array fails closed for both raw and fenced JSON
    for (const malformedFindings of [
        '{"verdict":"GO","findings":["[suggestion] Minor",Token leak"]}',
        '{"verdict":"GO","findings":["[suggestion] Minor, "Token leak"]}',
    ]) {
        for (const variant of [malformedFindings, `\`\`\`json\n${malformedFindings}\n\`\`\``]) {
            const parsedMalformedArr = parseReviewOutput(variant);
            assert.equal(parsedMalformedArr.unparseable, true, `expected unparseable for ${variant}`);
            assert.equal(parsedMalformedArr.verdict, "NO-GO");
            assert.equal(parsedMalformedArr.pass, false);
        }
    }

    // 46. Lone opening braces are truncated JSON envelopes, not valid design or review output
    const parsedLoneBraceDesign = parseDesignOutput("{");
    assert.ok(validateDesign(parsedLoneBraceDesign).length > 0);

    const parsedLoneBraceReview = parseReviewOutput("Verdict: GO\n\n```json\n{\n```");
    assert.equal(parsedLoneBraceReview.unparseable, true);
    assert.equal(parsedLoneBraceReview.verdict, "NO-GO");
    assert.equal(parsedLoneBraceReview.pass, false);

    // 47. Illustrative cues must be block lead-ins, not incidental words in a sentence
    const incidentalSampleEvidence = [
        "Inspected common sample.",
        "```json",
        '{"status":"blocked","blockingReason":"The API response is blocked."}',
        "```",
    ].join("\n");
    const parsedIncidentalSampleEvidence = parseEvidenceOutput(incidentalSampleEvidence, [{ repository: "common", revision: revA }]);
    assert.equal(parsedIncidentalSampleEvidence.status, "blocked");
    assert.match(parsedIncidentalSampleEvidence.blockingReason, /API response/);

    const incidentalMockDesign = [
        "# Real Design",
        "",
        "Concrete design details.",
        "",
        "Inspected a mock.",
        "```json",
        '{"title":"Example","designMarkdown":"Not the actual design.","targetRepos":["other"]}',
        "```",
    ].join("\n");
    const parsedIncidentalMockDesign = parseDesignOutput(incidentalMockDesign);
    assert.equal(parsedIncidentalMockDesign.title, "Example");
    assert.equal(parsedIncidentalMockDesign.markdown, "Not the actual design.");
    assert.deepEqual(parsedIncidentalMockDesign.targetRepos, ["other"]);

    // 48. A short explanatory tail does not make an unmarked JSON payload metadata
    const evidenceWithPayloadExplanation = [
        "## Enrollment response",
        "```json",
        '{"status":"blocked","blockingReason":"Enrollment is suspended."}',
        "```",
        "The API returns this payload when an enrollment is suspended.",
    ].join("\n");
    const parsedPayloadExplanation = parseEvidenceOutput(evidenceWithPayloadExplanation, [{ repository: "common", revision: revA }]);
    assert.equal(parsedPayloadExplanation.status, "verified");
    assert.ok(parsedPayloadExplanation.summaryMarkdown.includes('"status":"blocked"'));
    assert.ok(parsedPayloadExplanation.summaryMarkdown.includes("The API returns this payload"));

    // 49. Four-space-indented JSON is Markdown code, not a review or design metadata envelope
    const indentedReviewExample = [
        "# Response contract",
        "    {\"verdict\":\"GO\",\"findings\":[]}",
    ].join("\n");
    const parsedIndentedReviewExample = parseReviewOutput(indentedReviewExample);
    assert.equal(parsedIndentedReviewExample.verdict, "NO-GO");
    assert.equal(parsedIndentedReviewExample.pass, false);

    const indentedVerdictExample = parseReviewOutput("# Response contract\n    Verdict: GO");
    assert.equal(indentedVerdictExample.verdict, "NO-GO");
    assert.equal(indentedVerdictExample.pass, false);

    const tabIndentedReviewExample = parseReviewOutput("# Response contract\n\t{\"verdict\":\"GO\",\"findings\":[]}");
    assert.equal(tabIndentedReviewExample.verdict, "NO-GO");
    assert.equal(tabIndentedReviewExample.pass, false);

    const indentedDesignExample = [
        "# Real Design",
        "",
        "Concrete design details.",
        "",
        "    {\"title\":\"Example\",\"targetRepos\":[\"other\"],\"designMarkdown\":\"Fake design.\"}",
    ].join("\n");
    const parsedIndentedDesignExample = parseDesignOutput(indentedDesignExample);
    assert.equal(parsedIndentedDesignExample.title, "Real Design");
    assert.deepEqual(parsedIndentedDesignExample.targetRepos, []);
    assert.ok(parsedIndentedDesignExample.markdown.includes('"title":"Example"'));

    // 50. Invalid recognized review records are validated even when they are not final metadata
    for (const variant of [
        'Verdict: GO\n\n```json\n{"verdict":"MAYBE","findings":["[suggestion] Minor"]}\n```\n\nAdditional notes.',
        'Verdict: GO\n\n{"verdict":"MAYBE","findings":["[suggestion] Minor"]}\n\nAdditional notes.',
    ]) {
        const parsedInvalidReviewRecord = parseReviewOutput(variant);
        assert.equal(parsedInvalidReviewRecord.unparseable, true);
        assert.equal(parsedInvalidReviewRecord.verdict, "NO-GO");
        assert.equal(parsedInvalidReviewRecord.pass, false);
    }

    // 51. Empty array elements and ambiguous separators fail closed rather than erasing findings
    for (const malformedReview of [
        '{"verdict":"GO","findings":[,]}',
        '{"verdict":"GO","findings":["[suggestion] Minor"; "Token leak"]}',
        '{"verdict":"GO","findings":[{"issue":"Minor"} {"issue":"Token leak"}]}',
    ]) {
        for (const variant of [malformedReview, `\`\`\`json\n${malformedReview}\n\`\`\``]) {
            const parsedMalformedReview = parseReviewOutput(variant);
            assert.equal(parsedMalformedReview.unparseable, true, `expected unparseable for ${variant}`);
            assert.equal(parsedMalformedReview.verdict, "NO-GO");
            assert.equal(parsedMalformedReview.pass, false);
        }
    }
});
