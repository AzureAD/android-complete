// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import path from "node:path";
import { actor, adoObserverFixture, fixture, requirements } from "./helpers.ts";
import test from "node:test";
import { Lifecycle } from "../core/lifecycle.ts";
import { now } from "../core/lifecycle-store.ts";
import { ExternalProvider, SOFTWARE_FACTORY_PR_LABEL } from "../providers/external.ts";
import { sourcePins } from "../runtime/sources.ts";
import { systemRunner, type CommandRunner } from "../providers/cli.ts";
import type { Configuration, Json, PlannedItem, RepositoryTarget, WorkItem } from "../core/lifecycle-contracts.ts";
import type { LocalImplementationInput, RepairPublicationInput } from "../providers/provider.ts";
import { FactoryError, object } from "../core/contracts.ts";
import { capturePublicationSource } from "../../../.github/extensions/CodeFeature/workflow.mjs";

const config = (): Configuration => ({
    repositories: { broker: { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "fixture-user", localPath: "." } },
    boards: { organization: "boards-org", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
});
const item: PlannedItem = { id: "A", title: "Compatibility", repository: "broker", description: "Complete implementation details.", requirementIds: ["R1"], acceptanceCriteria: ["Preserve compatibility."], dependsOn: [], files: ["A.kt"], tests: ["Compatibility test"] };
const wi: WorkItem = { key: "A", adoId: 42, title: item.title, repository: "broker", status: "Committed", url: "https://dev.azure.com/boards-org/Engineering/_workitems/edit/42" };

test("GitHub/GHE dispatch uses scoped credentials and stdin, never global account switching", async () => {
    const calls: { command: string; args: string[]; input?: string; env?: NodeJS.ProcessEnv }[] = [];
    const runner: CommandRunner = {
        run: async (command, args, options = {}) => {
            calls.push({ command, args, input: options.input, env: options.env });
            if (args[0] === "auth") return "fixture-token";
            if (args[0] === "api") return JSON.stringify({ name: "dev" });
            return "https://msft.ghe.com/example/broker/pull/9";
        },
    };
    const provider = new ExternalProvider(runner, async () => { throw new Error("No ADO request expected."); });
    await provider.dispatch(config(), item, wi, "operation-marker");
    const dispatch = calls.find((call) => call.args[0] === "agent-task");
    assert.ok(dispatch);
    assert.deepEqual(dispatch.args.slice(0, 4), ["agent-task", "create", "-F", "-"]);
    assert.ok(dispatch.args.some((arg) => arg === "msft.ghe.com/example/broker"));
    assert.match(dispatch.input || "", /Fixes AB#42/);
    assert.match(dispatch.input || "", /operation-marker/);
    assert.match(dispatch.input || "", /Compatibility test/);
    assert.equal(dispatch.env?.GH_HOST, "msft.ghe.com");
    assert.equal(dispatch.env?.GH_TOKEN, "fixture-token");
    assert.equal(calls.some((call) => call.args.some((arg) => arg === "switch")), false);
    assert.ok(calls.filter((call) => call.args[0] === "auth").every((call) =>
        call.args.some((arg) => arg === "fixture-user") && call.args.some((arg) => arg === "msft.ghe.com")));
});

test("GitHub Actions check-runs are included even when legacy commit statuses are empty", async () => {
    const provider = new ExternalProvider({
        run: async (_command, args) => {
            if (args[0] === "auth") return "fixture-token";
            const endpoint = args.at(-1)!;
            if (endpoint.includes("check-runs")) return JSON.stringify({ total_count: 1, check_runs: [{ status: "completed", conclusion: "success" }] });
            if (endpoint.endsWith("/status")) return JSON.stringify({ total_count: 0, state: "pending" });
            return JSON.stringify({ title: "Compatibility", html_url: "https://msft.ghe.com/example/broker/pull/9", state: "open", merged_at: null,
                head: { sha: "abc" }, base: { ref: "dev" }, body: "Fixes AB#42, not AB#420." });
        },
    });
    const result = await provider.inspectPr(config().repositories.broker!, 9, "A");
    assert.equal(result.checks, "passing");
    assert.deepEqual(result.workItemIds, [42, 420]);
    assert.equal(result.baseBranch, "dev");
});

test("ADO creation uses the board context, HTML escaping, and a durable correlation tag", async () => {
    let captured: { url: string; init?: RequestInit } | undefined;
    const provider = new ExternalProvider({
        run: async (command, args) => {
            assert.equal(command, "az");
            assert.ok(args.includes("499b84ac-1321-427f-aa17-267ca6975798"));
            return "fixture-ado-token";
        },
    }, async (input, init) => {
        captured = { url: String(input), init };
        return Response.json({ id: 42, fields: { "System.Title": item.title, "System.State": "New" } });
    });
    await provider.createWorkItem(config(), { ...item, description: "<script>not executable</script>" }, "unique-operation");
    assert.ok(captured);
    assert.match(captured.url, /dev\.azure\.com\/boards-org\/Engineering\/_apis\/wit\/workitems/);
    assert.equal(new Headers(captured.init?.headers).get("Content-Type"), "application/json-patch+json");
    const patch: { path: string; value: string }[] = JSON.parse(String(captured.init?.body));
    assert.match(patch.find((entry) => entry.path === "/fields/System.Description")?.value || "", /&lt;script&gt;/);
    assert.match(patch.find((entry) => entry.path === "/fields/System.Tags")?.value || "", /unique-operation/);
    assert.equal(patch.find((entry) => entry.path === "/fields/System.IterationPath")?.value, "Engineering\\Current");

    const defaultBoardConfig = config();
    defaultBoardConfig.boards.iterationPath = "";
    defaultBoardConfig.boards.areaPath = "";
    await provider.createWorkItem(defaultBoardConfig, item, "default-iteration-op");
    const defaultPatch: { path: string; value: string }[] = JSON.parse(String(captured.init?.body));
    assert.equal(defaultPatch.some((entry) => entry.path === "/fields/System.IterationPath"), false);
    assert.equal(defaultPatch.some((entry) => entry.path === "/fields/System.AreaPath"), false);
});

test("idempotent dispatch-status repair preserves existing tags and never reopens resolved work", async () => {
    let patch: { op: string; path: string; value: unknown }[] = [];
    const provider = new ExternalProvider({ run: async () => "fixture-token" }, async (_input, init) => {
        if (init?.method === "PATCH") { patch = JSON.parse(String(init.body)); return Response.json({ id: 42 }); }
        return Response.json({ id: 42, rev: 7, fields: { "System.Tags": "customer-tag", "System.State": "Resolved" } });
    });
    await provider.markDispatched(config(), wi, "status-marker");
    assert.equal(patch[0]?.op, "test");
    assert.equal(patch[0]?.value, 7);
    assert.equal(patch.find((entry) => entry.path === "/fields/System.State")?.value, "Resolved");
    assert.match(String(patch.find((entry) => entry.path === "/fields/System.Tags")?.value), /customer-tag; agent-dispatched; status-marker/);

    patch = [];
    const scrumProvider = new ExternalProvider({ run: async () => "fixture-token" }, async (_input, init) => {
        if (init?.method === "PATCH") { patch = JSON.parse(String(init.body)); return Response.json({ id: 42 }); }
        return Response.json({ id: 42, rev: 8, fields: { "System.WorkItemType": "Product Backlog Item", "System.Tags": "ai-generated", "System.State": "New" } });
    });
    const scrumResult = await scrumProvider.markDispatched(config(), wi, "scrum-marker") as { state: string };
    assert.equal(scrumResult.state, "Committed");
    assert.equal(patch.find((entry) => entry.path === "/fields/System.State")?.value, "Committed");
});

test("provider rejection is explicit and redirecting authenticated requests is forbidden", async () => {
    const provider = new ExternalProvider({ run: async () => "fixture-token" }, async (_input, init) => {
        assert.equal(init?.redirect, "error");
        return new Response("Not allowed", { status: 403 });
    });
    await assert.rejects(() => provider.createWorkItem(config(), item, "marker"), /HTTP 403/);
});

function git(cwd: string, ...args: string[]): string {
    return execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"] }).trim();
}

function publicationFixture(repo: RepositoryTarget, objectFormat: "sha1" | "sha256" = "sha1") {
    const f = fixture();
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const repoDir = path.join(f.workspace, "broker");
    const bare = path.join(f.directory, "remote.git");
    const origin = repo.provider === "github"
        ? `https://${repo.hostname}/${repo.slug}.git`
        : `https://dev.azure.com/boards-org/Engineering/_git/broker`;
    mkdirSync(repoDir);
    git(repoDir, "init", "--quiet", `--object-format=${objectFormat}`);
    git(repoDir, "config", "user.name", "Factory Test");
    git(repoDir, "config", "user.email", "factory@example.invalid");
    git(repoDir, "config", "core.autocrlf", "false");
    writeFileSync(path.join(repoDir, "A.kt"), "// baseline\n");
    git(repoDir, "add", "A.kt");
    git(repoDir, "commit", "--quiet", "-m", "Fixture");
    git(repoDir, "remote", "add", "origin", origin);
    git(repoDir, "update-ref", "refs/remotes/origin/dev", "HEAD");
    git(f.directory, "init", "--bare", "--quiet", `--object-format=${objectFormat}`, bare);
    git(repoDir, "push", "--quiet", bare, "HEAD:refs/heads/dev");
    const content = "class A { fun value() = \"reviewed\" }\n";
    writeFileSync(path.join(repoDir, "A.kt"), content);
    const files: LocalImplementationInput["files"] = [{ path: "A.kt", action: "write", content }];
    const sourceBinding = capturePublicationSource(repoDir, { id: item.id, baseBranch: repo.baseBranch }, { targetId: item.id, files });
    const implementation: LocalImplementationInput = {
        branch: "factory/ab-42-a", summary: "Implemented the reviewed compatibility guard.",
        files, roundsCompleted: 2, maxRounds: 3, reviewHistory: [], sourceBinding,
        verification: { passed: ["fixture test"], failed: [], blocked: [], deferred: [], unrun: [] },
    };
    const localConfig: Configuration = { ...config(), repositories: { broker: { ...repo, localPath: "broker" } } };
    return {
        f, repoDir, bare, origin, implementation, localConfig,
        marker: `software-factory-${"a".repeat(64)}`,
        cleanup: () => {
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE;
            else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            f.cleanup();
        },
    };
}

interface GitHubPr {
    number: number;
    html_url: string;
    state: string;
    merged_at: string | null;
    head: { ref: string; sha: string; repo: { full_name: string } };
    base: { ref: string; repo: { full_name: string } };
    user: { id: number; login: string };
    body: string;
}

function githubPublicationFixture(objectFormat: "sha1" | "sha256" = "sha1") {
    const local = publicationFixture(config().repositories.broker!, objectFormat);
    const state: {
        base: string; publisherId: number; publisherLogin: string; pr: GitHubPr | null;
        lookup: "normal" | "ambiguous" | "incomplete"; failAfterCreate: boolean;
        pushes: number; posts: number; body: string;
    } = {
        base: local.implementation.sourceBinding.base, publisherId: 7, publisherLogin: "fixture-user",
        pr: null, lookup: "normal", failAfterCreate: false, pushes: 0, posts: 0, body: "",
    };
    const runner: CommandRunner = {
        run: async (command, args, options = {}) => {
            if (command === "git") {
                if (args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                    state.pushes++;
                    const remoteIndex = args.indexOf(local.origin);
                    assert.ok(remoteIndex >= 0, "the only push must target the approved origin");
                    const rewritten = [...args];
                    rewritten[remoteIndex] = local.bare;
                    const result = await systemRunner.run(command, rewritten, options);
                    if (state.pr) state.pr.head.sha = git(local.repoDir, `--git-dir=${local.bare}`, "rev-parse", `refs/heads/${state.pr.head.ref}`);
                    return result;
                }
                return systemRunner.run(command, args, options);
            }
            if (command !== "gh") throw new Error("Unexpected ADO command.");
            if (args[0] === "auth") return "fixture-token";
            assert.equal(args[0], "api");
            const method = args[4];
            const endpoint = args[5]!;
            if (endpoint === "user") return JSON.stringify({ id: state.publisherId, login: state.publisherLogin });
            if (endpoint === "repos/example/broker") return JSON.stringify({ full_name: "example/broker" });
            if (endpoint === "repos/example/broker/branches/dev") return JSON.stringify({ commit: { sha: state.base } });
            if (endpoint === "repos/example/broker/pulls" && method === "POST") {
                state.posts++;
                const submitted = JSON.parse(options.input || "{}") as { head: string; base: string; body: string };
                const sha = git(local.repoDir, `--git-dir=${local.bare}`, "rev-parse", `refs/heads/${submitted.head}`);
                state.body = submitted.body;
                state.pr = {
                    number: 77, html_url: "https://msft.ghe.com/example/broker/pull/77", state: "open", merged_at: null,
                    head: { ref: submitted.head, sha, repo: { full_name: "example/broker" } },
                    base: { ref: submitted.base, repo: { full_name: "example/broker" } },
                    user: { id: state.publisherId, login: state.publisherLogin }, body: submitted.body,
                };
                if (state.failAfterCreate) throw new Error("Connection lost after PR creation.");
                return JSON.stringify({ number: 77 });
            }
            if (endpoint.startsWith("repos/example/broker/pulls?")) {
                if (state.lookup === "incomplete") return JSON.stringify(Array.from({ length: 100 }, () => ({ number: 77 })));
                if (state.lookup === "ambiguous") return JSON.stringify([{ number: 77 }, { number: 78 }]);
                return JSON.stringify(state.pr ? [{ number: state.pr.number }] : []);
            }
            if (endpoint === "repos/example/broker/pulls/77") return JSON.stringify(state.pr);
            throw new Error(`Unexpected GitHub endpoint: ${endpoint}`);
        },
    };
    return { ...local, state, provider: new ExternalProvider(runner, async () => { throw new Error("Unexpected HTTP request."); }) };
}

test("local publication pushes exactly the reviewed Git tree with an empty-ref lease", async () => {
    for (const format of ["sha1", "sha256"] as const) {
        const h = githubPublicationFixture(format);
        try {
            const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
            assert.equal(binding.headSha.length, format === "sha1" ? 40 : 64);
            assert.equal(git(h.repoDir, "rev-parse", `${binding.headSha}^{tree}`), h.implementation.sourceBinding.tree);
            assert.equal(git(h.repoDir, "rev-list", "--parents", "-n", "1", binding.headSha), `${binding.headSha} ${h.implementation.sourceBinding.base}`);
            const receipt = await h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding);
            assert.deepEqual(receipt, {
                submitted: true, mode: "local", provider: "github", marker: h.marker, branch: binding.branch,
                headSha: binding.headSha, prNumber: 77, url: "https://msft.ghe.com/example/broker/pull/77",
            });
            assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${binding.branch}`), binding.headSha);
            assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "show", `${binding.headSha}:A.kt`), h.implementation.files[0]!.content.trim());
            assert.equal(git(h.repoDir, "rev-parse", "HEAD"), h.implementation.sourceBinding.head, "publication must not move the checkout");
            assert.match(git(h.repoDir, "show", "-s", "--format=%B", binding.headSha), /Co-authored-by: Copilot App/);
            assert.match(h.state.body, /Passed independent AI code review in 2 of 3 round\(s\)/);
            assert.match(h.state.body, /fixture test/);
            assert.equal(h.state.pushes, 1);
            assert.equal(h.state.posts, 1);
        } finally { h.cleanup(); }
    }
});

test("local publication rejects source, target, publisher, and base drift before pushing", async () => {
    const h = githubPublicationFixture();
    try {
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        for (const changed of [{ account: "other-publisher" }, { slug: "example/other" }, { baseBranch: "main" }]) {
            const changedConfig = { ...h.localConfig, repositories: { broker: { ...h.localConfig.repositories.broker!, ...changed } } };
            await assert.rejects(() => h.provider.publishLocal(changedConfig, item, wi, h.marker, h.implementation, binding),
                (error: unknown) => error instanceof FactoryError && error.code === "publication_identity_changed");
        }
        writeFileSync(path.join(h.repoDir, "A.kt"), "// unreviewed change\n");
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding), /changed|review/i);
        writeFileSync(path.join(h.repoDir, "A.kt"), h.implementation.files[0]!.content);
        h.state.publisherId = 8;
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding),
            (error: unknown) => error instanceof FactoryError && error.code === "publication_identity_changed");
        h.state.publisherId = 7;
        h.state.base = "b".repeat(binding.headSha.length);
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding),
            (error: unknown) => error instanceof FactoryError && error.code === "local_base_changed");
        assert.equal(h.state.pushes, 0);
        assert.equal(h.state.posts, 0);
    } finally { h.cleanup(); }
});

test("observer publication uses the reviewed incremental tree, exact-head lease and original publisher", async () => {
    for (const race of [false, true]) {
        const h = githubPublicationFixture();
        try {
            const original = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
            await h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, original);
            const root = path.join(h.f.workspace, "broker-repair");
            git(h.repoDir, "worktree", "add", "--detach", root, original.headSha);
            const files: RepairPublicationInput["files"] = [{ path: "A.kt", action: "write", content: "class A { fun value() = \"repaired\" }\n" }];
            writeFileSync(path.join(root, "A.kt"), files[0]!.content);
            const input: RepairPublicationInput = {
                localPath: "broker-repair", expectedHead: original.headSha, summary: "Repair the compatibility guard",
                files, source: capturePublicationSource(root, { id: "A", baseBranch: "dev" }, { files }),
            };
            const head = await h.provider.prepareRepair(h.localConfig.repositories.broker!, input);
            assert.equal(git(root, "rev-list", "--parents", "-n", "1", head), `${head} ${original.headSha}`);
            h.state.publisherId = 99;
            await assert.rejects(() => h.provider.publishRepair(h.localConfig, item, wi, h.marker, original, input, head, async () => {}),
                /publisher/i);
            assert.equal(h.state.pushes, 1);
            h.state.publisherId = 7;
            await assert.rejects(() => h.provider.publishRepair(h.localConfig, item, wi, h.marker, original, input, head,
                async () => { throw new Error("Dispatch approval revoked"); }), /Dispatch approval revoked/);
            assert.equal(h.state.pushes, 1, "authority must be checked immediately before the push");
            writeFileSync(path.join(root, "A.kt"), "// changed after independent review\n");
            await assert.rejects(() => h.provider.publishRepair(h.localConfig, item, wi, h.marker, original, input, head, async () => {}),
                /changed|review/i);
            writeFileSync(path.join(root, "A.kt"), files[0]!.content);
            let admitted = 0;
            let competing = "";
            const send = () => h.provider.publishRepair(h.localConfig, item, wi, h.marker, original, input, head, async () => {
                admitted++;
                if (race) {
                    competing = git(root, "commit-tree", input.source.tree, "-p", original.headSha, "-m", "Concurrent contributor");
                    git(root, "push", h.bare, `${competing}:refs/heads/${original.branch}`);
                }
            });
            if (race) {
                await assert.rejects(send, (error: unknown) => error instanceof FactoryError && error.code === "provider_command_failed");
                assert.equal(git(root, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${original.branch}`), competing);
            } else {
                const receipt = await send();
                assert.equal(object(receipt, "Repair receipt").headSha, head);
                assert.equal(git(root, `--git-dir=${h.bare}`, "show", `${head}:A.kt`), files[0]!.content.trim());
            }
            assert.equal(admitted, 1);
            assert.equal(h.state.posts, 1, "repair must not create a replacement PR");
            assert.equal(git(h.repoDir, "rev-parse", "HEAD"), h.implementation.sourceBinding.head);
            assert.equal(git(h.repoDir, "write-tree"), h.implementation.sourceBinding.indexTree);
        } finally { h.cleanup(); }
    }
});

