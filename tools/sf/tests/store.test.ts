// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { RunStore } from "../core/store.ts";

describe("RunStore", () => {
    it("persists runs, events, filters, and exports atomic v1 snapshots", () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-store-"));
        const dbPath = path.join(tmp, "sf.sqlite");
        const store = new RunStore(dbPath);
        try {
            const created = store.upsertRun({
                id: "run-1",
                workflow: "sf-code",
                featureId: "3755243",
                pbiId: "3859763",
                repo: "authenticator",
                branch: "sf/pbi-3859763",
            });
            assert.equal(created.status, "running");
            assert.equal(created.finishedAt, null);

            store.appendEvent("run-1", "Build & Verify", "Local detekt + tests passed.");
            const completed = store.upsertRun({
                id: "run-1",
                workflow: "sf-code",
                status: "completed",
                prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
                summary: "Published draft PR",
            });
            assert.equal(completed.status, "completed");
            assert.ok(completed.finishedAt);
            assert.equal(completed.pbiId, "3859763");

            store.upsertRun({
                id: "run-2",
                workflow: "sf-watch",
                status: "running",
                repo: "common",
                prUrl: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3399",
            });

            assert.equal(store.listRuns().length, 2);
            assert.equal(store.listRuns({ workflow: "sf-watch" }).length, 1);
            assert.equal(store.listRuns({ featureId: "3755243" }).length, 1);
            assert.equal(store.listEvents("run-1").length, 1);

            const snapPath = path.join(tmp, "snapshot.v1.json");
            const snap = store.exportSnapshot(snapPath);
            assert.equal(snap.schemaVersion, 1);
            assert.equal(snap.runs.length, 2);
            const parsed = JSON.parse(readFileSync(snapPath, "utf8")) as { schemaVersion: number; runs: unknown[] };
            assert.equal(parsed.schemaVersion, 1);
            assert.equal(parsed.runs.length, 2);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("returns the newest bounded QA messages in chronological order", () => {
        const store = new RunStore(":memory:");
        try {
            for (let i = 1; i <= 5; i++) {
                store.createQaMessage({ id: `qa-${i}`, scopeKey: "feature:1", question: `Question ${i}` });
            }
            const latestTwo = store.listQaMessages("feature:1", 2);
            assert.deepEqual(
                latestTwo.map((m) => m.id),
                ["qa-4", "qa-5"],
            );
        } finally {
            store.close();
        }
    });
});
