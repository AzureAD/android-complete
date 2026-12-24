// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import {
    fetchAdoPrBasicRest,
    fetchWorkItemsBatchRest,
    listTaggedFeatureIdsRest,
} from "../core/ado-rest.ts";
import { loadConfig } from "../core/config.ts";
import type { FeatureLiveState } from "../core/feature-state.ts";
import { parsePrUrl } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { readSafeRunArtifact, startDashboardServer } from "../dashboard/server.ts";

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
            // 1. UI HTML
            const htmlRes = await fetch(`${handle.url}/`);
            assert.equal(htmlRes.status, 200);
            assert.match(htmlRes.headers.get("content-type") ?? "", /text\/html/);
            assert.match(await htmlRes.text(), /Software Factory v2/);

            // 2. Health
            const health = (await (await fetch(`${handle.url}/api/health`)).json()) as { ok: boolean; workflows: string[] };
            assert.equal(health.ok, true);
            assert.deepEqual(health.workflows, ["sf-design", "sf-plan", "sf-code", "sf-watch"]);

            // 3. Read-only enforcement (POST -> 405)
            const postRes = await fetch(`${handle.url}/api/runs`, { method: "POST" });
            assert.equal(postRes.status, 405);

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
});