test("GitHub observer replies reconcile lost responses and resolve only unchanged, exact-PR threads", async () => {
    for (const scenario of ["lost", "changed", "wrong-pr", "unsent"] as const) {
        const originalComments = [{ databaseId: 10, body: "Fix A.kt compatibility." }];
        const comments = [...originalComments];
        let resolved = false;
        let posts = 0;
        let resolves = 0;
        const provider = new ExternalProvider({
            run: async (_command, args, options = {}) => {
                if (args[0] === "auth") return "fixture-token";
                const data = JSON.parse(options.input || "{}");
                if (args[5] === "graphql") {
                    if (data.query.startsWith("mutation")) {
                        resolves++; resolved = true;
                        return JSON.stringify({ data: { resolveReviewThread: { thread: { isResolved: true } } } });
                    }
                    if (scenario === "changed" && posts && comments.length === 2) comments.push({ databaseId: 99, body: "New concern after the repair." });
                    return JSON.stringify({ data: { node: {
                        id: "PRRT_fixture", isResolved: resolved,
                        pullRequest: { number: scenario === "wrong-pr" ? 999 : 77, repository: { nameWithOwner: "example/broker" } },
                        comments: { nodes: comments, pageInfo: { hasNextPage: false } },
                    } } });
                }
                assert.equal(args[5], "repos/example/broker/pulls/77/comments/10/replies");
                posts++; comments.push({ databaseId: 11, body: data.body });
                if (scenario === "lost") throw new Error("Lost reply response");
                return JSON.stringify({ id: 11 });
            },
        });
        const thread = { id: 10, threadId: "PRRT_fixture", path: "A.kt", comments: originalComments, commentsComplete: true };
        const send = (retry: boolean) => provider.replyRepairThread(config().repositories.broker!, 77, thread,
            "Addressed in the reviewed repair.", "repair-marker", async () => {}, retry);
        if (scenario === "lost") {
            await assert.rejects(() => send(false), /Lost reply response/);
            assert.deepEqual(await send(true), { threadId: "PRRT_fixture", replied: true, resolved: true });
            await send(true);
            assert.equal(posts, 1);
            assert.equal(resolves, 1);
        } else {
            await assert.rejects(() => send(scenario === "unsent"), /changed|different PR|not reposted/);
            assert.equal(resolves, 0);
            assert.equal(posts, scenario === "changed" ? 1 : 0);
        }
    }
});

test("ADO observer replies use original threads and reconcile without duplicate posts", async () => {
    const original = [{ id: 1, content: "Fix A.kt compatibility." }];
    const comments = [...original];
    let posts = 0;
    let status = 1;
    const provider = new ExternalProvider({ run: async () => "fixture-token" }, async (url, init) => {
        assert.match(String(url), /pullrequests\/77\/threads\/5/);
        if (init?.method === "POST") {
            posts++;
            comments.push({ id: 2, content: JSON.parse(String(init.body)).content });
            throw new Error("Lost ADO reply response");
        }
        if (init?.method === "PATCH") status = JSON.parse(String(init.body)).status;
        return Response.json({ id: 5, comments, status });
    });
    const repo: RepositoryTarget = { provider: "ado", hostname: "dev.azure.com", slug: "boards-org/Engineering/broker", baseBranch: "dev", localPath: ".", account: "" };
    const send = (retry: boolean) => provider.replyRepairThread(repo, 77, { id: 5, comments: original }, "Addressed by repair.", "ado-repair-marker", async () => {}, retry);
    await assert.rejects(() => send(false), /Lost ADO reply response/);
    assert.deepEqual(await send(true), { threadId: "5", replied: true, resolved: true });
    await send(true);
    assert.equal(posts, 1);
    assert.equal(status, 2);
});

test("observer CI recovery rejects foreign, stale and incomplete build evidence before any write", async () => {
    for (const drift of ["head", "repository", "branch", "parameters", "attempt", "stage", "publisher", "policy"]) {
        const h = adoObserverFixture(drift === "policy" ? "stale" : "checkout");
        const snapshot = h.snapshot();
        const plan = await h.provider.prepareObserverEffect(h.repository, 42, snapshot,
            drift === "policy" ? { kind: "refresh" } : { kind: "retry", stageOnly: true });
        assert.equal(plan.mutations.length, 1);
        const publisher = { ...h.repository, publisherId: h.state.publisher, publisherAccount: "" };
        const change = () => {
            if (drift === "head") h.state.head = "b".repeat(40);
            if (drift === "repository") h.state.build.repository.id = "another-repository";
            if (drift === "branch") h.state.build.sourceBranch = "refs/pull/999/merge";
            if (drift === "parameters") h.state.build.parameters = "{invalid";
            if (drift === "attempt") h.state.stages[1]!.attempt++;
            if (drift === "stage") h.state.stages[1]!.identifier = "different-stage";
            if (drift === "publisher") h.state.publisher = "another-publisher";
            if (drift === "policy") h.state.policy.context.buildId = 999;
        };
        await assert.rejects(() => h.provider.sendObserverMutation(h.repository, plan.mutations[0]!, publisher, async () => change()),
            (error: unknown) => error instanceof FactoryError &&
                ["publication_identity_changed", "observer_evidence_changed", "observer_evidence_incomplete"].includes(error.code), drift);
        assert.equal(h.state.writes.length, 0, drift);
    }
});

