// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { describe, it } from "node:test";
import {
    buildAreaPathWiqlClause,
    decodeUserFromJwt,
    fetchAdoPrBasicRest,
    fetchWorkItemsBatchRest,
    listTaggedFeatureIdsRest,
} from "../core/ado-rest.ts";
import { loadConfig } from "../core/config.ts";
import { decodeAdoPrArtifactLink, inspectFeaturesBatchLive, type FeatureLiveState } from "../core/feature-state.ts";
import { parsePrUrl } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import {
    computeWorkspaceAnalytics,
    groupRunsIntoFeatures,
    normalizeFeatureTitle,
    readSafeRunArtifact,
    startDashboardServer,
    type EnrichedRunSummary,
} from "../dashboard/server.ts";
import { parseUnifiedDiff, renderMarkdown } from "../dashboard-app/src/utils/markdown.ts";

describe("ado-rest fast client", () => {
    it("fetches batched work items, WIQL tagged features, and PR metadata over direct REST", async () => {
        const config = loadConfig(process.cwd());
        const mockFetch = (async (url: string | URL) => {
            const u = String(url);
            if (u.includes("/_apis/wit/wiql")) {
                return new Response(JSON.stringify({ workItems: [{ id: 3755243 }, { id: 3774178 }] }), { status: 200 });
            }
            if (u.includes("/_apis/wit/workitems?ids=")) {
                return new Response(
                    JSON.stringify({
                        value: [
                            {
                                id: 3755243,
                                fields: {
                                    "System.Title": "Passkey 1st MFA",
                                    "System.WorkItemType": "Feature",
                                    "System.State": "Active",
                                    "System.Tags": "software-factory; authapp",
                                },
                                relations: [
                                    { rel: "System.LinkTypes.Hierarchy-Forward", url: "https://dev.azure.com/org/_apis/wit/workItems/3859763" },
                                ],
                            },
                        ],
                    }),
                    { status: 200 },
                );
            }
            if (u.includes("/pullrequests/18440151")) {
                return new Response(
                    JSON.stringify({
                        title: "PBI-1",
                        status: "active",
                        isDraft: false,
                        sourceRefName: "refs/heads/sf/pbi-1",
                        lastMergeSourceCommit: { commitId: "abcdef1234" },
                    }),
                    { status: 200 },
                );
            }
            return new Response("not found", { status: 404 });
        }) as typeof globalThis.fetch;

        const ids = await listTaggedFeatureIdsRest(config, { token: "tok", fetchFn: mockFetch });
        assert.deepEqual(ids, [3755243, 3774178]);

        const map = await fetchWorkItemsBatchRest(config, [3755243], { token: "tok", fetchFn: mockFetch });
        assert.equal(map.get(3755243)?.title, "Passkey 1st MFA");
        assert.deepEqual(map.get(3755243)?.childIds, [3859763]);

        const parsed = parsePrUrl("https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151");
        const pr = await fetchAdoPrBasicRest(parsed, { token: "tok", fetchFn: mockFetch });
        assert.equal(pr?.headBranch, "sf/pbi-1");
        assert.equal(pr?.state, "active");
    });

    it("scopes WIQL feature discovery by ADO area path, supports multi-path and wildcard overrides", async () => {
        assert.equal(
            buildAreaPathWiqlClause("Engineering\\Auth Client"),
            " AND [System.AreaPath] UNDER 'Engineering\\Auth Client'",
        );
        assert.equal(
            buildAreaPathWiqlClause("Engineering\\Auth Client\\Broker\\Android; Engineering\\Auth Client\\Android Authenticator App"),
            " AND ([System.AreaPath] UNDER 'Engineering\\Auth Client\\Broker\\Android' OR [System.AreaPath] UNDER 'Engineering\\Auth Client\\Android Authenticator App')",
        );
        assert.equal(buildAreaPathWiqlClause("*"), "");
        assert.equal(buildAreaPathWiqlClause(""), "");

        const queries: string[] = [];
        const captureFetch = (async (_url: string | URL, init?: RequestInit) => {
            const parsed = JSON.parse(String(init?.body ?? "{}")) as { query?: string };
            if (parsed.query) queries.push(parsed.query);
            return new Response(JSON.stringify({ workItems: [{ id: 3755243 }] }), { status: 200 });
        }) as typeof globalThis.fetch;

        const defaultCfg = loadConfig(process.cwd(), { ...process.env, SF_ADO_AREA_PATH: undefined });
        await listTaggedFeatureIdsRest(defaultCfg, { token: "tok", fetchFn: captureFetch });
        assert.match(queries[0], /\[System\.AreaPath\] UNDER 'Engineering\\Auth Client'/);
        assert.match(queries[0], /\[System\.State\] <> 'Removed'/);

        const wildcardCfg = loadConfig(process.cwd(), { ...process.env, SF_ADO_AREA_PATH: "*" });
        await listTaggedFeatureIdsRest(wildcardCfg, { token: "tok", fetchFn: captureFetch });
        assert.doesNotMatch(queries[1], /\[System\.AreaPath\] UNDER/);
    });

    it("decodes vstfs Git PullRequestId artifact links to canonical AuthLibrariesApiReview Design PRs and ignores PBI prose PR citations", async () => {
        const decoded = decodeAdoPrArtifactLink(
            "vstfs:///Git/PullRequestId/77f0161c-4567-4cec-a336-29ca6d5459d9%2fdad996e9-1c8b-4403-8efd-462caaa962e1%2f30290",
            "https://dev.azure.com/IdentityDivision",
        );
        assert.equal(
            decoded,
            "https://dev.azure.com/IdentityDivision/77f0161c-4567-4cec-a336-29ca6d5459d9/_git/dad996e9-1c8b-4403-8efd-462caaa962e1/pullrequest/30290",
        );

        const cfg = loadConfig(process.cwd());
        const mockFetch = (async (url: string | URL) => {
            const u = String(url);
            if (u.includes("workitems?ids=3774178")) {
                return new Response(JSON.stringify({
                    value: [{
                        id: 3774178,
                        fields: {
                            "System.Title": "[Android] Backup and Restore UI/UX Improvements",
                            "System.WorkItemType": "Feature",
                            "System.State": "Committed",
                            "System.Tags": "software-factory",
                        },
                        relations: [
                            { rel: "System.LinkTypes.Hierarchy-Forward", url: "https://dev.azure.com/IdentityDivision/_apis/wit/workItems/3859999" },
                            { rel: "ArtifactLink", url: "vstfs:///Git/PullRequestId/77f0161c-4567-4cec-a336-29ca6d5459d9%2fdad996e9-1c8b-4403-8efd-462caaa962e1%2f30290" },
                        ],
                    }],
                }), { status: 200 });
            }
            if (u.includes("workitems?ids=3859999")) {
                return new Response(JSON.stringify({
                    value: [{
                        id: 3859999,
                        fields: {
                            "System.Title": "FRX Restore Screen (SCREEN-3)",
                            "System.WorkItemType": "Product Backlog Item",
                            "System.State": "Committed",
                            "System.Description": "Requirements source: https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18420437",
                        },
                        relations: [],
                    }],
                }), { status: 200 });
            }
            if (u.includes("/pullrequests/30290")) {
                return new Response(JSON.stringify({
                    title: "[Android] Backup and Restore UI/UX Improvements - Engineering Design",
                    status: "active",
                    isDraft: false,
                    sourceRefName: "refs/heads/sf/design",
                    repository: { name: "AuthLibrariesApiReview", project: { name: "DevEx" } },
                    createdBy: { displayName: "Shahzaib Jameel", uniqueName: "shjameel@microsoft.com" },
                }), { status: 200 });
            }
            return new Response("not found", { status: 404 });
        }) as typeof globalThis.fetch;

        const fakeJwt = `eyJhbGciOiJSUzI1NiJ9.${Buffer.from(JSON.stringify({ name: "Shahzaib Jameel", upn: "shjameel@microsoft.com" })).toString("base64url")}.sig`;
        assert.deepEqual(decodeUserFromJwt(fakeJwt), { name: "Shahzaib Jameel", email: "shjameel@microsoft.com" });

        const [state] = await inspectFeaturesBatchLive(cfg, [3774178], { adoToken: "tok", fetchFn: mockFetch });
        assert.equal(state.designPrs.length, 1);
        assert.equal(state.designPrs[0].prNumber, 30290);
        assert.equal(state.designPrs[0].createdBy, "Shahzaib Jameel");
        assert.equal(state.designPrs[0].createdByEmail, "shjameel@microsoft.com");
        assert.equal(
            state.designPrs[0].url,
            "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/30290",
        );
        assert.equal(
            state.children[0].adoUrl,
            "https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/3859999",
        );
        // Requirements PR cited only in PBI description prose must NOT be treated as a code PR
        assert.equal(state.children[0].linkedPrs.length, 0);
        assert.equal(state.openCodePrs.length, 0);
        assert.equal(state.stage, "ready-to-code");
        assert.match(state.nextCommand, /\/sf-code pbiId:3859999/);
    });
});