test("observer status rendering and publication preserve human text and reconcile the original exact body", async () => {
    for (const providerKind of ["github", "ado"] as const) {
        const h = adoObserverFixture();
        h.state.passed = true;
        const githubRepo: RepositoryTarget = { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev",
            localPath: ".", account: "fixture-user" };
        let changedHead = false;
        let publisher = "fixture-publisher";
        const github = new ExternalProvider({
            run: async (_command, args, options = {}) => {
                if (args[0] === "auth") {
                    assert.ok(args.includes("fixture-user"));
                    return "fixture-token";
                }
                if (args[5] === "user") return JSON.stringify({ id: publisher });
                assert.equal(args[5], "repos/example/common/pulls/42");
                if (args[4] === "PATCH") {
                    h.state.body = JSON.parse(options.input!).body;
                    h.state.writes.push("github-status");
                    if (h.state.loseResponse) { h.state.loseResponse = ""; throw new Error("Lost status response"); }
                }
                return JSON.stringify({ number: 42, state: "open", merged_at: null, body: h.state.body,
                    head: { sha: changedHead ? "b".repeat(40) : h.state.head, ref: "factory/test", repo: { full_name: githubRepo.slug } },
                    base: { ref: "dev", repo: { full_name: githubRepo.slug } } });
            },
        });
        const repo = providerKind === "github" ? githubRepo : h.repository;
        const provider = providerKind === "github" ? github : h.provider;
        const snapshot = { ...object(h.snapshot(), "Snapshot"), provider: providerKind, body: h.state.body };
        const request = { kind: "status" as const, block: "Current status: ready-for-human-merge",
            ci: { status: "passed", headSha: h.state.head, evidence: ["All current-head checks passed."] } };
        const plan = await provider.prepareObserverEffect(repo, 42, snapshot as Json, request);
        const mutation = plan.mutations[0]!;
        assert.equal(mutation.kind, "status");
        if (mutation.kind !== "status") throw new Error("Wrong fixture plan");
        assert.match(mutation.body, /^Human description\. Fixes AB#1001/);
        assert.match(mutation.body, /ready-for-human-merge/);
        const binding = { ...repo, publisherId: "fixture-publisher", publisherAccount: repo.account };
        await assert.rejects(() => provider.sendObserverMutation(repo, mutation, binding, async () => { h.state.body += "\nConcurrent human edit"; }),
            /changed/);
        assert.equal(h.state.writes.length, 0);
        assert.match(h.state.body, /Concurrent human edit/);
        h.state.body = mutation.before;
        if (providerKind === "github") {
            changedHead = true;
            await assert.rejects(() => provider.sendObserverMutation(repo, mutation, binding, async () => {}), /head changed/);
            changedHead = false;
            publisher = "different-publisher";
            await assert.rejects(() => provider.sendObserverMutation(repo, mutation, binding, async () => {}), /publisher changed/);
            publisher = "fixture-publisher";
        }
        h.state.loseResponse = providerKind === "github" ? "status" : "git/repositories/authenticator/pullrequests/42";
        await assert.rejects(() => provider.sendObserverMutation(repo, mutation, binding, async () => {}), /Lost/);
        const writes = h.state.writes.length;
        assert.ok(await provider.findObserverMutation(repo, mutation));
        assert.equal(h.state.writes.length, writes);
        h.state.body += "\nA subsequent human update";
        await assert.rejects(() => provider.findObserverMutation(repo, mutation), /edited after an uncertain status update/);
        assert.equal(h.state.writes.length, writes);
    }
});

test("an existing branch is never overwritten by local publication", async () => {
    const h = githubPublicationFixture();
    try {
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        git(h.repoDir, `--git-dir=${h.bare}`, "update-ref", `refs/heads/${binding.branch}`, binding.source.base);
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding));
        assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${binding.branch}`), binding.source.base);
        assert.equal(h.state.posts, 0);
    } finally { h.cleanup(); }
});

test("lost GitHub receipts reconcile only the unique original PR and publisher", async () => {
    const h = githubPublicationFixture();
    try {
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        h.state.failAfterCreate = true;
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding), /Connection lost/);
        const original = h.state.pr!;
        const teammate = { ...h.localConfig, repositories: { broker: { ...h.localConfig.repositories.broker!, account: "teammate" } } };
        const receipt = await h.provider.findLocalPublication(teammate, item, wi, h.marker, binding);
        assert.deepEqual(receipt, {
            submitted: true, mode: "local", provider: "github", marker: h.marker, branch: binding.branch,
            headSha: binding.headSha, prNumber: 77, url: original.html_url,
        });
        for (const changed of [
            { ...original, user: { ...original.user, id: 8 } },
            { ...original, user: { ...original.user, login: "different" } },
            { ...original, head: { ...original.head, sha: "b".repeat(binding.headSha.length) } },
            { ...original, base: { ...original.base, ref: "main" } },
            { ...original, body: original.body.replace("Fixes AB#42", "Fixes AB#420") },
            { ...original, body: original.body.replace(h.marker, `${h.marker}-extra`) },
            { ...original, html_url: "https://msft.ghe.com/example/other/pull/77" },
        ]) {
            h.state.pr = changed;
            await assert.rejects(() => h.provider.findLocalPublication(teammate, item, wi, h.marker, binding),
                (error: unknown) => error instanceof FactoryError && error.code === "publication_identity_changed");
        }
        h.state.pr = original;
        for (const lookup of ["ambiguous", "incomplete"] as const) {
            h.state.lookup = lookup;
            await assert.rejects(() => h.provider.findLocalPublication(teammate, item, wi, h.marker, binding),
                (error: unknown) => error instanceof FactoryError && error.code === "reconciliation_required");
        }
        h.state.lookup = "normal";
        h.state.pr = null;
        assert.equal(await h.provider.findLocalPublication(teammate, item, wi, h.marker, binding), null);
        assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${binding.branch}`), binding.headSha,
            "a negative PR lookup does not prove that the branch was never pushed");
        assert.equal(h.state.pushes, 1);
        assert.equal(h.state.posts, 1);
    } finally { h.cleanup(); }
});

test("inspectPr treats completed success + skipped/neutral GitHub check-runs as passing while keeping in-progress pending", async () => {
    const githubRepo: RepositoryTarget = {
        provider: "github", hostname: "github.com", slug: "AzureAD/common",
        baseBranch: "dev", localPath: ".", account: "fixture-user",
    };
    let checkRuns: Array<{ status: string; conclusion: string | null }> = [
        { status: "completed", conclusion: "success" },
        { status: "completed", conclusion: "skipped" },
        { status: "completed", conclusion: "neutral" },
    ];
    const provider = new ExternalProvider({
        run: async (_command, args) => {
            if (args[0] === "auth") return "fixture-token";
            const endpoint = args[5]!;
            if (endpoint === "repos/AzureAD/common/pulls/3353") {
                return JSON.stringify({
                    number: 3353, title: "Throttle support", html_url: "https://github.com/AzureAD/common/pull/3353",
                    state: "open", merged_at: null, body: "Fixes AB#3821916",
                    head: { sha: "2f28e37c76810daf213c2db8df05b027e97c3ce0" },
                    base: { ref: "dev" },
                });
            }
            if (endpoint.endsWith("/status")) {
                return JSON.stringify({ total_count: 0, state: "pending" });
            }
            if (endpoint.includes("/check-runs")) {
                return JSON.stringify({ total_count: checkRuns.length, check_runs: checkRuns });
            }
            throw new Error(`Unexpected endpoint: ${endpoint}`);
        },
    });
    const passingPr = await provider.inspectPr(githubRepo, 3353, "PBI-1");
    assert.equal(passingPr.checks, "passing");

    checkRuns = [
        { status: "completed", conclusion: "success" },
        { status: "in_progress", conclusion: null },
    ];
    const pendingPr = await provider.inspectPr(githubRepo, 3353, "PBI-1");
    assert.equal(pendingPr.checks, "pending");

    checkRuns = [{ status: "completed", conclusion: "skipped" }];
    const skippedOnlyPr = await provider.inspectPr(githubRepo, 3353, "PBI-1");
    assert.equal(skippedOnlyPr.checks, "pending");
});

interface AdoPr {
    pullRequestId: number;
    status: string;
    repository: { id: string };
    createdBy: { id: string };
    sourceRefName: string;
    targetRefName: string;
    lastMergeSourceCommit: { commitId: string };
    description: string;
}

function adoPublicationFixture() {
    const local = publicationFixture({
        provider: "ado", hostname: "dev.azure.com", slug: "boards-org/Engineering/broker",
        baseBranch: "dev", account: "", localPath: ".",
    });
    const publisher = "01234567-89ab-cdef-0123-456789abcdef";
    const otherPublisher = "fedcba98-7654-3210-fedc-ba9876543210";
    const state: {
        base: string; authenticated: string; authorized: string; pr: AdoPr | null; links: number[];
        lookup: "normal" | "ambiguous" | "incomplete"; failAfterCreate: boolean; failAfterPush: boolean;
        switchPublisherAfterPush: boolean; pushes: number; posts: number; postedWorkItems: unknown;
    } = {
        base: local.implementation.sourceBinding.base, authenticated: publisher, authorized: publisher, pr: null, links: [42],
        lookup: "normal", failAfterCreate: false, failAfterPush: false, switchPublisherAfterPush: false,
        pushes: 0, posts: 0, postedWorkItems: null,
    };
    const runner: CommandRunner = {
        run: async (command, args, options = {}) => {
            if (command === "az") return "fixture-ado-token";
            if (command !== "git") throw new Error(`Unexpected command: ${command}`);
            if (args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                state.pushes++;
                const remoteIndex = args.indexOf(local.origin);
                assert.ok(remoteIndex >= 0);
                const rewritten = [...args];
                rewritten[remoteIndex] = local.bare;
                const output = await systemRunner.run(command, rewritten, options);
                if (state.switchPublisherAfterPush) state.authenticated = state.authorized = otherPublisher;
                if (state.failAfterPush) throw new Error("Connection lost after branch creation.");
                return output;
            }
            return systemRunner.run(command, args, options);
        },
    };
    const fetcher: typeof fetch = async (input, init) => {
        const url = new URL(String(input));
        const method = init?.method || "GET";
        assert.equal(init?.redirect, "error");
        assert.equal(new Headers(init?.headers).get("Authorization"), "Bearer fixture-ado-token");
        if (url.pathname === "/boards-org/_apis/connectionData") {
            return Response.json({ authenticatedUser: { id: state.authenticated }, authorizedUser: { id: state.authorized } });
        }
        const prefix = "/boards-org/Engineering/_apis/git/repositories/broker";
        if (url.pathname === prefix && method === "GET") {
            return Response.json({ id: "repository-id", name: "broker", project: { name: "Engineering" } });
        }
        if (url.pathname === `${prefix}/refs`) {
            return Response.json({ value: [{ name: "refs/heads/dev", objectId: state.base }] });
        }
        if (url.pathname === `${prefix}/pullrequests` && method === "POST") {
            state.posts++;
            const submitted = JSON.parse(String(init?.body)) as {
                sourceRefName: string; targetRefName: string; description: string; workItemRefs: unknown;
            };
            const sha = git(local.repoDir, `--git-dir=${local.bare}`, "rev-parse", submitted.sourceRefName);
            state.postedWorkItems = submitted.workItemRefs;
            state.pr = {
                pullRequestId: 77, status: "active", repository: { id: "repository-id" },
                createdBy: { id: state.authorized.toLowerCase() }, sourceRefName: submitted.sourceRefName,
                targetRefName: submitted.targetRefName, lastMergeSourceCommit: { commitId: sha },
                description: submitted.description,
            };
            if (state.failAfterCreate) throw new Error("Connection lost after ADO PR creation.");
            return Response.json({ pullRequestId: 77 });
        }
        if (url.pathname === `${prefix}/pullrequests`) {
            if (state.lookup === "incomplete") return Response.json({ value: Array.from({ length: 100 }, () => ({ pullRequestId: 77 })) });
            if (state.lookup === "ambiguous") return Response.json({ value: [{ pullRequestId: 77 }, { pullRequestId: 78 }] });
            return Response.json({ value: state.pr ? [{ pullRequestId: state.pr.pullRequestId }] : [] });
        }
        if (url.pathname === `${prefix}/pullrequests/77`) return Response.json(state.pr);
        if (url.pathname === `${prefix}/pullrequests/77/workitems`) return Response.json({ value: state.links.map((id) => ({ id })) });
        throw new Error(`Unexpected ADO endpoint: ${method} ${url.pathname}`);
    };
    return { ...local, state, publisher, otherPublisher, provider: new ExternalProvider(runner, fetcher) };
}

test("ADO publication rejects impersonation and binds the reviewed commit to its creator", async () => {
    const h = adoPublicationFixture();
    try {
        h.state.authorized = h.otherPublisher;
        await assert.rejects(() => h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation),
            (error: unknown) => error instanceof FactoryError && error.code === "ado_impersonation_unsupported");
        assert.equal(h.state.pushes, 0);
        assert.equal(h.state.posts, 0);

        h.state.authorized = h.publisher.toUpperCase();
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        const receipt = await h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding);
        assert.deepEqual(receipt, {
            submitted: true, mode: "local", provider: "ado", marker: h.marker, branch: binding.branch,
            headSha: binding.headSha, prNumber: 77,
            url: "https://dev.azure.com/boards-org/Engineering/_git/broker/pullrequest/77",
        });
        assert.deepEqual(h.state.postedWorkItems, [{ id: "42" }]);
        assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${binding.branch}`), binding.headSha);
        assert.equal(git(h.repoDir, "rev-parse", `${binding.headSha}^{tree}`), h.implementation.sourceBinding.tree);
        assert.equal(h.state.pushes, 1);
        assert.equal(h.state.posts, 1);
    } finally { h.cleanup(); }
});

test("lost ADO receipts reconcile only the unique original PR, creator, and work-item link", async () => {
    const h = adoPublicationFixture();
    try {
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        h.state.failAfterCreate = true;
        await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding), /Connection lost/);
        const original = h.state.pr!;
        assert.deepEqual(await h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding), {
            submitted: true, mode: "local", provider: "ado", marker: h.marker, branch: binding.branch,
            headSha: binding.headSha, prNumber: 77,
            url: "https://dev.azure.com/boards-org/Engineering/_git/broker/pullrequest/77",
        });
        for (const changed of [
            { ...original, createdBy: { id: h.otherPublisher } },
            { ...original, repository: { id: "different-repository" } },
            { ...original, status: "completed" },
            { ...original, sourceRefName: "refs/heads/different" },
            { ...original, targetRefName: "refs/heads/main" },
            { ...original, lastMergeSourceCommit: { commitId: "b".repeat(binding.headSha.length) } },
            { ...original, description: original.description.replace(h.marker, `${h.marker}-extra`) },
        ]) {
            h.state.pr = changed;
            await assert.rejects(() => h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding),
                (error: unknown) => error instanceof FactoryError && error.code === "publication_identity_changed");
        }
        h.state.pr = original;
        h.state.links = [420];
        await assert.rejects(() => h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding),
            (error: unknown) => error instanceof FactoryError && error.code === "publication_identity_changed");
        h.state.links = [42];
        for (const lookup of ["ambiguous", "incomplete"] as const) {
            h.state.lookup = lookup;
            await assert.rejects(() => h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding),
                (error: unknown) => error instanceof FactoryError && error.code === "reconciliation_required");
        }
        h.state.lookup = "normal";
        h.state.pr = null;
        assert.equal(await h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding), null);
        assert.equal(h.state.pushes, 1);
        assert.equal(h.state.posts, 1);
    } finally { h.cleanup(); }
});

test("ADO branch creation remains uncertain if the push receipt is lost or the publisher changes", async () => {
    for (const cause of ["lost-push-receipt", "publisher-changed"] as const) {
        const h = adoPublicationFixture();
        try {
            const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
            h.state.failAfterPush = cause === "lost-push-receipt";
            h.state.switchPublisherAfterPush = cause === "publisher-changed";
            await assert.rejects(() => h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding),
                (error: unknown) => cause === "lost-push-receipt"
                    ? error instanceof Error && /Connection lost/.test(error.message)
                    : error instanceof FactoryError && error.code === "publication_identity_changed");
            assert.equal(git(h.repoDir, `--git-dir=${h.bare}`, "rev-parse", `refs/heads/${binding.branch}`), binding.headSha);
            assert.equal(await h.provider.findLocalPublication(h.localConfig, item, wi, h.marker, binding), null);
            assert.equal(h.state.pushes, 1);
            assert.equal(h.state.posts, 0);
        } finally { h.cleanup(); }
    }
});

test("ExternalProvider strips ambient GH_TOKEN/GHE tokens, isolates host credentials, checks reference repositories, and authenticates repair fetches", async () => {
    const previousEnv = {
        GH_TOKEN: process.env.GH_TOKEN,
        GITHUB_TOKEN: process.env.GITHUB_TOKEN,
        GH_ENTERPRISE_TOKEN: process.env.GH_ENTERPRISE_TOKEN,
        GH_HOST: process.env.GH_HOST,
    };
    process.env.GH_TOKEN = "ambient-emu-token";
    process.env.GITHUB_TOKEN = "ambient-actions-token";
    process.env.GH_ENTERPRISE_TOKEN = "ambient-ghe-token";
    process.env.GH_HOST = "wrong.host.example";
    try {
        const calls: { command: string; args: string[]; env?: NodeJS.ProcessEnv }[] = [];
        const gheRepo: RepositoryTarget = {
            provider: "github", hostname: "msft.ghe.com", slug: "security/ad-accounts-for-android",
            baseBranch: "dev", localPath: ".", account: "shjameel",
        };
        const ghRepo: RepositoryTarget = {
            provider: "github", hostname: "github.com", slug: "AzureAD/microsoft-authentication-library-common-for-android",
            baseBranch: "dev", localPath: ".", account: "shahzaibj",
        };
        const refRepo: RepositoryTarget = {
            provider: "github", hostname: "github.com", slug: "AzureAD/microsoft-authentication-library-for-android",
            baseBranch: "dev", localPath: ".", account: "shjameel_microsoft",
        };
        let wrongLogin = false;
        const provider = new ExternalProvider({
            run: async (command, args, options = {}) => {
                calls.push({ command, args, env: options.env });
                if (command === "az") return "ado-token";
                if (command === "gh" && args[0] === "auth" && args[1] === "token") {
                    assert.equal(options.env?.GH_TOKEN, undefined, "ambient GH_TOKEN must not poison gh auth token");
                    assert.equal(options.env?.GITHUB_TOKEN, undefined);
                    assert.equal(options.env?.GH_ENTERPRISE_TOKEN, undefined);
                    assert.equal(options.env?.GH_HOST, undefined);
                    const user = args[args.indexOf("--user") + 1];
                    return `keyring-token-for-${user}`;
                }
                if (command === "gh" && args[0] === "api") {
                    const host = args[args.indexOf("--hostname") + 1];
                    if (host === "msft.ghe.com") {
                        assert.equal(options.env?.GH_ENTERPRISE_TOKEN, "keyring-token-for-shjameel");
                        assert.equal(options.env?.GH_TOKEN, "keyring-token-for-shjameel");
                        assert.equal(options.env?.GH_HOST, "msft.ghe.com");
                    } else {
                        assert.match(String(options.env?.GH_TOKEN), /^keyring-token-for-(shahzaibj|shjameel_microsoft)$/);
                        assert.equal(options.env?.GH_ENTERPRISE_TOKEN, undefined);
                        assert.equal(options.env?.GH_HOST, "github.com");
                    }
                    const endpoint = args.at(-1)!;
                    if (endpoint === "user") {
                        const login = host === "msft.ghe.com"
                            ? (wrongLogin ? "shjameel_microsoft" : "shjameel")
                            : (options.env?.GH_TOKEN === "keyring-token-for-shahzaibj" ? "shahzaibj" : "shjameel_microsoft");
                        return JSON.stringify({ id: 42, login });
                    }
                    if (endpoint.endsWith("/branches/dev")) {
                        return JSON.stringify({ commit: { sha: "f547c546bbedc9c0e3091c0d4d2ecf0fffbcac63" } });
                    }
                    return JSON.stringify({ full_name: endpoint.replace(/^repos\//, "") });
                }
                if (command === "git") {
                    if (args[0] === "remote") return "https://msft.ghe.com/security/ad-accounts-for-android.git";
                    assert.equal(options.env?.GIT_TERMINAL_PROMPT, "0");
                    assert.match(String(options.env?.GIT_CONFIG_VALUE_0), /^AUTHORIZATION: basic /);
                    assert.ok(args.includes("fetch"));
                    assert.ok(args.includes("+refs/heads/dev:refs/remotes/origin/dev"));
                    return "";
                }
                throw new Error(`Unexpected command ${command} ${args.join(" ")}`);
            },
        }, async () => Response.json({ id: "proj-1", name: "Engineering" }));

        const cfg: Configuration = {
            ...config(),
            repositories: { broker: gheRepo, common: ghRepo },
            referenceRepositories: { msal: refRepo },
        };
        const preflight = object(await provider.preflight(cfg), "Preflight");
        assert.equal(Array.isArray(preflight.repositories) && preflight.repositories.length, 2);
        assert.equal(Array.isArray(preflight.referenceRepositories) && preflight.referenceRepositories.length, 1);

        wrongLogin = true;
        await assert.rejects(() => provider.preflight(cfg), /authenticated as shjameel_microsoft, not configured account shjameel/);
        wrongLogin = false;

        await provider.verifyLocalReadiness(gheRepo, "f547c546bbedc9c0e3091c0d4d2ecf0fffbcac63");
        await assert.rejects(() => provider.verifyLocalReadiness(gheRepo, "0".repeat(40)),
            (error: unknown) => error instanceof FactoryError && error.code === "local_base_changed");

        await provider.fetchRepairRefs(gheRepo, process.cwd(), ["copilot/fix-1", "dev"]);
        assert.ok(calls.some((call) => call.command === "git" &&
            call.args.some((arg) => arg === "https://msft.ghe.com/security/ad-accounts-for-android.git") &&
            call.args.some((arg) => arg === "refs/heads/copilot/fix-1")));

        const adoAuthenticatorRepo: RepositoryTarget = {
            provider: "ado", hostname: "dev.azure.com", slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
            baseBranch: "working", localPath: "authenticator", account: "",
        };
        const adoProvider = new ExternalProvider({
            run: async (command, args, options = {}) => {
                if (command === "az") return "ado-bearer-token";
                if (command === "git" && args[0] === "remote") {
                    return "https://msazure.visualstudio.com/DefaultCollection/One/_git/AD-MFA-phonefactor-phoneApp-android";
                }
                if (command === "git" && args[0] === "fetch") {
                    assert.equal(options.env?.GIT_CONFIG_VALUE_0, "AUTHORIZATION: bearer ado-bearer-token");
                    assert.ok(args.some((arg) => arg === "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android"));
                    assert.ok(args.some((arg) => arg === "+refs/heads/working:refs/remotes/origin/working"));
                    return "";
                }
                throw new Error(`Unexpected ADO git command ${command} ${args.join(" ")}`);
            },
        });
        await adoProvider.fetchRepairRefs(adoAuthenticatorRepo, process.cwd(), ["copilot/fix-auth", "working"]);
    } finally {
        for (const [key, value] of Object.entries(previousEnv)) {
            if (value === undefined) delete process.env[key];
            else process.env[key] = value;
        }
    }
});

test("GitHub PR publication delimits Fixes AB# with a literal space and inspectPr deduplicates superseded check runs", async () => {
    const h = githubPublicationFixture();
    try {
        const binding = await h.provider.prepareLocalPublication(h.localConfig, item, wi, h.marker, h.implementation);
        await h.provider.publishLocal(h.localConfig, item, wi, h.marker, h.implementation, binding);
        const body = h.state.pr?.body ?? "";
        const commitMessage = git(h.repoDir, "log", "-1", "--format=%B", binding.headSha);
        for (const text of [body, commitMessage]) {
            const actionMatches = [...text.matchAll(/AB#([^ \]]+)/g)].map((m) => m[1]);
            assert.deepEqual(actionMatches, ["42"], "danhellem AB# regex must capture exact numeric ID without trailing newline text");
        }

        const repo = h.localConfig.repositories.broker!;
        const headSha = "c".repeat(40);
        let checkRunsPayload: Record<string, unknown>[] = [
            {
                id: 1001,
                name: "AB#ID Check",
                status: "completed",
                conclusion: "failure",
                started_at: "2026-04-17T23:54:06Z",
                completed_at: "2026-04-17T23:54:15Z",
                app: { slug: "github-actions" },
            },
            {
                id: 1002,
                name: "AB#ID Check",
                status: "completed",
                conclusion: "success",
                started_at: "2026-04-17T23:54:10Z",
                completed_at: "2026-04-17T23:54:20Z",
                app: { slug: "github-actions" },
            },
            {
                id: 1003,
                name: "Linux Build",
                status: "completed",
                conclusion: "success",
                started_at: "2026-04-17T23:54:12Z",
                completed_at: "2026-04-17T23:58:00Z",
                app: { slug: "azure-pipelines" },
            },
        ];
        const inspectProvider = new ExternalProvider({
            run: async (command, args) => {
                if (command === "gh" && args[0] === "auth" && args[1] === "token") return "tok";
                if (command === "gh" && args[0] === "api") {
                    const endpoint = args.at(-1)!;
                    if (endpoint === `repos/${repo.slug}/pulls/3354`) {
                        return JSON.stringify({
                            number: 3354,
                            state: "open",
                            merged_at: null,
                            title: "Harden LastRequestTelemetry",
                            body: `Fixes AB#42 (Azure Boards work item)\n\nSoftware Factory operation: ${h.marker}`,
                            html_url: `https://${repo.hostname}/${repo.slug}/pull/3354`,
                            head: { sha: headSha },
                            base: { ref: repo.baseBranch, repo: { full_name: repo.slug } },
                        });
                    }
                    if (endpoint === `repos/${repo.slug}/commits/${headSha}/status`) {
                        return JSON.stringify({ state: "pending", total_count: 0 });
                    }
                    if (endpoint === `repos/${repo.slug}/commits/${headSha}/check-runs?per_page=100`) {
                        return JSON.stringify({ total_count: checkRunsPayload.length, check_runs: checkRunsPayload });
                    }
                }
                throw new Error(`Unexpected command: ${command} ${args.join(" ")}`);
            },
        });
        const passingPr = await inspectProvider.inspectPr(repo, 3354, item.id);
        assert.equal(passingPr.checks, "passing");
        assert.deepEqual(passingPr.workItemIds, [42]);

        checkRunsPayload = [
            ...checkRunsPayload,
            {
                id: 1004,
                name: "AB#ID Check",
                status: "in_progress",
                conclusion: null,
                started_at: "2026-04-17T23:59:00Z",
                completed_at: null,
                app: { slug: "github-actions" },
            },
        ];
        const pendingPr = await inspectProvider.inspectPr(repo, 3354, item.id);
        assert.equal(pendingPr.checks, "pending");

        // Multi-job GitHub Actions DAG race (newest-first REST ordering):
        // workflow run 43580589320 superseded 43580533669 on upstream "Check if PR has a valid ADO ID"
        // and has intermediate "Get PR ID" in_progress, while leaf "AB ID validation Check" only exists
        // on superseded run 43580533669 so far.
        checkRunsPayload = [
            {
                id: 2004,
                name: "Get PR ID",
                status: "in_progress",
                conclusion: null,
                started_at: "2026-11-14T09:27:03Z",
                completed_at: null,
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580589320/job/2004",
                app: { slug: "github-actions" },
            },
            {
                id: 2003,
                name: "Check if PR has a valid ADO ID",
                status: "completed",
                conclusion: "success",
                started_at: "2026-11-14T09:26:53Z",
                completed_at: "2026-11-14T09:27:00Z",
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580589320/job/2003",
                app: { slug: "github-actions" },
            },
            {
                id: 2002,
                name: "AB ID validation Check",
                status: "completed",
                conclusion: "failure",
                started_at: "2026-11-14T09:26:17Z",
                completed_at: "2026-11-14T09:26:19Z",
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580533669/job/2002",
                app: { slug: "github-actions" },
            },
            {
                id: 2001,
                name: "Check if PR has a valid ADO ID",
                status: "completed",
                conclusion: "failure",
                started_at: "2026-11-14T09:26:09Z",
                completed_at: "2026-11-14T09:26:14Z",
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580533669/job/2001",
                app: { slug: "github-actions" },
            },
        ];
        const multiJobPendingPr = await inspectProvider.inspectPr(repo, 3354, item.id);
        assert.equal(multiJobPendingPr.checks, "pending");

        // Clock-skewed GitHub Actions rerun: newer workflow run ID must win even if started_at lags.
        checkRunsPayload = [
            {
                id: 3001,
                name: "AB ID validation Check",
                status: "completed",
                conclusion: "failure",
                started_at: "2026-11-14T09:30:05Z",
                completed_at: "2026-11-14T09:30:10Z",
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580533669/job/3001",
                app: { slug: "github-actions" },
            },
            {
                id: 3002,
                name: "AB ID validation Check",
                status: "completed",
                conclusion: "success",
                started_at: "2026-11-14T09:30:01Z",
                completed_at: "2026-11-14T09:30:04Z",
                html_url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/actions/runs/43580589320/job/3002",
                app: { slug: "github-actions" },
            },
        ];
        const skewedRerunPr = await inspectProvider.inspectPr(repo, 3354, item.id);
        assert.equal(skewedRerunPr.checks, "passing");
    } finally {
        h.cleanup();
    }
});