describe("Team Dashboard server", () => {
    it("blocks path traversal in artifact reads", () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-art-"));
        const runDir = path.join(tmp, "run-1");
        mkdirSync(runDir, { recursive: true });
        writeFileSync(path.join(tmp, "secret.txt"), "top-secret", "utf8");
        writeFileSync(path.join(runDir, "design.md"), "# Design\nHello", "utf8");

        try {
            assert.equal(readSafeRunArtifact(runDir, "../secret.txt"), null);
            assert.equal(readSafeRunArtifact(runDir, "..\\secret.txt"), null);
            assert.equal(readSafeRunArtifact(runDir, "sub/file.md"), null);
            assert.equal(readSafeRunArtifact(runDir, "design.md")?.content, "# Design\nHello");
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("serves UI, runs, safe artifacts, live features, snapshot, worktrees, and rejects POST", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-dash-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const runDir = path.join(config.runsDir, "run-abc");
        mkdirSync(runDir, { recursive: true });
        writeFileSync(path.join(runDir, "design.md"), "# Passkey Design\nDetails here.", "utf8");
        writeFileSync(path.join(tmp, "outside.txt"), "nope", "utf8");

        store.upsertRun({
            id: "run-abc",
            workflow: "sf-design",
            status: "completed",
            phase: "Publish Design PR",
            featureId: "3755243",
            repo: "authenticator",
            artifactDir: runDir,
            summary: "Published design PR",
        });
        store.appendEvent("run-abc", "Independent Review", "Verdict: GO");

        const fakeFeature: FeatureLiveState = {
            featureId: 3755243,
            title: "Passkey 1st MFA",
            state: "Active",
            description: "Allow Passkey as 1st MFA.",
            acceptanceCriteria: "Works behind flight.",
            adoUrl: "https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/3755243",
            areaPath: "Engineering\\Auth Client\\Android Authenticator App",
            iterationPath: "Engineering\\Current",
            assignedTo: "Shahzaib",
            tags: ["software-factory"],
            stage: "watching-prs",
            designPrs: [],
            children: [],
            readyPbis: [],
            openCodePrs: [],
            nextCommand: "/sf-watch prUrl:https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
            summary: "1 open PR",
        };

        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            {
                config,
                store,
                listTaggedFeatureIdsFn: async () => [3755243],
                inspectFeatureLiveFn: async (_cfg, id) => ({ ...fakeFeature, featureId: id }),
            },
        );

        try {
            // 1. UI HTML & modular ES assets
            const htmlRes = await fetch(`${handle.url}/`);
            assert.equal(htmlRes.status, 200);
            assert.match(htmlRes.headers.get("content-type") ?? "", /text\/html/);
            assert.match(await htmlRes.text(), /Software Factory v2/);

            const cssRes = await fetch(`${handle.url}/assets/styles.css`);
            assert.equal(cssRes.status, 200);
            assert.match(cssRes.headers.get("content-type") ?? "", /text\/css/);

            const jsRes = await fetch(`${handle.url}/assets/app.js`);
            assert.equal(jsRes.status, 200);
            assert.match(jsRes.headers.get("content-type") ?? "", /text\/javascript/);

            const badAsset = await fetch(`${handle.url}/assets/..%2Fserver.ts`);
            assert.equal(badAsset.status, 404);

            // 2. Health & Analytics
            const health = (await (await fetch(`${handle.url}/api/health`)).json()) as { ok: boolean; workflows: string[]; qaEnabled: boolean };
            assert.equal(health.ok, true);
            assert.equal(health.qaEnabled, true);
            assert.deepEqual(health.workflows, ["sf-design", "sf-plan", "sf-code", "sf-watch", "sf-retire"]);

            const analytics = (await (await fetch(`${handle.url}/api/analytics`)).json()) as { totalRuns: number; stages: unknown[] };
            assert.equal(analytics.totalRuns, 1);
            assert.equal(analytics.stages.length, 5);

            // 3. Read-only enforcement (POST to non-QA -> 405; cross-origin QA POST -> 403)
            const postRes = await fetch(`${handle.url}/api/runs`, { method: "POST" });
            assert.equal(postRes.status, 405);

            const crossOriginQa = await fetch(`${handle.url}/api/qa/ask`, {
                method: "POST",
                headers: { "Content-Type": "application/json", Origin: "https://evil.example.com" },
                body: JSON.stringify({ scopeKey: "run:run-abc", question: "hi" }),
            });
            assert.equal(crossOriginQa.status, 403);

            // 4. Runs + Detail + Artifact + Path Traversal block
            const runsPayload = (await (await fetch(`${handle.url}/api/runs`)).json()) as { runs: Array<{ id: string }> };
            assert.equal(runsPayload.runs.length, 1);

            const detail = (await (await fetch(`${handle.url}/api/runs/run-abc`)).json()) as {
                events: unknown[];
                artifacts: Array<{ name: string }>;
            };
            assert.equal(detail.events.length, 1);
            assert.deepEqual(detail.artifacts.map((a) => a.name), ["design.md"]);

            const art = (await (await fetch(`${handle.url}/api/runs/run-abc/artifacts/design.md`)).json()) as { content: string };
            assert.match(art.content, /Passkey Design/);

            const traversal = await fetch(`${handle.url}/api/runs/run-abc/artifacts/..%2F..%2Foutside.txt`);
            assert.equal(traversal.status, 404);

            // 5. Team features + direct feature lookup
            const feats = (await (await fetch(`${handle.url}/api/features`)).json()) as { features: FeatureLiveState[]; cached: boolean };
            assert.equal(feats.features.length, 1);
            assert.equal(feats.features[0].featureId, 3755243);
            assert.equal(feats.cached, false);

            const featsCached = (await (await fetch(`${handle.url}/api/features`)).json()) as { cached: boolean };
            assert.equal(featsCached.cached, true);

            const single = (await (await fetch(`${handle.url}/api/features/3774178`)).json()) as { feature: FeatureLiveState };
            assert.equal(single.feature.featureId, 3774178);

            // 6. Snapshot v1 & Worktrees
            const snap = (await (await fetch(`${handle.url}/api/snapshot`)).json()) as { schemaVersion: number; runs: unknown[] };
            assert.equal(snap.schemaVersion, 1);
            assert.equal(snap.runs.length, 1);

            const wts = (await (await fetch(`${handle.url}/api/worktrees`)).json()) as { worktrees: unknown[] };
            assert.deepEqual(wts.worktrees, []);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("runs strictly read-only Ask Copilot Q&A via copilot CLI, persists answers, and resets cleanly", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-qa-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const capturedCalls: Array<{ cmd: string; args: readonly string[] }> = [];

        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            {
                config,
                store,
                qaRunner: async (cmd, args) => {
                    capturedCalls.push({ cmd, args });
                    return { stdout: "Verified in `BrokerOperationExecutor.kt:42`.", stderr: "", exitCode: 0, timedOut: false, durationMs: 35 };
                },
            },
        );

        try {
            const askRes = await fetch(`${handle.url}/api/qa/ask`, {
                method: "POST",
                headers: { "Content-Type": "application/json", Origin: handle.url },
                body: JSON.stringify({
                    scopeKey: "run:test-1",
                    question: "Is this flight off by default?",
                    pinnedContext: { kind: "design-section", title: "Flighting", excerpt: "defaultOff: true" },
                }),
            });
            assert.equal(askRes.status, 202);

            // Wait briefly for async background qaRunner to settle
            let entries: Array<{ status: string; answer: string | null }> = [];
            for (let i = 0; i < 20; i++) {
                const poll = (await (await fetch(`${handle.url}/api/qa?scope=run%3Atest-1`)).json()) as {
                    entries: Array<{ status: string; answer: string | null }>;
                };
                entries = poll.entries;
                if (entries[0]?.status === "completed") break;
                await new Promise((r) => setTimeout(r, 20));
            }
            assert.equal(entries.length, 1);
            assert.equal(entries[0].status, "completed");
            assert.match(entries[0].answer ?? "", /BrokerOperationExecutor\.kt:42/);

            // Verify copilot CLI was invoked strictly read-only
            assert.equal(capturedCalls.length, 1);
            assert.equal(capturedCalls[0].cmd, "copilot");
            assert.ok(capturedCalls[0].args.includes("--available-tools"));
            assert.ok(capturedCalls[0].args.includes("--no-ask-user"));
            assert.equal(capturedCalls[0].args.includes("edit"), false);
            assert.equal(capturedCalls[0].args.includes("powershell"), false);

            // Reset clears thread cleanly
            const resetRes = await fetch(`${handle.url}/api/qa/reset`, {
                method: "POST",
                headers: { "Content-Type": "application/json", Origin: handle.url },
                body: JSON.stringify({ scopeKey: "run:test-1" }),
            });
            assert.equal(resetRes.status, 200);
            const after = (await (await fetch(`${handle.url}/api/qa?scope=run%3Atest-1`)).json()) as { entries: unknown[] };
            assert.deepEqual(after.entries, []);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("reads subagent transcripts and AI credit attribution from Copilot session.db and events.jsonl", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-tr-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const sessRoot = path.join(tmp, "session-state");
        const sessDir = path.join(sessRoot, "sess-abc-123");
        mkdirSync(sessDir, { recursive: true });

        // Build synthetic session.db + events.jsonl matching Copilot CLI workflow schema
        const sdb = new DatabaseSync(path.join(sessDir, "session.db"));
        sdb.exec(`
            CREATE TABLE workflow_runs (run_id TEXT PRIMARY KEY, root_run_id TEXT, workflow_name TEXT, status TEXT);
            CREATE TABLE workflow_agents (run_id TEXT, agent_id TEXT, label TEXT, agent_type TEXT, status TEXT, requested_model TEXT, resolved_model TEXT, started_at_ms INTEGER, completed_at_ms INTEGER, active_ms INTEGER);
            CREATE TABLE workflow_credit_charges (run_id TEXT, charge_id TEXT, nano_aiu INTEGER);
            CREATE TABLE workflow_credit_charge_attribution (run_id TEXT, agent_id TEXT, charge_id TEXT);
            INSERT INTO workflow_runs VALUES ('run-tr-1', 'run-tr-1', 'sf-code', 'completed');
            INSERT INTO workflow_agents VALUES ('run-tr-1', 'ag-1', 'sf-code:build', 'code-builder', 'completed', 'gemini-4-neon', 'gemini-4-neon', 1000, 5000, 4000);
            INSERT INTO workflow_credit_charges VALUES ('run-tr-1', 'ch-1', 12500000000);
            INSERT INTO workflow_credit_charge_attribution VALUES ('run-tr-1', 'ag-1', 'ch-1');
        `);
        sdb.close();

        const events = [
            { id: "e1", type: "user.message", agentId: "ag-1", timestamp: "2026-12-27T10:00:00Z", data: { content: "Implement telemetry helper." } },
            { id: "e2", type: "assistant.message", agentId: "ag-1", timestamp: "2026-12-27T10:00:01Z", data: { turnId: "0", reasoningText: "Checking BrokerOperationExecutor first.", content: "", toolRequests: [{ id: "tc1" }] } },
            { id: "e3", type: "tool.execution_start", agentId: "ag-1", timestamp: "2026-12-27T10:00:02Z", data: { toolCallId: "tc1", toolName: "view", arguments: { path: "common/Foo.kt", view_range: [1, 40] } } },
            { id: "e4", type: "tool.execution_complete", agentId: "ag-1", timestamp: "2026-12-27T10:00:03Z", data: { toolCallId: "tc1", success: true, result: { content: "class Foo" } } },
            { id: "e5", type: "assistant.message", agentId: "ag-1", timestamp: "2026-12-27T10:00:04Z", data: { turnId: "1", content: "{\"status\":\"completed\",\"summary\":\"Done\"}" } },
        ];
        writeFileSync(path.join(sessDir, "events.jsonl"), events.map((e) => JSON.stringify(e)).join("\n") + "\n", "utf8");

        store.upsertRun({ id: "run-tr-1", workflow: "sf-code", status: "completed", repo: "common", sessionId: "sess-abc-123" });

        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            { config, store, sessionStateRoot: sessRoot },
        );

        try {
            const res = await fetch(`${handle.url}/api/runs/run-tr-1/transcript`);
            assert.equal(res.status, 200);
            const data = (await res.json()) as {
                available: boolean;
                totalCredits: number;
                agents: Array<{ label: string; toolCallCount: number; thoughtCount: number; credits: number }>;
                transcript: Array<{ kind: string; toolTarget?: string; toolOutput?: string }>;
            };
            assert.equal(data.available, true);
            assert.equal(data.totalCredits, 12.5);
            assert.equal(data.agents.length, 1);
            assert.equal(data.agents[0].toolCallCount, 1);
            assert.equal(data.agents[0].thoughtCount, 1);
            assert.equal(data.transcript.some((i) => i.kind === "tool_call" && i.toolTarget === "common/Foo.kt:1-40" && i.toolOutput === "class Foo"), true);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("batches multi-feature ADO reads into 2 REST calls and serves stale-while-revalidate SQLite cache instantly", async () => {
        const config = loadConfig(process.cwd());
        const seenBatchUrls: string[] = [];
        const mockFetch = (async (url: string | URL) => {
            const u = String(url);
            if (u.includes("/_apis/wit/workitems?ids=")) {
                seenBatchUrls.push(u);
                if (u.includes("1001,1002")) {
                    return new Response(JSON.stringify({
                        value: [
                            { id: 1001, fields: { "System.Title": "Feature A", "System.WorkItemType": "Feature", "System.State": "Active" }, relations: [{ rel: "System.LinkTypes.Hierarchy-Forward", url: "https://dev.azure.com/o/_apis/wit/workItems/2001" }] },
                            { id: 1002, fields: { "System.Title": "Feature B", "System.WorkItemType": "Feature", "System.State": "Active" }, relations: [{ rel: "System.LinkTypes.Hierarchy-Forward", url: "https://dev.azure.com/o/_apis/wit/workItems/2002" }] },
                        ],
                    }), { status: 200 });
                }
                return new Response(JSON.stringify({
                    value: [
                        { id: 2001, fields: { "System.Title": "PBI A1", "System.WorkItemType": "Product Backlog Item", "System.State": "New", "System.Tags": "repo:common" }, relations: [] },
                        { id: 2002, fields: { "System.Title": "PBI B1", "System.WorkItemType": "Product Backlog Item", "System.State": "Done", "System.Tags": "repo:broker" }, relations: [] },
                    ],
                }), { status: 200 });
            }
            return new Response("not found", { status: 404 });
        }) as typeof globalThis.fetch;

        const batchResults = await inspectFeaturesBatchLive(config, [1001, 1002], { adoToken: "tok", fetchFn: mockFetch });
        assert.equal(seenBatchUrls.length, 2); // Exactly 1 batch for features + 1 batch for all child PBIs!
        assert.equal(batchResults.length, 2);
        assert.equal(batchResults.find((f) => f.featureId === 1001)?.stage, "ready-to-code");
        assert.equal(batchResults.find((f) => f.featureId === 1002)?.stage, "complete");

        // Verify persisted SQLite stale-while-revalidate on ?fast=1 returns cached rows immediately!
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-swr-"));
        const dbPath = path.join(tmp, "sf.sqlite");
        const preStore = new RunStore(dbPath);
        preStore.saveCachedFeatures(batchResults, new Set([1001]));
        preStore.close();

        const serverStore = new RunStore(dbPath);
        let liveRefreshed = false;
        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            {
                config: loadConfig(tmp, { ...process.env, SF_HOME: tmp }),
                store: serverStore,
                listTaggedFeatureIdsFn: async () => {
                    await new Promise((r) => setTimeout(r, 80));
                    liveRefreshed = true;
                    return [1001, 1002];
                },
                inspectFeatureLiveFn: async (_cfg, id) => batchResults.find((f) => f.featureId === id)!,
            },
        );
        try {
            const t0 = Date.now();
            const fastRes = (await (await fetch(`${handle.url}/api/features?fast=1`)).json()) as {
                features: FeatureLiveState[];
                cached: boolean;
                refreshing: boolean;
            };
            const elapsed = Date.now() - t0;
            assert.equal(fastRes.cached, true);
            assert.equal(fastRes.refreshing, true);
            assert.equal(fastRes.features.length, 2);
            assert.ok(elapsed < 60, `Expected instant cached reply, got ${elapsed}ms`);

            // Wait for background refresh to finish cleanly before closing store
            await new Promise((r) => setTimeout(r, 150));
            assert.equal(liveRefreshed, true);
        } finally {
            await handle.close();
            serverStore.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("groups design, plan, and multiple code runs into one feature by ADO ID, lineage, or normalized title", async () => {
        assert.equal(
            normalizeFeatureTitle("Add Broker IPC Call Retry-Count & Strategy Telemetry in common"),
            normalizeFeatureTitle("Broker IPC Call Retry-Count & Strategy Telemetry"),
        );

        const mkRun = (overrides: Partial<EnrichedRunSummary> & { id: string; workflow: EnrichedRunSummary["workflow"] }): EnrichedRunSummary => ({
            status: "completed",
            phase: "Independent Review",
            featureId: null,
            pbiId: null,
            repo: "common",
            branch: null,
            worktreePath: null,
            prUrl: null,
            artifactDir: null,
            sessionId: null,
            summary: null,
            error: null,
            metrics: null,
            startedAt: "2026-12-25T23:38:00.000Z",
            updatedAt: "2026-12-25T23:49:00.000Z",
            finishedAt: "2026-12-25T23:49:00.000Z",
            durationMs: 60_000,
            displayTitle: "Broker IPC Call Retry-Count & Strategy Telemetry",
            usage: { sessionId: null, subagentCount: 2, totalCredits: 50, totalActiveMs: 60_000, models: [] },
            inferredMetrics: {},
            lineageRunIds: [],
            ...overrides,
        });

        const groups = groupRunsIntoFeatures([
            // Local-only feature: design + plan + 2 code runs linked by lineage + normalized title
            mkRun({
                id: "run-design-1",
                workflow: "sf-design",
                displayTitle: "Add Broker IPC Call Retry-Count & Strategy Telemetry in common",
                startedAt: "2026-12-25T23:38:00.000Z",
                updatedAt: "2026-12-25T23:49:00.000Z",
                usage: { sessionId: null, subagentCount: 3, totalCredits: 249, totalActiveMs: 1, models: [] },
            }),
            mkRun({
                id: "run-plan-1",
                workflow: "sf-plan",
                repo: "common,broker",
                displayTitle: "Broker IPC Call Retry-Count & Strategy Telemetry",
                startedAt: "2026-12-25T23:50:00.000Z",
                updatedAt: "2026-12-25T23:55:00.000Z",
                usage: { sessionId: null, subagentCount: 2, totalCredits: 124, totalActiveMs: 1, models: [] },
            }),
            mkRun({
                id: "run-code-1",
                workflow: "sf-code",
                repo: "common",
                displayTitle: "Broker IPC Call Retry-Count & Strategy Telemetry in common",
                lineageRunIds: ["run-design-1", "run-plan-1"],
                startedAt: "2026-12-25T23:56:00.000Z",
                updatedAt: "2026-12-26T00:12:00.000Z",
                usage: { sessionId: null, subagentCount: 4, totalCredits: 187.5, totalActiveMs: 1, models: [] },
            }),
            mkRun({
                id: "run-code-2",
                workflow: "sf-code",
                repo: "broker",
                displayTitle: "Mirror ipc_attempt_count in broker4j",
                lineageRunIds: ["run-plan-1"],
                startedAt: "2026-12-26T00:15:00.000Z",
                updatedAt: "2026-12-26T00:20:00.000Z",
                usage: { sessionId: null, subagentCount: 2, totalCredits: 40, totalActiveMs: 1, models: [] },
            }),
            // Distinct ADO features with same title must NEVER merge
            mkRun({
                id: "run-ado-a",
                workflow: "sf-design",
                featureId: "111",
                displayTitle: "Passkey 1st MFA Registration Scopes",
                startedAt: "2026-12-24T10:00:00.000Z",
                updatedAt: "2026-12-24T10:05:00.000Z",
            }),
            mkRun({
                id: "run-ado-b",
                workflow: "sf-design",
                featureId: "222",
                displayTitle: "Passkey 1st MFA Registration Scopes",
                startedAt: "2026-12-24T11:00:00.000Z",
                updatedAt: "2026-12-24T11:05:00.000Z",
            }),
        ]);

        assert.equal(groups.length, 3);
        const local = groups[0];
        assert.equal(local.key, "local:run-design-1");
        assert.equal(local.runCount, 4);
        assert.equal(local.totalCredits, 600.5);
        assert.equal(local.totalSubagents, 11);
        assert.deepEqual(local.repos, ["broker", "common"]);
        assert.equal(local.stages["sf-design"].length, 1);
        assert.equal(local.stages["sf-plan"].length, 1);
        assert.equal(local.stages["sf-code"].length, 2);
        assert.equal(local.stages["sf-watch"].length, 0);
        assert.equal(local.latestWorkflow, "sf-code");

        // Also verify standalone sf-watch runs (without featureId) merge into their owning sf-code Feature
        // via shared branch / pbiId / prUrl instead of creating a duplicate "PR Watch" card!
        const watchAttachedGroups = groupRunsIntoFeatures([
            mkRun({
                id: "code-3859999",
                workflow: "sf-code",
                featureId: "3774178",
                pbiId: "3859999",
                repo: "authenticator",
                branch: "sf/pbi-3859999-android-backup-and-restore-u",
                displayTitle: "[Android] Backup and Restore UI/UX Improvements",
            }),
            mkRun({
                id: "watch-18494411-a",
                workflow: "sf-watch",
                featureId: null,
                pbiId: null,
                repo: "authenticator",
                branch: "sf/pbi-3859999-android-backup-and-restore-u",
                prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
                displayTitle: "PR Watch · 18494411",
            }),
            mkRun({
                id: "watch-18494411-b",
                workflow: "sf-watch",
                featureId: null,
                pbiId: null,
                repo: "authenticator",
                branch: null,
                prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
                displayTitle: "PR Watch · 18494411",
            }),
        ]);
        assert.equal(watchAttachedGroups.length, 1);
        assert.equal(watchAttachedGroups[0].featureId, "3774178");
        assert.equal(watchAttachedGroups[0].stages["sf-code"].length, 1);
        assert.equal(watchAttachedGroups[0].stages["sf-watch"].length, 2);

        // Also verify /api/runs and /api/local-features group artifacts live on disk
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-grp-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const dDir = path.join(config.runsDir, "design-run-1");
        const cDir = path.join(config.runsDir, "code-run-1");
        mkdirSync(dDir, { recursive: true });
        mkdirSync(cDir, { recursive: true });
        writeFileSync(path.join(dDir, "design-meta.json"), JSON.stringify({ title: "Unified Feature Demo" }), "utf8");
        writeFileSync(path.join(cDir, "task.md"), `# PBI-1\nSee ${path.join(dDir, "design.md")}\n`, "utf8");

        store.upsertRun({ id: "design-run-1", workflow: "sf-design", status: "completed", repo: "common", artifactDir: dDir });
        store.upsertRun({ id: "code-run-1", workflow: "sf-code", status: "completed", repo: "common", artifactDir: cDir });

        const handle = await startDashboardServer({ port: 0, host: "127.0.0.1" }, { config, store });
        try {
            const runsRes = (await (await fetch(`${handle.url}/api/runs`)).json()) as {
                runs: unknown[];
                featureGroups: Array<{ key: string; title: string; runCount: number }>;
            };
            assert.equal(runsRes.runs.length, 2);
            assert.equal(runsRes.featureGroups.length, 1);
            assert.equal(runsRes.featureGroups[0].title, "Unified Feature Demo");
            assert.equal(runsRes.featureGroups[0].runCount, 2);

            const lfRes = (await (await fetch(`${handle.url}/api/local-features`)).json()) as {
                featureGroups: Array<{ key: string; runCount: number }>;
            };
            assert.equal(lfRes.featureGroups.length, 1);
            assert.equal(lfRes.featureGroups[0].runCount, 2);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("reconciles stale running rows in sf.sqlite against Copilot session.db workflow_runs terminal state", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-reconcile-"));
        const sessionsRoot = path.join(tmp, "session-state");
        const sessionId = "sess-timeout-1";
        const sessionDir = path.join(sessionsRoot, sessionId);
        mkdirSync(sessionDir, { recursive: true });

        const sdb = new DatabaseSync(path.join(sessionDir, "session.db"));
        sdb.exec(`
            CREATE TABLE workflow_runs (
                run_id TEXT PRIMARY KEY,
                root_run_id TEXT,
                status TEXT,
                error TEXT,
                completed_at_ms INTEGER
            );
        `);
        sdb.prepare(
            "INSERT INTO workflow_runs (run_id, root_run_id, status, error, completed_at_ms) VALUES (?, ?, ?, ?, ?)",
        ).run("zombie-run-1", "zombie-run-1", "error", "Workflow limit timeoutSeconds=7200.0 was reached", Date.now());
        sdb.close();

        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        store.upsertRun({
            id: "zombie-run-1",
            workflow: "sf-watch",
            status: "running",
            phase: "Repair & Verify",
            repo: "authenticator",
            sessionId,
        });

        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            { config, store, sessionStateRoot: sessionsRoot },
        );
        try {
            const runsRes = (await (await fetch(`${handle.url}/api/runs`)).json()) as {
                runs: Array<{ id: string; status: string; error: string | null }>;
            };
            assert.equal(runsRes.runs.length, 1);
            assert.equal(runsRes.runs[0].status, "failed");
            assert.match(runsRes.runs[0].error ?? "", /timeoutSeconds=7200/);

            // Persisted back to sf.sqlite so subsequent reads stay clean
            const persisted = store.getRun("zombie-run-1");
            assert.equal(persisted?.status, "failed");
            assert.ok(persisted?.finishedAt);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("counts only 1-round GO runs in firstPassRatePct, handles fast=1 refresh errors safely, and renders 4-backtick / metadata fences without hanging", async () => {
        const store = new RunStore(":memory:");
        store.upsertRun({ id: "r-go", workflow: "sf-code", status: "completed", metrics: { reviewRounds: 1, verdict: "GO" } });
        store.upsertRun({ id: "r-revise", workflow: "sf-code", status: "completed", metrics: { reviewRounds: 1, verdict: "REVISE" } });
        const analytics = computeWorkspaceAnalytics(store.listRuns({ limit: 10 }));
        const codeStage = analytics.stages.find((s) => s.workflow === "sf-code");
        assert.equal(codeStage?.firstPassRatePct, 50);

        // 4-backtick fences and metadata fences must render cleanly without infinite loops
        const html = renderMarkdown("````ts title=\"demo.ts\"\nconst x = 1;\n````\n\n```kotlin linenums\nval y = 2\n```\n");
        assert.match(html, /const x = 1;/);
        assert.match(html, /val y = 2/);

        // parseUnifiedDiff must treat +++counter; / ---counter; inside hunks as real adds/dels, NOT metadata!
        const parsedDiff = parseUnifiedDiff(
            "diff --git a/Counter.kt b/Counter.kt\n" +
            "--- a/Counter.kt\n" +
            "+++ b/Counter.kt\n" +
            "@@ -1,2 +1,2 @@\n" +
            "---counter;\n" +
            "+++counter;\n",
        );
        assert.equal(parsedDiff.length, 1);
        assert.equal(parsedDiff[0].additions, 1);
        assert.equal(parsedDiff[0].deletions, 1);
        assert.ok(parsedDiff[0].lines.some((l) => l.kind === "add" && l.text === "+++counter;"));
        assert.ok(parsedDiff[0].lines.some((l) => l.kind === "del" && l.text === "---counter;"));

        // Background fast=1 refresh rejection must be caught cleanly while preserving stale cache,
        // and non-loopback Host headers must be rejected with 403 (DNS-rebinding protection).
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-bg-err-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const staleFeature: FeatureLiveState = {
            featureId: 2001, title: "Cached Feature", state: "Active", description: "", acceptanceCriteria: "",
            adoUrl: "https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/2001",
            areaPath: "Engineering\\Auth Client", iterationPath: "", assignedTo: null, tags: ["software-factory"],
            stage: "needs-design", designPrs: [], children: [], readyPbis: [], openCodePrs: [],
            nextCommand: "/sf-design featureId:2001", summary: "Cached",
        };
        store.saveCachedFeatures([staleFeature], new Set([2001]));
        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            {
                config,
                store,
                listTaggedFeatureIdsFn: async () => { throw new Error("Simulated ADO 503"); },
            },
        );
        try {
            // DNS-rebinding Host header test via node:http (fetch disallows overriding Host)
            const httpMod = await import("node:http");
            const rebindStatus = await new Promise<number>((resolve, reject) => {
                const req = httpMod.request(
                    { host: "127.0.0.1", port: handle.port, path: "/api/health", headers: { Host: "evil.attacker.com" } },
                    (resp) => {
                        resp.resume();
                        resolve(resp.statusCode ?? 0);
                    },
                );
                req.on("error", reject);
                req.end();
            });
            assert.equal(rebindStatus, 403);

            const res = (await (await fetch(`${handle.url}/api/features?fast=1`)).json()) as { features: FeatureLiveState[] };
            assert.equal(res.features.length, 1);
            await new Promise((r) => setTimeout(r, 60));
            // Server stays alive and serves stale cached feature after background error
            const res2 = (await (await fetch(`${handle.url}/api/features?fast=1`)).json()) as { features: FeatureLiveState[] };
            assert.equal(res2.features.length, 1);
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