test("GitHub.com and GHE PR publication and repair apply software-factory and default changelog:* labels with isolation and idempotency", async () => {
    const hosts: RepositoryTarget[] = [
        { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "fixture-user", localPath: "broker" },
        { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "fixture-user", localPath: "broker" },
    ];
    for (const repo of hosts) {
        for (const scenario of [
            "apply-minor",
            "apply-patch",
            "no-changelog-labels",
            "preserve-existing",
            "canonical-casing",
            "already-has-factory-and-changelog",
            "factory-post-rejected",
            "repo-labels-list-failed",
            "permission-denied",
        ] as const) {
            const base = publicationFixture(repo);
            try {
                let repoLabels: { name: string }[] = [{ name: "changelog:minor" }, { name: "changelog:patch" }, { name: "bug" }];
                let prLabels: { name: string }[] = [];
                const postedLabels: string[][] = [];
                const events: string[] = [];
                let prCreatePosts = 0;
                if (scenario === "no-changelog-labels") repoLabels = [{ name: "bug" }, { name: "documentation" }];
                if (scenario === "preserve-existing") prLabels = [{ name: "changelog:none" }];
                if (scenario === "canonical-casing") repoLabels = [{ name: "Software-Factory" }, { name: "changelog:minor" }];
                if (scenario === "already-has-factory-and-changelog") prLabels = [{ name: "Software-Factory" }, { name: "changelog:none" }];

                let createdPr: {
                    number: number; state: string; merged_at: null; title: string; body: string; labels: { name: string }[];
                    html_url: string; user: { id: number; login: string };
                    head: { ref: string; sha: string; repo: { full_name: string } };
                    base: { ref: string; repo: { full_name: string } };
                } | null = null;
                const provider = new ExternalProvider({
                    run: async (command, args, options = {}) => {
                        if (command === "git") {
                            if (args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                                const remoteIndex = args.indexOf(base.origin);
                                assert.ok(remoteIndex >= 0);
                                const rewritten = [...args];
                                rewritten[remoteIndex] = base.bare;
                                const result = await systemRunner.run(command, rewritten, options);
                                if (createdPr) {
                                    createdPr.head.sha = git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", `refs/heads/${createdPr.head.ref}`);
                                }
                                return result;
                            }
                            return systemRunner.run(command, args, options);
                        }
                        if (args[0] === "auth") return "fixture-token";
                        assert.equal(args[2], repo.hostname);
                        const method = args[4]!;
                        const endpoint = args[5]!;
                        if (endpoint === "user") return JSON.stringify({ id: 7, login: "fixture-user" });
                        if (endpoint === `repos/${repo.slug}`) return JSON.stringify({ full_name: repo.slug });
                        if (endpoint === `repos/${repo.slug}/branches/dev`) {
                            return JSON.stringify({ commit: { sha: base.implementation.sourceBinding.base } });
                        }
                        if (endpoint === `repos/${repo.slug}/pulls` && method === "POST") {
                            prCreatePosts++;
                            events.push("pr-create");
                            const payload = JSON.parse(options.input || "{}") as { title: string; head: string; base: string; body: string };
                            createdPr = {
                                number: 77,
                                state: "open",
                                merged_at: null,
                                title: payload.title,
                                body: payload.body,
                                labels: prLabels,
                                html_url: `https://${repo.hostname}/${repo.slug}/pull/77`,
                                user: { id: 7, login: "fixture-user" },
                                head: { ref: payload.head, sha: git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", `refs/heads/${payload.head}`), repo: { full_name: repo.slug } },
                                base: { ref: payload.base, repo: { full_name: repo.slug } },
                            };
                            return JSON.stringify(createdPr);
                        }
                        if (endpoint.startsWith(`repos/${repo.slug}/pulls?`)) {
                            return JSON.stringify(createdPr ? [{ number: 77 }] : []);
                        }
                        if (endpoint === `repos/${repo.slug}/pulls/77`) {
                            events.push("pr-verify");
                            return JSON.stringify(createdPr);
                        }
                        if (endpoint === `repos/${repo.slug}/labels?per_page=100` && method === "GET") {
                            events.push("repo-labels-get");
                            if (scenario === "repo-labels-list-failed") {
                                throw new FactoryError("provider_command_failed", "HTTP 500: Internal Server Error", 502);
                            }
                            return JSON.stringify(repoLabels);
                        }
                        if (endpoint === `repos/${repo.slug}/issues/77/labels?per_page=100` && method === "GET") {
                            events.push("pr-labels-get");
                            return JSON.stringify(prLabels);
                        }
                        if (endpoint === `repos/${repo.slug}/issues/77/labels` && method === "POST") {
                            events.push("pr-labels-post");
                            if (scenario === "permission-denied") {
                                throw new FactoryError("provider_command_failed", "HTTP 403: Resource not accessible by integration", 502);
                            }
                            const body = JSON.parse(options.input || "{}") as { labels: string[] };
                            if (scenario === "factory-post-rejected" && body.labels.some((name) => name.toLowerCase() === SOFTWARE_FACTORY_PR_LABEL)) {
                                throw new FactoryError("provider_command_failed", "HTTP 422: Validation Failed", 502);
                            }
                            postedLabels.push(body.labels);
                            prLabels = [...prLabels, ...body.labels.map((name) => ({ name }))];
                            return JSON.stringify(prLabels);
                        }
                        throw new Error(`Unexpected GitHub endpoint: ${method} ${endpoint}`);
                    },
                });

                const scenarioItem: PlannedItem = scenario === "apply-patch"
                    ? { ...item, title: "Fix compatibility regression" }
                    : item;
                const binding = await provider.prepareLocalPublication(base.localConfig, scenarioItem, wi, base.marker, base.implementation);
                const receipt = await provider.publishLocal(base.localConfig, scenarioItem, wi, base.marker, base.implementation, binding);
                assert.equal(object(receipt, "Verified receipt").prNumber, 77, `${repo.hostname}:${scenario}`);
                assert.equal(prCreatePosts, 1, `${repo.hostname}:${scenario}`);

                // Label operations must run strictly after findLocalPublication verifies the PR receipt.
                const verifyIndex = events.indexOf("pr-verify");
                const firstLabelIndex = events.findIndex((event) => event.includes("labels"));
                if (firstLabelIndex >= 0) {
                    assert.ok(verifyIndex >= 0 && firstLabelIndex > verifyIndex, `${repo.hostname}:${scenario} labeled before verification: ${events.join(",")}`);
                }

                if (scenario === "apply-minor") {
                    assert.deepEqual(postedLabels, [[SOFTWARE_FACTORY_PR_LABEL], ["changelog:minor"]], repo.hostname);
                } else if (scenario === "apply-patch") {
                    assert.deepEqual(postedLabels, [[SOFTWARE_FACTORY_PR_LABEL], ["changelog:patch"]], repo.hostname);
                } else if (scenario === "no-changelog-labels" || scenario === "preserve-existing" || scenario === "repo-labels-list-failed") {
                    assert.deepEqual(postedLabels, [[SOFTWARE_FACTORY_PR_LABEL]], `${repo.hostname}:${scenario}`);
                } else if (scenario === "canonical-casing") {
                    assert.deepEqual(postedLabels, [["Software-Factory"], ["changelog:minor"]], repo.hostname);
                } else if (scenario === "factory-post-rejected") {
                    assert.deepEqual(postedLabels, [["changelog:minor"]], repo.hostname);
                } else {
                    assert.deepEqual(postedLabels, [], `${repo.hostname}:${scenario}`);
                }

                // Exercise publishRepair idempotency and error resilience on the verified PR.
                if (scenario === "apply-minor" || scenario === "permission-denied" || scenario === "preserve-existing") {
                    const postsBeforeRepair = postedLabels.length;
                    const repairRoot = path.join(base.f.workspace, `repair-${scenario}`);
                    git(base.repoDir, "worktree", "add", "--detach", repairRoot, binding.headSha);
                    const repairFiles: RepairPublicationInput["files"] = [{ path: "A.kt", action: "write", content: "class A { fun value() = \"repaired\" }\n" }];
                    writeFileSync(path.join(repairRoot, "A.kt"), repairFiles[0]!.content);
                    const repairInput: RepairPublicationInput = {
                        localPath: `repair-${scenario}`, expectedHead: binding.headSha, summary: "Repair compatibility",
                        files: repairFiles, source: capturePublicationSource(repairRoot, { id: "A", baseBranch: "dev" }, { files: repairFiles }),
                    };
                    const repairHead = await provider.prepareRepair(base.localConfig.repositories.broker!, repairInput);
                    const repairReceipt = await provider.publishRepair(base.localConfig, scenarioItem, wi, base.marker, binding, repairInput, repairHead, async () => {});
                    assert.equal(object(repairReceipt, "Verified repair receipt").prNumber, 77, `${repo.hostname}:${scenario}:repair`);
                    assert.equal(postedLabels.length, postsBeforeRepair, `${repo.hostname}:${scenario}:repair must not duplicate labels`);
                }
            } finally {
                base.cleanup();
            }
        }
    }
});

test("Azure DevOps PR publication and repair attach software-factory label best-effort without affecting PR creation", async () => {
    for (const scenario of ["apply-label", "already-on-created", "already-on-get", "inactive-reapply", "get-permission-denied", "post-permission-denied"] as const) {
        const repo: RepositoryTarget = {
            provider: "ado", hostname: "dev.azure.com", slug: "boards-org/Engineering/broker",
            baseBranch: "dev", account: "", localPath: "broker",
        };
        const base = publicationFixture(repo);
        try {
            const publisher = "11111111-1111-1111-1111-111111111111";
            let prLabels: { id?: string; name: string; active?: boolean }[] = [];
            if (scenario === "already-on-created") prLabels = [{ id: "1", name: "Software-Factory", active: true }];
            if (scenario === "already-on-get") prLabels = [{ id: "1", name: "SOFTWARE-FACTORY", active: true }];
            if (scenario === "inactive-reapply") prLabels = [{ id: "1", name: "software-factory", active: false }];

            const postedLabels: unknown[] = [];
            const events: string[] = [];
            let prCreatePosts = 0;
            let prCreateBody: Record<string, unknown> | null = null;
            let pr: {
                pullRequestId: number; status: string; repository: { id: string };
                createdBy: { id: string }; sourceRefName: string; targetRefName: string;
                lastMergeSourceCommit: { commitId: string }; description: string;
            } | null = null;

            const runner: CommandRunner = {
                run: async (command, args, options = {}) => {
                    if (command === "az") return "fixture-ado-token";
                    if (command === "git" && args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                        const remoteIndex = args.indexOf(base.origin);
                        assert.ok(remoteIndex >= 0);
                        const rewritten = [...args];
                        rewritten[remoteIndex] = base.bare;
                        const output = await systemRunner.run(command, rewritten, options);
                        if (pr) {
                            pr.lastMergeSourceCommit.commitId = git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", pr.sourceRefName);
                        }
                        return output;
                    }
                    return systemRunner.run(command, args, options);
                },
            };

            const fetcher: typeof fetch = async (input, init) => {
                const url = new URL(String(input));
                const method = init?.method || "GET";
                const prefix = "/boards-org/Engineering/_apis/git/repositories/broker";
                if (url.pathname === "/boards-org/_apis/connectionData") {
                    return Response.json({ authenticatedUser: { id: publisher }, authorizedUser: { id: publisher } });
                }
                if (url.pathname === prefix && method === "GET") {
                    return Response.json({ id: "repository-id", name: "broker", project: { name: "Engineering" } });
                }
                if (url.pathname === `${prefix}/refs`) {
                    return Response.json({ value: [{ name: "refs/heads/dev", objectId: base.implementation.sourceBinding.base }] });
                }
                if (url.pathname === `${prefix}/pullrequests` && method === "POST") {
                    prCreatePosts++;
                    events.push("pr-create");
                    const submitted = JSON.parse(String(init?.body)) as Record<string, unknown>;
                    prCreateBody = submitted;
                    const sha = git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", String(submitted.sourceRefName));
                    pr = {
                        pullRequestId: 77, status: "active", repository: { id: "repository-id" },
                        createdBy: { id: publisher }, sourceRefName: String(submitted.sourceRefName),
                        targetRefName: String(submitted.targetRefName), lastMergeSourceCommit: { commitId: sha },
                        description: String(submitted.description),
                    };
                    return Response.json({
                        pullRequestId: 77,
                        ...(scenario === "already-on-created" || scenario === "inactive-reapply" ? { labels: prLabels } : {}),
                    });
                }
                if (url.pathname === `${prefix}/pullrequests` && method === "GET") {
                    return Response.json({ value: pr ? [{ pullRequestId: pr.pullRequestId }] : [] });
                }
                if (url.pathname === `${prefix}/pullrequests/77` && method === "GET") {
                    events.push("pr-verify");
                    return Response.json(pr);
                }
                if (url.pathname === `${prefix}/pullrequests/77/workitems` && method === "GET") {
                    return Response.json({ value: [{ id: 42 }] });
                }
                if (url.pathname === `${prefix}/pullrequests/77/labels` && method === "GET") {
                    assert.equal(url.searchParams.get("api-version"), "7.1");
                    events.push("pr-labels-get");
                    if (scenario === "get-permission-denied") {
                        return new Response("Forbidden", { status: 403 });
                    }
                    return Response.json({ count: prLabels.length, value: prLabels });
                }
                if (url.pathname === `${prefix}/pullrequests/77/labels` && method === "POST") {
                    assert.equal(url.searchParams.get("api-version"), "7.1");
                    events.push("pr-labels-post");
                    if (scenario === "post-permission-denied") {
                        return new Response("Forbidden", { status: 403 });
                    }
                    const payload = JSON.parse(String(init?.body)) as { name: string };
                    postedLabels.push(payload);
                    prLabels = [{ id: "2", name: payload.name, active: true }];
                    return Response.json({ id: "2", name: payload.name, active: true });
                }
                throw new Error(`Unexpected ADO endpoint: ${method} ${url.pathname}`);
            };

            const provider = new ExternalProvider(runner, fetcher);
            const binding = await provider.prepareLocalPublication(base.localConfig, item, wi, base.marker, base.implementation);
            const receipt = await provider.publishLocal(base.localConfig, item, wi, base.marker, base.implementation, binding);
            assert.equal(object(receipt, "Verified ADO receipt").prNumber, 77, scenario);
            assert.equal(prCreatePosts, 1, `${scenario}: must not retry PR creation`);
            assert.equal("labels" in (prCreateBody ?? {}), false, `${scenario}: PR creation body must omit labels`);

            // Labels must run strictly after findLocalPublication receipt verification.
            const verifyIndex = events.indexOf("pr-verify");
            const firstLabelIndex = events.findIndex((event) => event.includes("labels"));
            if (firstLabelIndex >= 0) {
                assert.ok(verifyIndex >= 0 && firstLabelIndex > verifyIndex, `${scenario}: labeled before verification: ${events.join(",")}`);
            }

            if (scenario === "apply-label" || scenario === "inactive-reapply") {
                assert.deepEqual(postedLabels, [{ name: SOFTWARE_FACTORY_PR_LABEL }], scenario);
            } else {
                assert.deepEqual(postedLabels, [], scenario);
            }
            if (scenario === "already-on-created") {
                assert.equal(events.includes("pr-labels-get"), false, "short-circuit when created.labels already includes active software-factory");
            }

            // Exercise publishRepair on ADO: idempotent when already tagged, attaches if missing, never fails on 403.
            if (scenario === "apply-label" || scenario === "post-permission-denied") {
                const repairRoot = path.join(base.f.workspace, `ado-repair-${scenario}`);
                git(base.repoDir, "worktree", "add", "--detach", repairRoot, binding.headSha);
                const repairFiles: RepairPublicationInput["files"] = [{ path: "A.kt", action: "write", content: "class A { fun value() = \"repaired\" }\n" }];
                writeFileSync(path.join(repairRoot, "A.kt"), repairFiles[0]!.content);
                const repairInput: RepairPublicationInput = {
                    localPath: `ado-repair-${scenario}`, expectedHead: binding.headSha, summary: "Repair compatibility",
                    files: repairFiles, source: capturePublicationSource(repairRoot, { id: "A", baseBranch: "dev" }, { files: repairFiles }),
                };
                const repairHead = await provider.prepareRepair(base.localConfig.repositories.broker!, repairInput);
                const repairReceipt = await provider.publishRepair(base.localConfig, item, wi, base.marker, binding, repairInput, repairHead, async () => {});
                assert.equal(object(repairReceipt, "Verified ADO repair receipt").prNumber, 77, `${scenario}:repair`);
                assert.equal(prCreatePosts, 1, `${scenario}:repair must not create duplicate PRs`);
                if (scenario === "apply-label") {
                    assert.deepEqual(postedLabels, [{ name: SOFTWARE_FACTORY_PR_LABEL }], "repair must skip duplicate ADO label POST");
                } else {
                    assert.deepEqual(postedLabels, [], "repair must tolerate ADO label permission errors");
                }
            }

            // Also verify publishRepair attaches software-factory on an ADO PR that does not yet have it.
            if (scenario === "already-on-get") {
                prLabels = [];
                const repairRoot = path.join(base.f.workspace, "ado-repair-missing-label");
                git(base.repoDir, "worktree", "add", "--detach", repairRoot, binding.headSha);
                const repairFiles: RepairPublicationInput["files"] = [{ path: "A.kt", action: "write", content: "class A { fun value() = \"repaired\" }\n" }];
                writeFileSync(path.join(repairRoot, "A.kt"), repairFiles[0]!.content);
                const repairInput: RepairPublicationInput = {
                    localPath: "ado-repair-missing-label", expectedHead: binding.headSha, summary: "Repair compatibility",
                    files: repairFiles, source: capturePublicationSource(repairRoot, { id: "A", baseBranch: "dev" }, { files: repairFiles }),
                };
                const repairHead = await provider.prepareRepair(base.localConfig.repositories.broker!, repairInput);
                const repairReceipt = await provider.publishRepair(base.localConfig, item, wi, base.marker, binding, repairInput, repairHead, async () => {});
                assert.equal(object(repairReceipt, "Verified ADO repair receipt").prNumber, 77);
                assert.deepEqual(postedLabels, [{ name: SOFTWARE_FACTORY_PR_LABEL }]);
            }
        } finally {
            base.cleanup();
        }
    }
});

test("ExternalProvider.ensureLocalRepository clones missing repos in isolation, seeds from main checkout, no-ops existing checkouts, and fails closed on unsafe paths", async () => {
    const f = fixture();
    try {
        const gitSync = (cwd: string, ...args: string[]) =>
            execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
        const initRepo = (dir: string, branch = "dev") => {
            mkdirSync(dir, { recursive: true });
            gitSync(dir, "init", "-b", branch);
            gitSync(dir, "config", "user.email", "test@example.com");
            gitSync(dir, "config", "user.name", "Test User");
            writeFileSync(path.join(dir, "README.md"), `repo ${path.basename(dir)}\n`);
            gitSync(dir, "add", ".");
            gitSync(dir, "commit", "-m", "initial");
        };

        // Bare upstream repositories for real dissociated cloning.
        const upstreamCommon = path.join(f.directory, "upstream-common.git");
        const srcCommon = path.join(f.directory, "src-common");
        initRepo(srcCommon, "dev");
        gitSync(f.directory, "clone", "--bare", srcCommon, upstreamCommon);

        const upstreamBroker = path.join(f.directory, "upstream-broker.git");
        const srcBroker = path.join(f.directory, "src-broker");
        initRepo(srcBroker, "dev");
        gitSync(f.directory, "clone", "--bare", srcBroker, upstreamBroker);

        // Initialize main workspace and a linked worktree to exercise --reference-if-able seeding.
        initRepo(f.workspace, "main");
        const linkedWorktree = path.join(f.directory, "linked-wt");
        gitSync(f.workspace, "worktree", "add", "-b", "wt-branch", linkedWorktree);

        // Place a matching local seed for `broker` inside the main checkout.
        const mainBrokerSeed = path.join(f.workspace, "broker");
        gitSync(f.workspace, "clone", "--quiet", upstreamBroker, mainBrokerSeed);
        gitSync(mainBrokerSeed, "remote", "set-url", "origin", "https://github.com/example/broker.git");

        const cloneInvocations: { args: string[]; env?: NodeJS.ProcessEnv; timeoutMs?: number }[] = [];
        const runner: CommandRunner = {
            run: async (command, args, options = {}) => {
                if (command === "gh" && args[0] === "auth" && args[1] === "token") return "fixture-token";
                if (command === "git" && args[0] === "clone") {
                    cloneInvocations.push({ args: [...args], env: options.env, timeoutMs: options.timeoutMs });
                    const rewritten = args.map((arg) =>
                        arg === "https://github.com/example/common.git" ? upstreamCommon
                            : arg === "https://github.com/example/broker.git" ? upstreamBroker
                                : arg);
                    return systemRunner.run("git", rewritten, options);
                }
                return systemRunner.run(command, args, options);
            },
        };
        const provider = new ExternalProvider(runner);

        const commonRepo: RepositoryTarget = {
            provider: "github", hostname: "github.com", slug: "example/common",
            baseBranch: "dev", account: "fixture-user", localPath: "common",
        };
        const brokerRepo: RepositoryTarget = {
            provider: "github", hostname: "github.com", slug: "example/broker",
            baseBranch: "dev", account: "fixture-user", localPath: "broker",
        };

        // 1. Missing repo in linked worktree clones cleanly in isolation without a seed.
        const clonedCommon = await provider.ensureLocalRepository(commonRepo, linkedWorktree);
        assert.equal(clonedCommon, realpathSync(path.join(linkedWorktree, "common")));
        assert.equal(existsSync(path.join(clonedCommon, ".git")), true);
        assert.equal(cloneInvocations.length, 1);
        assert.equal(cloneInvocations[0]!.timeoutMs, 300_000);
        assert.equal(cloneInvocations[0]!.env?.GIT_TERMINAL_PROMPT, "0");
        assert.equal(cloneInvocations[0]!.env?.GIT_CONFIG_COUNT, "3");
        assert.equal(cloneInvocations[0]!.env?.GIT_CONFIG_KEY_0, "http.https://github.com/.extraheader");
        assert.match(String(cloneInvocations[0]!.env?.GIT_CONFIG_VALUE_0), /^AUTHORIZATION: basic /);
        assert.equal(cloneInvocations[0]!.env?.GIT_CONFIG_KEY_2, "core.longpaths");
        assert.equal(cloneInvocations[0]!.env?.GIT_CONFIG_VALUE_2, "true");
        assert.deepEqual(cloneInvocations[0]!.args.slice(0, 3), ["clone", "-c", "core.longpaths=true"]);
        assert.equal(gitSync(clonedCommon, "config", "--local", "--get", "core.longpaths"), "true");
        assert.ok(cloneInvocations[0]!.args.includes("--no-hardlinks"));
        assert.ok(!cloneInvocations[0]!.args.includes("--recurse-submodules"));
        assert.ok(!cloneInvocations[0]!.args.includes("--reference-if-able"));

        // 2. Existing checkout is a no-op (does not re-clone).
        const existingCommon = await provider.ensureLocalRepository(commonRepo, linkedWorktree);
        assert.equal(existingCommon, clonedCommon);
        assert.equal(cloneInvocations.length, 1);

        // 3. Missing repo with a verified matching seed in main checkout uses --reference-if-able + --dissociate.
        const clonedBroker = await provider.ensureLocalRepository(brokerRepo, linkedWorktree);
        assert.equal(clonedBroker, realpathSync(path.join(linkedWorktree, "broker")));
        assert.equal(existsSync(path.join(clonedBroker, ".git")), true);
        assert.equal(cloneInvocations.length, 2);
        assert.deepEqual(cloneInvocations[1]!.args.slice(0, 3), ["clone", "-c", "core.longpaths=true"]);
        assert.equal(cloneInvocations[1]!.env?.GIT_CONFIG_COUNT, "3");
        assert.equal(cloneInvocations[1]!.env?.GIT_CONFIG_KEY_2, "core.longpaths");
        assert.equal(cloneInvocations[1]!.env?.GIT_CONFIG_VALUE_2, "true");
        assert.equal(gitSync(clonedBroker, "config", "--local", "--get", "core.longpaths"), "true");
        assert.ok(cloneInvocations[1]!.args.includes("--reference-if-able"));
        assert.ok(cloneInvocations[1]!.args.includes(realpathSync(mainBrokerSeed)));
        assert.ok(cloneInvocations[1]!.args.includes("--dissociate"));
        assert.equal(existsSync(path.join(clonedBroker, ".git", "objects", "info", "alternates")), false,
            "dissociated clone must not keep alternates pointing at main checkout");

        // 4. Reject path traversal and non-empty non-git directory without deleting user files.
        await assert.rejects(
            () => provider.ensureLocalRepository({ ...commonRepo, localPath: "../escaped" }, linkedWorktree),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_outside_workspace",
        );
        const nonEmptyDir = path.join(linkedWorktree, "occupied");
        mkdirSync(nonEmptyDir);
        const userFile = path.join(nonEmptyDir, "notes.txt");
        writeFileSync(userFile, "keep-me");
        await assert.rejects(
            () => provider.ensureLocalRepository({ ...commonRepo, localPath: "occupied" }, linkedWorktree),
            (error: unknown) => error instanceof FactoryError && error.code === "local_repository_invalid",
        );
        assert.equal(existsSync(userFile), true, "non-empty non-git directory must never be deleted");

        // 5. Empty directory without .git is cleanly replaced by clone.
        const emptyDir = path.join(linkedWorktree, "empty-slot");
        mkdirSync(emptyDir);
        const clonedIntoEmpty = await provider.ensureLocalRepository({ ...commonRepo, localPath: "empty-slot" }, linkedWorktree);
        assert.equal(clonedIntoEmpty, realpathSync(emptyDir));
        assert.equal(existsSync(path.join(clonedIntoEmpty, ".git")), true);

        // 6. Failed clone into staging dir must never delete a concurrently created target checkout.
        const racedFailedTarget = path.join(linkedWorktree, "raced-fail");
        const sentinelFile = path.join(racedFailedTarget, "keep-winner.txt");
        const failingRaceProvider = new ExternalProvider({
            run: async (command, args, options) => {
                if (command === "gh" && args[0] === "auth") return "fixture-token";
                if (command === "git" && args[0] === "clone") {
                    // Simulate another concurrent caller creating target while our clone fails.
                    mkdirSync(racedFailedTarget, { recursive: true });
                    writeFileSync(sentinelFile, "winner-content");
                    throw new FactoryError("provider_command_failed", "simulated network reset", 502);
                }
                return systemRunner.run(command, args, options);
            },
        });
        await assert.rejects(
            () => failingRaceProvider.ensureLocalRepository({ ...commonRepo, localPath: "raced-fail" }, linkedWorktree),
            (error: unknown) => error instanceof FactoryError && error.code === "provider_command_failed",
        );
        assert.equal(existsSync(sentinelFile), true, "failed clone cleanup must never delete target");
        assert.equal(readFileSync(sentinelFile, "utf8"), "winner-content");
        assert.equal(
            readdirSync(linkedWorktree).some((entry) => entry.includes(".sf-clone-")),
            false,
            "failed clone must clean up its staging directory",
        );

        // 7. Rename race where another caller finishes creating a valid matching target checkout
        // returns target intact and cleans up only the staging directory.
        const racedWinTarget = path.join(linkedWorktree, "raced-win");
        const winnerMarker = path.join(racedWinTarget, "winner-marker.txt");
        const renameRaceProvider = new ExternalProvider({
            run: async (command, args, options) => {
                if (command === "gh" && args[0] === "auth") return "fixture-token";
                if (command === "git" && args[0] === "clone") {
                    const rewritten = args.map((arg) =>
                        arg === "https://github.com/example/common.git" ? upstreamCommon : arg);
                    const result = await systemRunner.run("git", rewritten, options);
                    // Simulate another concurrent caller winning the rename to racedWinTarget.
                    gitSync(linkedWorktree, "clone", "--quiet", "--branch", "dev", upstreamCommon, racedWinTarget);
                    gitSync(racedWinTarget, "remote", "set-url", "origin", "https://github.com/example/common.git");
                    writeFileSync(winnerMarker, "winner-checkout");
                    return result;
                }
                return systemRunner.run(command, args, options);
            },
        });
        const racedResolved = await renameRaceProvider.ensureLocalRepository({ ...commonRepo, localPath: "raced-win" }, linkedWorktree);
        assert.equal(racedResolved, realpathSync(racedWinTarget));
        assert.equal(existsSync(winnerMarker), true, "rename race must preserve winner checkout");
        assert.equal(readFileSync(winnerMarker, "utf8"), "winner-checkout");
        assert.equal(
            readdirSync(linkedWorktree).some((entry) => entry.includes(".sf-clone-")),
            false,
            "rename race must remove losing staging directory",
        );
    } finally {
        f.cleanup();
    }
});

test("ExternalProvider.preflight treats failed optional referenceRepositories as warnings while keeping delivery repositories fail-closed", async () => {
    const provider = new ExternalProvider({
        run: async (command, args) => {
            if (command === "az") return "ado-token";
            if (command === "gh" && args[0] === "auth") return "fixture-token";
            if (command === "gh" && args[0] === "api") {
                const endpoint = args.at(-1)!;
                if (endpoint === "user") return JSON.stringify({ id: 7, login: "fixture-user" });
                if (endpoint === "repos/example/missing-ref") {
                    throw new FactoryError("provider_command_failed", "404 Not Found", 502);
                }
                if (endpoint.endsWith("/branches/dev")) return JSON.stringify({ name: "dev" });
                return JSON.stringify({ full_name: endpoint.replace(/^repos\//, "") });
            }
            throw new Error(`Unexpected command: ${command} ${args.join(" ")}`);
        },
    }, async () => Response.json({ name: "Product Backlog Item" }));

    const cfg: Configuration = {
        ...config(),
        repositories: {
            broker: { provider: "github", hostname: "github.com", slug: "example/broker", baseBranch: "dev", account: "fixture-user", localPath: "broker" },
        },
        referenceRepositories: {
            optionalRef: { provider: "github", hostname: "github.com", slug: "example/missing-ref", baseBranch: "dev", account: "fixture-user", localPath: "missing-ref" },
        },
    };
    const result = object(await provider.preflight(cfg), "Preflight");
    const refs = result.referenceRepositories as Record<string, unknown>[];
    assert.equal(refs.length, 1);
    assert.equal(refs[0]!.key, "optionalRef");
    assert.equal(refs[0]!.verified, false);
    assert.equal(refs[0]!.optional, true);
    assert.match(String(refs[0]!.warning), /404 Not Found/);
});

test("ensureLocalRepository stages clones outside canonicalWorkspace so concurrent sourcePins never observes .sf-clone-* inside workspace", async () => {
    const f = fixture();
    const gitSync = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        const workspace = f.workspace;
        gitSync(workspace, "init", "--quiet", "-b", "dev");
        gitSync(workspace, "config", "user.name", "Fixture");
        gitSync(workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(workspace, "README.md"), "root\n");
        writeFileSync(path.join(workspace, ".gitignore"), "common/\n");
        gitSync(workspace, "add", ".");
        gitSync(workspace, "commit", "--quiet", "-m", "root init");

        const upstream = path.join(f.directory, "upstream-common");
        mkdirSync(upstream, { recursive: true });
        gitSync(upstream, "init", "--quiet", "-b", "dev");
        gitSync(upstream, "config", "user.name", "Fixture");
        gitSync(upstream, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(upstream, "Common.kt"), "class Common\n");
        gitSync(upstream, "add", ".");
        gitSync(upstream, "commit", "--quiet", "-m", "common init");

        let sawCloneStageInsideWorkspace = false;
        let concurrentPinsResult: Record<string, string> | null = null;
        const provider = new ExternalProvider({
            run: async (command, args, options = {}) => {
                if (command === "gh" && args[0] === "auth") return "fixture-token";
                if (command === "git" && args[0] === "clone") {
                    const dest = args.at(-1)!;
                    const canonicalWs = realpathSync(workspace);
                    const relToWs = path.relative(canonicalWs, path.resolve(dest));
                    if (!relToWs.startsWith("..") && !path.isAbsolute(relToWs)) {
                        sawCloneStageInsideWorkspace = true;
                    }
                    const replaced = [...args.slice(0, -2), upstream, dest];
                    const res = await systemRunner.run(command, replaced, options);
                    // While staging directory exists with a .git checkout, check workspace contents and run concurrent sourcePins().
                    if (readdirSync(canonicalWs).some((entry) => entry.includes(".sf-clone-"))) {
                        sawCloneStageInsideWorkspace = true;
                    }
                    concurrentPinsResult = await sourcePins(f.app.lifecycle);
                    return res;
                }
                return systemRunner.run(command, args, options);
            },
        });
        const commonRepo: RepositoryTarget = {
            provider: "github", hostname: "github.com", slug: "example/common",
            baseBranch: "dev", localPath: "common", account: "fixture-user",
        };
        const resolved = await provider.ensureLocalRepository(commonRepo, workspace);
        assert.equal(sawCloneStageInsideWorkspace, false, "clone staging directory must live outside canonicalWorkspace");
        assert.ok(concurrentPinsResult && Object.keys(concurrentPinsResult).length >= 1, "concurrent sourcePins must succeed without source_repository_unpinned");
        assert.equal(resolved, realpathSync(path.join(workspace, "common")));
        assert.equal(readdirSync(path.dirname(realpathSync(workspace))).some((entry) => entry.startsWith(".sf-clone-")), false, "staging parent must be cleaned up");
    } finally {
        f.cleanup();
    }
});

test("Lifecycle.reconcile applies software-factory and default labels after lost publishLocal responses across GitHub, GHE, and ADO", async () => {
    const opKey = "a".repeat(64);
    const seedUncertainLocalDispatch = (
        lifecycle: Lifecycle,
        localConfig: Configuration,
        binding: Awaited<ReturnType<ExternalProvider["prepareLocalPublication"]>>,
    ) => {
        const feature = lifecycle.store.registry.create(`req-${Date.now()}-${Math.random()}`, requirements(), actor);
        const savedConfig = lifecycle.configure(localConfig, actor);
        const design = lifecycle.store.artifact(feature.id, "design", feature.current.id, { summary: "Fixture design" }, null);
        const plan = lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Fixture plan", items: [item] }, design.id);
        const timestamp = now();
        lifecycle.store.change(feature.id, (state) => {
            state.operations.push(
                {
                    key: "wi-op",
                    kind: "work_item",
                    itemId: item.id,
                    planId: plan.id,
                    configurationId: savedConfig.id,
                    claimId: "claim-wi",
                    status: "completed",
                    approvalId: "approval-wi",
                    receipt: wi as unknown as Json,
                    error: null,
                    updatedAt: timestamp,
                },
                {
                    key: opKey,
                    kind: "dispatch",
                    itemId: item.id,
                    planId: plan.id,
                    configurationId: savedConfig.id,
                    claimId: "claim-dispatch",
                    dispatchMode: "local",
                    publicationBinding: binding,
                    status: "reconciliation_required",
                    approvalId: "approval-dispatch",
                    receipt: null,
                    error: "Connection lost after PR creation.",
                    updatedAt: timestamp,
                },
            );
        });
        return feature.id;
    };

    const githubTargets: RepositoryTarget[] = [
        { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "fixture-user", localPath: "broker" },
        { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "fixture-user", localPath: "broker" },
    ];
    for (const repo of githubTargets) {
        for (const mode of ["apply", "permission-denied", "provider-throws"] as const) {
            const base = publicationFixture(repo);
            try {
                const repoLabels = [{ name: "changelog:minor" }, { name: "changelog:patch" }];
                let prLabels: { name: string }[] = [];
                const postedLabels: string[][] = [];
                let prCreatePosts = 0;
                let createdPr: {
                    number: number; state: string; merged_at: null; title: string; body: string; labels: { name: string }[];
                    html_url: string; user: { id: number; login: string };
                    head: { ref: string; sha: string; repo: { full_name: string } };
                    base: { ref: string; repo: { full_name: string } };
                } | null = null;

                const provider = new ExternalProvider({
                    run: async (command, args, options = {}) => {
                        if (command === "git") {
                            if (args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                                const remoteIndex = args.indexOf(base.origin);
                                assert.ok(remoteIndex >= 0);
                                const rewritten = [...args];
                                rewritten[remoteIndex] = base.bare;
                                return systemRunner.run(command, rewritten, options);
                            }
                            return systemRunner.run(command, args, options);
                        }
                        if (args[0] === "auth") return "fixture-token";
                        const method = args[4]!;
                        const endpoint = args[5]!;
                        if (endpoint === "user") return JSON.stringify({ id: 7, login: "fixture-user" });
                        if (endpoint === `repos/${repo.slug}`) return JSON.stringify({ full_name: repo.slug });
                        if (endpoint === `repos/${repo.slug}/branches/dev`) {
                            return JSON.stringify({ commit: { sha: base.implementation.sourceBinding.base } });
                        }
                        if (endpoint === `repos/${repo.slug}/pulls` && method === "POST") {
                            prCreatePosts++;
                            const payload = JSON.parse(options.input || "{}") as { title: string; head: string; base: string; body: string };
                            createdPr = {
                                number: 77,
                                state: "open",
                                merged_at: null,
                                title: payload.title,
                                body: payload.body,
                                labels: prLabels,
                                html_url: `https://${repo.hostname}/${repo.slug}/pull/77`,
                                user: { id: 7, login: "fixture-user" },
                                head: { ref: payload.head, sha: git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", `refs/heads/${payload.head}`), repo: { full_name: repo.slug } },
                                base: { ref: payload.base, repo: { full_name: repo.slug } },
                            };
                            throw new Error("Connection lost after PR creation.");
                        }
                        if (endpoint.startsWith(`repos/${repo.slug}/pulls?`)) {
                            return JSON.stringify(createdPr ? [{ number: 77 }] : []);
                        }
                        if (endpoint === `repos/${repo.slug}/pulls/77`) return JSON.stringify(createdPr);
                        if (endpoint === `repos/${repo.slug}/labels?per_page=100` && method === "GET") return JSON.stringify(repoLabels);
                        if (endpoint === `repos/${repo.slug}/issues/77/labels?per_page=100` && method === "GET") return JSON.stringify(prLabels);
                        if (endpoint === `repos/${repo.slug}/issues/77/labels` && method === "POST") {
                            if (mode === "permission-denied") {
                                throw new FactoryError("provider_command_failed", "HTTP 403: Resource not accessible by integration", 502);
                            }
                            const body = JSON.parse(options.input || "{}") as { labels: string[] };
                            postedLabels.push(body.labels);
                            prLabels = [...prLabels, ...body.labels.map((name) => ({ name }))];
                            return JSON.stringify(prLabels);
                        }
                        throw new Error(`Unexpected GitHub endpoint: ${method} ${endpoint}`);
                    },
                });

                const binding = await provider.prepareLocalPublication(base.localConfig, item, wi, base.marker, base.implementation);
                await assert.rejects(() => provider.publishLocal(base.localConfig, item, wi, base.marker, base.implementation, binding), /Connection lost/);
                assert.equal(prCreatePosts, 1);
                assert.deepEqual(postedLabels, [], "lost response occurs before publishLocal can apply labels");

                // findLocalPublication itself must remain strictly read-only.
                const directLookup = await provider.findLocalPublication(base.localConfig, item, wi, base.marker, binding);
                assert.equal(object(directLookup, "Direct lookup").prNumber, 77);
                assert.deepEqual(postedLabels, [], "findLocalPublication must not mutate PR labels");

                let throwingHookCalled = 0;
                if (mode === "provider-throws") {
                    provider.ensurePublicationLabels = async () => {
                        throwingHookCalled++;
                        throw new Error("Unexpected labeling failure");
                    };
                }

                const lifecycle = new Lifecycle(base.f.registry, provider);
                const featureId = seedUncertainLocalDispatch(lifecycle, base.localConfig, binding);
                const reconciled = await lifecycle.reconcile(featureId, opKey);

                assert.equal(prCreatePosts, 1, `${repo.hostname}:${mode}: reconcile must never retry PR creation`);
                assert.equal(object(reconciled, "Reconciled receipt").prNumber, 77, `${repo.hostname}:${mode}`);
                assert.equal(lifecycle.store.state(featureId).operations.find((entry) => entry.key === opKey)?.status, "completed");
                if (mode === "apply") {
                    assert.deepEqual(postedLabels, [[SOFTWARE_FACTORY_PR_LABEL], ["changelog:minor"]], repo.hostname);
                } else if (mode === "permission-denied") {
                    assert.deepEqual(postedLabels, [], `${repo.hostname}:${mode}`);
                } else {
                    assert.equal(throwingHookCalled, 1, `${repo.hostname}:${mode}`);
                }
            } finally {
                base.cleanup();
            }
        }
    }

    for (const mode of ["apply", "permission-denied"] as const) {
        const repo: RepositoryTarget = {
            provider: "ado", hostname: "dev.azure.com", slug: "boards-org/Engineering/broker",
            baseBranch: "dev", account: "", localPath: "broker",
        };
        const base = publicationFixture(repo);
        try {
            const publisher = "11111111-1111-1111-1111-111111111111";
            let prLabels: { id?: string; name: string; active?: boolean }[] = [];
            const postedLabels: unknown[] = [];
            let prCreatePosts = 0;
            let pr: {
                pullRequestId: number; status: string; repository: { id: string };
                createdBy: { id: string }; sourceRefName: string; targetRefName: string;
                lastMergeSourceCommit: { commitId: string }; description: string;
            } | null = null;

            const runner: CommandRunner = {
                run: async (command, args, options = {}) => {
                    if (command === "az") return "fixture-ado-token";
                    if (command === "git" && args[0]?.startsWith("--git-dir=") && args[1] === "push") {
                        const remoteIndex = args.indexOf(base.origin);
                        assert.ok(remoteIndex >= 0);
                        const rewritten = [...args];
                        rewritten[remoteIndex] = base.bare;
                        return systemRunner.run(command, rewritten, options);
                    }
                    return systemRunner.run(command, args, options);
                },
            };

            const fetcher: typeof fetch = async (input, init) => {
                const url = new URL(String(input));
                const method = init?.method || "GET";
                const prefix = "/boards-org/Engineering/_apis/git/repositories/broker";
                if (url.pathname === "/boards-org/_apis/connectionData") {
                    return Response.json({ authenticatedUser: { id: publisher }, authorizedUser: { id: publisher } });
                }
                if (url.pathname === prefix && method === "GET") {
                    return Response.json({ id: "repository-id", name: "broker", project: { name: "Engineering" } });
                }
                if (url.pathname === `${prefix}/refs`) {
                    return Response.json({ value: [{ name: "refs/heads/dev", objectId: base.implementation.sourceBinding.base }] });
                }
                if (url.pathname === `${prefix}/pullrequests` && method === "POST") {
                    prCreatePosts++;
                    const submitted = JSON.parse(String(init?.body)) as Record<string, unknown>;
                    const sha = git(base.repoDir, `--git-dir=${base.bare}`, "rev-parse", String(submitted.sourceRefName));
                    pr = {
                        pullRequestId: 77, status: "active", repository: { id: "repository-id" },
                        createdBy: { id: publisher }, sourceRefName: String(submitted.sourceRefName),
                        targetRefName: String(submitted.targetRefName), lastMergeSourceCommit: { commitId: sha },
                        description: String(submitted.description),
                    };
                    throw new Error("Connection lost after ADO PR creation.");
                }
                if (url.pathname === `${prefix}/pullrequests` && method === "GET") {
                    return Response.json({ value: pr ? [{ pullRequestId: pr.pullRequestId }] : [] });
                }
                if (url.pathname === `${prefix}/pullrequests/77` && method === "GET") return Response.json(pr);
                if (url.pathname === `${prefix}/pullrequests/77/workitems` && method === "GET") return Response.json({ value: [{ id: 42 }] });
                if (url.pathname === `${prefix}/pullrequests/77/labels` && method === "GET") {
                    return Response.json({ count: prLabels.length, value: prLabels });
                }
                if (url.pathname === `${prefix}/pullrequests/77/labels` && method === "POST") {
                    if (mode === "permission-denied") return new Response("Forbidden", { status: 403 });
                    const payload = JSON.parse(String(init?.body)) as { name: string };
                    postedLabels.push(payload);
                    prLabels = [{ id: "1", name: payload.name, active: true }];
                    return Response.json({ id: "1", name: payload.name, active: true });
                }
                throw new Error(`Unexpected ADO endpoint: ${method} ${url.pathname}`);
            };

            const provider = new ExternalProvider(runner, fetcher);
            const binding = await provider.prepareLocalPublication(base.localConfig, item, wi, base.marker, base.implementation);
            await assert.rejects(() => provider.publishLocal(base.localConfig, item, wi, base.marker, base.implementation, binding), /Connection lost/);
            assert.equal(prCreatePosts, 1);
            assert.deepEqual(postedLabels, []);

            // findLocalPublication itself must remain strictly read-only.
            const directLookup = await provider.findLocalPublication(base.localConfig, item, wi, base.marker, binding);
            assert.equal(object(directLookup, "Direct ADO lookup").prNumber, 77);
            assert.deepEqual(postedLabels, []);

            const lifecycle = new Lifecycle(base.f.registry, provider);
            const featureId = seedUncertainLocalDispatch(lifecycle, base.localConfig, binding);
            const reconciled = await lifecycle.reconcile(featureId, opKey);

            assert.equal(prCreatePosts, 1, `ado:${mode}: reconcile must never retry PR creation`);
            assert.equal(object(reconciled, "Reconciled ADO receipt").prNumber, 77, `ado:${mode}`);
            assert.equal(lifecycle.store.state(featureId).operations.find((entry) => entry.key === opKey)?.status, "completed");
            if (mode === "apply") {
                assert.deepEqual(postedLabels, [{ name: SOFTWARE_FACTORY_PR_LABEL }]);
            } else {
                assert.deepEqual(postedLabels, []);
            }
        } finally {
            base.cleanup();
        }
    }
});
