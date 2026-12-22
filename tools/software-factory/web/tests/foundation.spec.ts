// Copyright (c) Microsoft Corporation. All rights reserved.

import { expect, test } from "@playwright/test";
import { execFileSync, spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Feature } from "../../core/contracts.ts";
import type { Configuration, FactoryFeature } from "../../core/lifecycle-contracts.ts";

const cli = fileURLToPath(new URL("../../tests/browser-server.ts", import.meta.url));
let child: ChildProcess;
let directory: string;
let url: string;

function cachedFeatures(): { features: FactoryFeature[] } {
    return JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const app = new Application();
        try { console.log(JSON.stringify({features: app.registry.list().map(feature => app.lifecycle.store.view(feature.id))})); } finally { app.close(); }
    `, new URL("../../core/application.ts", import.meta.url).href], {
        env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8",
    }));
}

test.beforeAll(async () => {
    directory = mkdtempSync(path.join(os.tmpdir(), "software-factory-browser-"));
    child = spawn(process.execPath, [cli, "serve"], {
        env: { ...process.env, SOFTWARE_FACTORY_HOME: directory, SOFTWARE_FACTORY_SESSION_STATE_ROOT: path.join(directory, "session-state") }, stdio: ["ignore", "pipe", "pipe", "ipc"],
    });
    url = await new Promise<string>((resolve, reject) => {
        let output = "";
        let errors = "";
        const timeout = setTimeout(() => reject(new Error(`Preview startup timed out: ${errors}`)), 15_000);
        child.stdout?.on("data", (chunk: Buffer) => {
            output += chunk.toString();
            const match = output.match(/Software Factory: (http:\/\/127\.0\.0\.1:\d+)/);
            if (match?.[1]) { clearTimeout(timeout); resolve(match[1]); }
        });
        child.stderr?.on("data", (chunk: Buffer) => { errors += chunk.toString(); });
        child.once("error", (error) => { clearTimeout(timeout); reject(error); });
        child.once("exit", (code) => { clearTimeout(timeout); reject(new Error(`Preview exited (${code}): ${errors}`)); });
    });
});

test.afterAll(async () => {
    if (child && child.exitCode === null && child.signalCode === null) {
        await new Promise<void>((resolve) => {
            child.once("exit", () => resolve());
            child.kill();
        });
    }
    if (directory) rmSync(directory, { recursive: true });
});

test("requirements, approval, shared-core reads, stale edits, and mobile layout", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(url);
    await expect(page.getByRole("heading", { name: "Give your next idea a home." })).toBeVisible();
    await page.getByRole("button", { name: "New feature", exact: true }).click();
    await page.getByLabel("Feature title").fill("IPC retry policy");
    await page.getByLabel("What are you trying to achieve?").fill("Make transient IPC failures recoverable without changing cancellation.");
    await page.getByLabel("What would success look like?").fill(
        "R1: Retry only transient IPC\n    errors.\nR2: Preserve existing cancellation behavior.",
    );
    await page.getByLabel("Scope decisions needed from you").fill("Which errors are transient?");
    await page.getByRole("button", { name: "Create feature", exact: true }).click();
    await expect(page.getByRole("heading", { name: "IPC retry policy", exact: true })).toBeVisible();
    await expect(page.locator(".requirement")).toHaveCount(2);
    await expect(page.locator(".requirement").first()).toContainText("Retry only transient IPC errors.");
    await expect(page.getByRole("button", { name: "Publish before approving", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: "Edit brief & criteria", exact: true }).click();
    await page.getByLabel("Scope decisions needed from you").fill("");
    await page.getByRole("button", { name: "Save new revision", exact: true }).click();
    await expect(page.locator(".feature-detail .eyebrow")).toContainText("REVISION 2");
    await page.getByLabel("ADO Feature work item ID").fill("123");
    await page.getByRole("button", { name: "Link & Publish to ID", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("local history is preserved");
    await page.getByRole("button", { name: "Publish to ADO", exact: true }).click();
    await expect(page.getByRole("link", { name: /ADO #123/ })).toBeVisible();
    await page.getByRole("button", { name: "Approve for design", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("Does not start AI work");
    await page.getByRole("button", { name: "Approve scope", exact: true }).click();
    await expect(page.locator(".feature-detail .tag")).toHaveText("Ready for design");
    await expect(page.getByRole("heading", { name: "Ready, not running." })).toBeVisible();
    await expect(page.getByRole("region", { name: "Workflow lifecycle" })).toBeVisible();
    await page.getByRole("button", { name: "Run guarded design", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("may consume AI credits");
    await page.getByRole("button", { name: "Not now", exact: true }).click();
    await expect(page.getByRole("region", { name: "Workflow lifecycle" })).toContainText("Not started.");

    const saved = cachedFeatures();
    const feature = saved.features[0];
    expect(feature?.status).toBe("ready_for_design");
    expect(feature?.history).toHaveLength(1);
    expect(feature?.approvals).toHaveLength(1);
    if (!feature) throw new Error("Saved feature was missing.");
    await page.screenshot({ path: test.info().outputPath("software-factory-desktop.png"), fullPage: true });

    await page.getByRole("button", { name: "Edit brief & criteria", exact: true }).click();
    await page.getByLabel("Feature title").fill("Unsaved browser draft");
    const session = await page.request.get(`${url}/api/session`);
    const { csrf } = await session.json() as { csrf: string };
    const changed = await page.request.post(`${url}/api/commands`, {
        headers: { Origin: url, "X-Software-Factory-CSRF": csrf },
        data: {
            kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id,
            input: {
                title: "Changed from another interface",
                requirements: feature.current.requirements, blockingUnknowns: [],
            },
        },
    });
    expect(changed.status()).toBe(200);
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(page.getByRole("alert")).toContainText("This feature changed since you started editing.");
    await page.getByRole("button", { name: "Save new revision", exact: true }).click();
    await expect(page.getByRole("alert").first()).toContainText("Requirements changed.");
    await expect(page.getByLabel("Feature title")).toHaveValue("Unsaved browser draft");
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Changed from another interface" })).toBeVisible();
    await expect(page.locator(".feature-detail .tag")).toHaveText("Needs review");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: test.info().outputPath("software-factory-mobile.png"), fullPage: true });
    expect(errors).toEqual([]);
});

test("a plain-language brief saves without criteria and Factory suggestions stay reviewable, not approved", async ({ page }) => {
    await page.goto(url);
    await page.getByRole("button", { name: "New feature", exact: true }).click();
    await page.getByLabel("Feature title").fill("Document local testing");
    const description = "Help a new contributor run Common's tests locally.\nDo not change production code or CI.";
    await page.getByLabel("What are you trying to achieve?").fill(description);
    await expect(page.getByLabel("What would success look like?")).not.toHaveAttribute("required", "");
    await page.getByRole("button", { name: "Create feature", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Document local testing", exact: true })).toBeVisible();
    await expect(page.locator(".feature-brief")).toContainText("Help a new contributor");
    await expect(page.getByRole("button", { name: "Publish before approving", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Run guarded design", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Draft success criteria with Factory", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("may consume AI credits");
    await expect(page.getByRole("dialog")).toContainText("Does not edit or approve the brief");
    await page.getByRole("button", { name: "Not now", exact: true }).click();
    const saved = cachedFeatures();
    const feature = saved.features.find((item) => item.current.title === "Document local testing")!;
    expect(feature.current.requirements).toEqual([]);
    expect(feature.approvals).toEqual([]);
    const application = new URL("../../core/application.ts", import.meta.url).href;
    execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const app = new Application();
        try {
            app.lifecycle.store.artifact(process.argv[2], "intake", process.argv[3], {
                summary: "A draft checklist to review and edit.",
                requirements: [
                    { id: "R1", text: "Document the verified prerequisites and test command." },
                    { id: "R2", text: "Leave production code and CI unchanged." }
                ],
                blockingUnknowns: []
            });
        } finally { app.close(); }
    `, application, feature.id, feature.current.id], {
        env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8",
    });
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(page.getByRole("region", { name: "Factory suggestions" })).toBeVisible();
    await expect(page.locator(".requirement")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Publish before approving", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: "Review and edit suggestions", exact: true }).click();
    await expect(page.getByLabel("What are you trying to achieve?")).toHaveValue(description);
    await expect(page.getByLabel("What would success look like?")).toHaveValue(
        "Document the verified prerequisites and test command.\nLeave production code and CI unchanged.",
    );
    await page.getByLabel("What would success look like?").fill(
        "Document the verified prerequisites and test command.\n- Keep production code, dependencies and CI unchanged.",
    );
    await page.getByRole("button", { name: "Save new revision", exact: true }).click();
    await expect(page.locator(".requirement")).toHaveCount(2);
    await expect(page.getByRole("region", { name: "Factory suggestions" })).toHaveCount(0);
    await expect(page.locator(".feature-detail .tag")).toHaveText("Needs review");
    await expect(page.getByRole("button", { name: "Publish before approving", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Run guarded design", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Edit brief & criteria", exact: true }).click();
    await expect(page.getByLabel("What would success look like?")).toHaveValue(
        "Document the verified prerequisites and test command.\nKeep production code, dependencies and CI unchanged.",
    );
    await page.screenshot({ path: test.info().outputPath("software-factory-plain-language-intake.png"), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("idle dashboards discover chat work, show progress and failures, and preserve drafts during live updates", async ({ page }) => {
    await page.goto(url);
    await expect(page.locator(".sync-badge")).toHaveText(/^(● Live|Synced)$/);
    const application = new URL("../../core/application.ts", import.meta.url).href;
    const external = (script: string, ...args: string[]) => execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const app = new Application();
        const actor = { channel: "chat", sessionId: "chat-fixture", reference: crypto.randomUUID() };
        try { ${script} } finally { app.close(); }
    `, application, ...args], { env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8" });
    const state = JSON.parse(external(`
        const feature = app.execute({ kind: "create_feature", requestId: "background-chat", input: {
            title: "Broker throttling", description: "Honor eSTS Retry-After for matching silent requests. Leave interactive requests available."
        } }, actor);
        const run = app.lifecycle.begin(feature.id, "intake", actor);
        app.lifecycle.store.updateExecution(feature.id, run.id, { status: "running", phase: "Draft success criteria" });
        console.log(JSON.stringify({ featureId: feature.id, executionId: run.id }));
    `)) as { featureId: string; executionId: string };
    const featureLink = page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Broker throttling/ });
    await expect(featureLink).toBeVisible({ timeout: 8000 });
    await featureLink.click();
    await expect(page.getByRole("heading", { name: "Factory is drafting your criteria" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Workflow lifecycle" })).toContainText("Started in Copilot chat");
    external(`
        app.lifecycle.store.updateExecution(process.argv[2], process.argv[3], {
            status: "error", phase: "Could not start workflow",
            error: "Could not resolve @github/copilot-sdk-win32-x64. Reinstall @github/copilot-sdk so its platform package is installed."
        });
    `, state.featureId, state.executionId);
    await expect(page.getByRole("heading", { name: "Draft success criteria failed" })).toBeVisible({ timeout: 8000 });
    await expect(page.getByRole("alert")).toContainText("copilot-sdk-win32-x64");
    await expect(page.getByRole("region", { name: "Feature activity" })).toContainText("Copilot chat");
    await expect(page.getByText("No native run ID was recorded.", { exact: false })).toBeVisible();
    await page.screenshot({ path: test.info().outputPath("software-factory-shared-failure.png"), fullPage: true });
    await page.getByRole("button", { name: "Try again", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("Draft success criteria with Factory?");
    await expect(page.getByRole("dialog")).toContainText("Honor eSTS Retry-After");
    await page.getByRole("button", { name: "Not now", exact: true }).click();
    await page.getByRole("button", { name: "Edit brief & criteria", exact: true }).click();
    await page.getByLabel("Feature title").fill("Unsaved work stays here");
    external(`
        const feature = app.registry.get(process.argv[2]);
        app.execute({ kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id,
            input: { title: "Scope updated in chat", description: "The updated Retry-After scope from chat." } }, actor);
    `, state.featureId);
    await expect(page.getByRole("alert")).toContainText("This feature changed since you started editing.", { timeout: 8000 });
    await expect(page.getByLabel("Feature title")).toHaveValue("Unsaved work stays here");
    await page.route(/\/api\/features(\?|$)/, (route) => route.fulfill({ status: 503, contentType: "application/json",
        body: JSON.stringify({ error: { code: "unavailable", message: "Connection lost" } }) }));
    await expect(page.getByRole("alert").filter({ hasText: /Reconnecting live updates.*Connection lost/ })).toBeVisible({ timeout: 8000 });
    await expect(page.getByLabel("Feature title")).toHaveValue("Unsaved work stays here");
    await page.unroute(/\/api\/features(\?|$)/);
    await expect(page.locator(".sync-badge")).toHaveText(/^(● Live|Synced)$/, { timeout: 20000 });
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("a completed design is readable before approval and approval offers a separate planning run", async ({ page }) => {
    const id = await new Promise<string>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("Design fixture timed out.")), 10_000);
        child.once("message", (message: { featureId?: string; error?: string }) => {
            clearTimeout(timer);
            if (message.featureId) resolve(message.featureId); else reject(new Error(message.error || "Invalid fixture response."));
        });
        child.send("seed-design");
    });
    await page.goto(url);
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Readable design review.*ADO #456/ }).click();
    await expect(page.getByRole("heading", { name: "Review the design" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Review design" })).toContainText("Keep the existing response contract intact.");
    await page.getByRole("button", { name: "Approve design", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("Does not start planning");
    await page.getByRole("dialog").getByRole("button", { name: "Approve design", exact: true }).click();
    await expect(page.getByRole("button", { name: "Create implementation plan", exact: true })).toBeVisible();
    const saved = cachedFeatures();
    const feature = saved.features.find((entry) => entry.id === id)!;
    expect(feature.factory.executions[0]?.status).toBe("completed");
    expect(feature.factory.controls).toHaveLength(0);
    await page.getByRole("button", { name: "Create implementation plan", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("Start implementation planning");
    await page.getByRole("button", { name: "Not now", exact: true }).click();

    await page.getByRole("button", { name: "Connections", exact: true }).click();
    const settings = page.getByLabel("Repository and ADO settings", { exact: true });
    const configuration = JSON.parse(await settings.inputValue());
    configuration.referenceRepositories = {
        caller: { provider: "github", hostname: "github.com", slug: "example/caller", baseBranch: "dev", account: "reader", localPath: "caller" },
    };
    await settings.fill(JSON.stringify(configuration));
    await page.getByRole("button", { name: "Review & save configuration", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Save connections", exact: true }).click();
    await page.getByRole("button", { name: "Close Connections", exact: true }).click();
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Readable design review.*ADO #456/ }).click();
    await expect(page.getByRole("heading", { name: "Shared source scope needs review" })).toBeVisible();
    await page.getByRole("button", { name: "Review shared reference sources", exact: true }).click();
    await expect(page.getByRole("dialog")).toContainText("Does not start AI work");
    await page.getByRole("dialog").getByRole("button", { name: "Not now", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Shared source scope needs review" })).toBeVisible();
    await page.getByRole("button", { name: "Review shared reference sources", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Publish reference sources", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Shared source scope needs review" })).toHaveCount(0);
    const afterSources = cachedFeatures().features.find((entry) => entry.id === id)!;
    expect(afterSources.factory.artifacts).toHaveLength(feature.factory.artifacts.length);
    expect(afterSources.factory.decisions).toEqual(feature.factory.decisions);
    expect(afterSources.factory.executions).toHaveLength(1);
    expect(afterSources.currentArtifacts.design).toBeNull();
});

test("historical design and plan revisions cannot approve or reject the current artifact", async ({ page }) => {
    const seed = (message: string) => new Promise<{ featureId: string; oldArtifactId: string; currentArtifactId: string }>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("Artifact history fixture timed out.")), 10_000);
        child.once("message", (response: { featureId: string; oldArtifactId: string; currentArtifactId: string; error?: string }) => {
            clearTimeout(timer);
            if (response.error) reject(new Error(response.error)); else resolve(response);
        });
        child.send(message);
    });
    const design = await seed("seed-review-designs");
    await page.goto(url);
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Historical artifact approvals/ }).click();
    const designStudio = page.getByRole("region", { name: "Review design" });
    await expect(designStudio.getByRole("button", { name: "Approve design", exact: true })).toBeEnabled();
    await page.getByLabel("DESIGN REVISION", { exact: true }).selectOption(design.oldArtifactId);
    await expect(designStudio).toContainText("Historical response design.");
    await expect(designStudio.getByRole("status")).toContainText("Viewing a historical design.");
    await expect(designStudio.getByRole("button", { name: "Approve design", exact: true })).toBeDisabled();
    await expect(designStudio.getByRole("button", { name: "Reject this scope", exact: true })).toBeDisabled();
    expect(cachedFeatures().features.find((entry) => entry.id === design.featureId)!.factory.decisions).toEqual([]);
    await page.getByLabel("DESIGN REVISION", { exact: true }).selectOption(design.currentArtifactId);
    await expect(designStudio).toContainText("Keep the existing response contract intact.");
    await designStudio.getByRole("button", { name: "Approve design", exact: true }).click();
    const dialog = page.getByRole("dialog");
    const review = dialog.getByRole("region", { name: "Exact approval review" });
    await expect(review).toContainText(`Design artifact: ${design.currentArtifactId}`);
    await expect(review).toContainText("Keep the existing response contract intact.");
    await expect(review).not.toContainText("Historical response design.");
    await dialog.getByRole("button", { name: "Approve design", exact: true }).click();
    await expect(page.getByRole("button", { name: "Create implementation plan", exact: true })).toBeVisible();
    expect(cachedFeatures().features.find((entry) => entry.id === design.featureId)!.factory.decisions.at(-1)?.targetId).toBe(design.currentArtifactId);

    const plan = await seed("seed-review-plans");
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    const planStudio = page.getByRole("region", { name: "Review plan" });
    await expect(planStudio.getByRole("button", { name: "Approve plan", exact: true })).toBeEnabled();
    await page.getByLabel("PLAN REVISION", { exact: true }).selectOption(plan.oldArtifactId);
    await expect(planStudio).toContainText("Historical implementation plan");
    await expect(planStudio.getByRole("status")).toContainText("Viewing a historical plan.");
    await expect(planStudio.getByRole("button", { name: "Approve plan", exact: true })).toBeDisabled();
    await expect(planStudio.getByRole("button", { name: "Reject this scope", exact: true })).toBeDisabled();
    await page.getByLabel("PLAN REVISION", { exact: true }).selectOption(plan.currentArtifactId);
    await planStudio.getByRole("button", { name: "Approve plan", exact: true }).click();
    await expect(review).toContainText(`Plan artifact: ${plan.currentArtifactId}`);
    await expect(review).toContainText("Current implementation plan");
    await expect(review).toContainText("Existing clients keep the response format.");
    await expect(review).not.toContainText("Historical implementation plan");
    await dialog.getByRole("button", { name: "Approve implementation plan", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    expect(cachedFeatures().features.find((entry) => entry.id === plan.featureId)!.factory.decisions.at(-1)?.targetId).toBe(plan.currentArtifactId);
});

test("invalid configuration drafts preserve the shell and report structural errors before saving", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(url);
    await page.getByRole("button", { name: "Connections", exact: true }).click();
    const settings = page.getByLabel("Repository and ADO settings", { exact: true });
    const valid = await settings.inputValue();
    const config = JSON.parse(valid) as Configuration;
    const repository = Object.values(config.repositories)[0];
    const cases = [
        { value: { repositories: { common: null }, boards: {} }, error: "repositories.common must be an object." },
        { value: { ...config, repositories: [] }, error: "repositories must be an object." },
        { value: { ...config, repositories: { common: { ...repository, provider: 42 } } }, error: "repositories.common.provider must be github or ado." },
        { value: { ...config, repositories: { common: { ...repository, hostname: {} } } }, error: "repositories.common.hostname must be a string." },
        { value: { ...config, referenceRepositories: { caller: null } }, error: "referenceRepositories.caller must be an object." },
        { value: { ...config, boards: [] }, error: "Boards must be an object." },
        { value: { ...config, boards: { ...config.boards, project: {} } }, error: "Boards project must be a string." },
        { value: { ...config, boards: { ...config.boards, parentId: {} } }, error: "Boards parentId must be a number or null." },
        { value: { ...config, delivery: { mode: {}, maxReviewRounds: 3 } }, error: "Delivery mode must be local or remote." },
        { value: { ...config, delivery: { mode: "local", maxReviewRounds: {} } }, error: "Delivery maxReviewRounds must be a number." },
    ];
    for (const { value, error } of cases) {
        const draft = JSON.stringify(value);
        await settings.fill(draft);
        await expect(page.getByRole("alert")).toContainText(error);
        await expect(settings).toHaveValue(draft);
        await expect(page.locator(".visual-config-studio")).toHaveCount(0);
        await expect(page.getByRole("button", { name: "Review & save configuration", exact: true })).toBeDisabled();
    }
    await settings.fill("{");
    await expect(page.getByRole("alert")).toBeVisible();
    await expect(settings).toHaveValue("{");
    await settings.fill(valid);
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: /Target Repositories/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Review & save configuration", exact: true })).toBeEnabled();
    const hostname = page.locator(".repo-mapper-card").first().getByLabel("Hostname", { exact: true });
    await hostname.fill("");
    await expect(hostname).toBeVisible();
    await hostname.fill("github.com");
    expect(errors).toEqual([]);
});

test("chat research and question rationale are visible before any native workflow exists", async ({ page }) => {
    const application = new URL("../../core/application.ts", import.meta.url).href;
    const chatTools = new URL("../../chat/tools.ts", import.meta.url).href;
    const external = (script: string, ...args: string[]) => execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const { createChatTools } = await import(process.argv[2]);
        const app = new Application();
        const actor = { channel: "chat", sessionId: "chat-progress-fixture", reference: crypto.randomUUID() };
        const host = { sessionId: actor.sessionId, capabilities: {}, ui: { confirm: async () => { throw new Error("Status cannot request approval."); } } };
        const report = createChatTools(() => app, () => host).find(tool => tool.name === "software_factory_report_progress");
        try { ${script} } finally { app.close(); }
    `, application, chatTools, ...args], { env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8" });
    const featureId = external(`
        const feature = app.execute({ kind: "create_feature", requestId: "visible-chat-research", input: {
            title: "Throttling scope research", description: "Honor Retry-After without blocking interactive requests."
        } }, actor);
        await report.handler({ featureId: feature.id, expectedRevision: feature.current.id, requestId: "research-start", progress: {
            stage: "research", status: "working",
            summary: "Inspecting Broker/Common and existing throttling behavior before recommending scope.",
            expectedOutput: "A recommended brief and success criteria, not implementation.",
            nextStep: "Present the recommended scope for review before design."
        } }, { sessionId: actor.sessionId, toolCallId: actor.reference });
        console.log(feature.id);
    `).trim();
    await page.goto(url);
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Throttling scope research/ }).click();
    await expect(page.getByRole("heading", { name: "Chat update: research and scope" })).toBeVisible();
    const progress = page.getByRole("region", { name: "Current chat progress" });
    await expect(progress).toContainText("A recommended brief and success criteria");
    await expect(progress).toContainText("Present the recommended scope for review");
    await expect(progress).toContainText("not proof of a running background agent");
    external(`
        const feature = app.registry.get(process.argv[3]);
        await report.handler({ featureId: feature.id, expectedRevision: feature.current.id, requestId: "scope-question", progress: {
            stage: "research", status: "waiting_for_user",
            summary: "Code research resolved request matching and retry handling. One rollout-scope decision remains.",
            expectedOutput: "A design-ready brief with an explicit compatibility boundary.",
            nextStep: "Save the selected scope and present it for approval.",
            question: {
                text: "Should the first rollout include legacy ADAL callers?",
                whyNeeded: "Legacy callers may lack the existing retry metadata; this changes compatibility scope.",
                recommendation: "Start with callers that support the existing retry metadata."
            }
        } }, { sessionId: actor.sessionId, toolCallId: actor.reference });
    `, featureId);
    await expect(page.getByRole("heading", { name: "Chat is waiting for your decision" })).toBeVisible({ timeout: 8000 });
    await expect(progress).toContainText("Should the first rollout include legacy ADAL callers?");
    await expect(progress).toContainText("this changes compatibility scope");
    await expect(progress).toContainText("Start with callers that support");
    await expect(progress).toContainText("Answer in the originating Copilot chat");
    await page.screenshot({ path: test.info().outputPath("software-factory-chat-context.png"), fullPage: true });
    external(`
        const feature = app.registry.get(process.argv[3]);
        app.execute({ kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id, input: {
            title: feature.current.title, description: "The user chose the supported-caller rollout.",
            requirements: [{ text: "Preserve the current supported-caller compatibility boundary." }]
        } }, actor);
    `, featureId);
    await expect(progress).toHaveCount(0, { timeout: 8000 });
    await expect(page.getByRole("button", { name: "Publish before approving", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Run guarded design", exact: true })).toHaveCount(0);
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("scope approval carries unresolved engineering tasks into design instead of requiring a completed design", async ({ page }) => {
    await page.goto(url);
    await page.getByRole("button", { name: "New feature", exact: true }).click();
    await page.getByLabel("Feature title").fill("Design-owned throttling tasks");
    await page.getByLabel("What are you trying to achieve?").fill("Throttle supported silent requests without changing interactive behavior.");
    await page.getByLabel("What would success look like?").fill("Interactive recovery remains usable during a cooldown.");
    await page.getByLabel("Work for the design agents").fill(
        "Trace IPC compatibility and original request-context propagation.\nDesign bounded-cache overflow without dropping active cooldowns.",
    );
    await page.getByRole("button", { name: "Create feature", exact: true }).click();
    await expect(page.getByRole("region", { name: "Design obligations" })).toContainText("bounded-cache overflow");
    await page.getByLabel("ADO Feature work item ID").fill("789");
    await page.getByRole("button", { name: "Link & Publish to ID", exact: true }).click();
    await page.getByRole("button", { name: "Publish to ADO", exact: true }).click();
    await expect(page.getByRole("button", { name: "Approve for design", exact: true })).toBeEnabled();
    await page.getByRole("button", { name: "Approve for design", exact: true }).click();
    await expect(page.getByRole("dialog").getByRole("heading", { name: "Approve feature scope?" })).toBeVisible();
    await expect(page.getByRole("dialog").locator(".confirmation-brief")).toBeHidden();
    await expect(page.getByRole("dialog").locator("pre")).toBeHidden();
    await page.getByRole("dialog").screenshot({ path: test.info().outputPath("software-factory-readable-approval.png") });
    await page.getByRole("dialog").getByText("Review brief and success criteria", { exact: true }).click();
    await expect(page.getByRole("dialog").locator(".confirmation-brief")).toBeVisible();
    await expect(page.getByRole("dialog")).toContainText("Work for the design agents");
    await expect(page.getByRole("dialog")).toContainText("without dropping active cooldowns");
    await page.getByRole("button", { name: "Approve scope", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Ready, not running.", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Run guarded design", exact: true })).toBeEnabled();
    await page.screenshot({ path: test.info().outputPath("software-factory-design-obligations.png"), fullPage: true });
    const saved = cachedFeatures();
    const feature = saved.features.find((entry) => entry.current.title === "Design-owned throttling tasks")!;
    expect(feature.current.designTasks).toHaveLength(2);
    expect(feature.current.blockingUnknowns).toEqual([]);
    expect(feature.approvals).toHaveLength(1);
    expect(feature.factory.executions).toHaveLength(0);
});

test("studio explorers surface Builder vs Reviewer rounds, Traceability, Plan DAG, Code Arena, Delivery Center, and Flight Recorder transcripts", async ({ page }) => {
    const application = new URL("../../core/application.ts", import.meta.url).href;
    execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const { teamConfig } = await import(process.argv[2]);
        const app = new Application();
        const actor = { channel: "chat", sessionId: "studio-fixture", reference: "studio-seed" };
        try {
            const configuration = teamConfig();
            configuration.repositories.example = configuration.repositories.common;
            app.lifecycle.configure(configuration, actor);
            const feature = app.execute({ kind: "create_feature", requestId: "studio-showcase", input: {
                title: "Studio Control Plane Showcase",
                description: "End-to-end showcase of Design, Plan DAG, Code Arena, and Subagent Flight Recorder.",
                requirements: [
                    { id: "R1", text: "Preserve IPC response envelope compatibility." },
                    { id: "R2", text: "Emit structured telemetry for retry outcomes." }
                ],
                blockingUnknowns: []
            } }, actor);
            app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
                { granted: true, revisionId: feature.current.id, actor });
            const run = app.lifecycle.begin(feature.id, "design", actor);
            app.lifecycle.store.updateExecution(feature.id, run.id, {
                runtimeId: "native-run-1", status: "Running".toLowerCase(), phase: "Independent review",
                usage: {
                    observedAt: Date.now(), activeMs: 14200, subagents: 3, nanoAiu: 48500,
                    declaredLimits: { maxTotalSubagents: 7 }, approvedLimits: null,
                    agents: [
                        { label: "Repository evidence", status: "completed", requestedModel: null, resolvedModel: "gpt-5.3-codex", activeMs: 4100 },
                        { label: "Design author", status: "completed", requestedModel: null, resolvedModel: "gpt-5.3-codex", activeMs: 6200 },
                        { label: "Independent design reviewer", status: "completed", requestedModel: null, resolvedModel: "gpt-5.3-codex", activeMs: 3900 }
                    ]
                }
            });
            app.lifecycle.store.recordTrace(feature.id, run.id, {
                id: "trace-tool-1", kind: "tool_call", timestamp: new Date().toISOString(),
                tool: "software_factory_read", target: "common/src/BrokerController.kt:10-90",
                detail: "VIEW (80 lines, 2,450 chars)", status: "completed",
                outputPreview: "class BrokerController { fun execute() {} }"
            });
            app.lifecycle.store.recordTrace(feature.id, run.id, {
                id: "trace-turn-1", kind: "agent_turn", timestamp: new Date().toISOString(),
                role: "software-factory-design-author", label: "Design author", target: "software-factory-design-author",
                detail: "Author complete Android design for R1 and R2.", status: "completed", durationMs: 6200,
                outputPreview: "{\\"stage0Revision\\": \\"rev-1\\", \\"sections\\": {\\"architectureAndDataControlFlow\\": \\"IPC flow...\\"}}"
            });
            const designArt = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
                recommendation: "GO to Planning",
                fixIterations: 1,
                stage0: { title: "Studio Control Plane Showcase", revision: feature.current.id, requirements: feature.current.requirements },
                evidence: {
                    approvalVerification: { verified: true, revision: feature.current.id, reference: "approval-1", rationale: "Verified Stage 0 signature" },
                    references: [
                        { id: "E1", repository: "common", revision: "abcdef123456", path: "common/src/BrokerController.kt", locator: "L10-L90" }
                    ],
                    facts: [
                        { statement: "BrokerController serializes IPC envelopes with versioned headers.", referenceIds: ["E1"] }
                    ],
                    conflicts: [], assumptions: ["IPC version remains v3"], unknowns: [], blockingUnknowns: []
                },
                design: {
                    stage0Revision: feature.current.id,
                    sections: {
                        problemAndScope: "Ensure IPC retries preserve envelope format.",
                        architectureAndDataControlFlow: "Route retry telemetry through Common IPC dispatcher."
                    },
                    traceability: [
                        { requirementId: "R1", sectionIds: ["problemAndScope"], evidenceIds: ["E1"], verification: "Unit test BrokerControllerTest" },
                        { requirementId: "R2", sectionIds: ["architectureAndDataControlFlow"], evidenceIds: ["E1"], verification: "Telemetry span assertion" }
                    ],
                    assumptions: ["IPC version remains v3"], openDecisions: ["Whether to batch retry metrics"], blockingUnknowns: []
                },
                reviews: [
                    {
                        round: 0,
                        review: {
                            criteria: [{ id: "approvedRequirementsUnchanged", pass: true }, { id: "measurableTelemetryAndSuccess", pass: false }],
                            findings: [{
                                id: "F1", rubricId: "measurableTelemetryAndSuccess", severity: "major",
                                location: "architectureAndDataControlFlow", evidence: "Missing span attribute name for retry count.",
                                requiredChange: "Specify retry_count attribute on IPC span."
                            }],
                            blockingUnknowns: []
                        }
                    },
                    {
                        round: 1,
                        review: {
                            criteria: [{ id: "approvedRequirementsUnchanged", pass: true }, { id: "measurableTelemetryAndSuccess", pass: true }],
                            findings: [],
                            blockingUnknowns: []
                        }
                    }
                ]
            }, null, run.id);
            app.lifecycle.store.updateExecution(feature.id, run.id, { status: "completed", phase: "Ready for human design review" });
            const planArt = app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, {
                summary: "Two-wave cross-repo implementation plan.",
                items: [
                    {
                        id: "PBI-1", title: "Add IPC retry envelope header in Common", repository: "example",
                        description: "Implement retry header in BrokerController.", requirementIds: ["R1"],
                        acceptanceCriteria: ["Existing callers receive identical envelope keys."],
                        dependsOn: [], files: ["common/src/BrokerController.kt"], tests: ["BrokerControllerTest"]
                    },
                    {
                        id: "PBI-2", title: "Emit retry_count telemetry span", repository: "example",
                        description: "Record retry_count on IPC spans.", requirementIds: ["R2"],
                        acceptanceCriteria: ["Span includes retry_count attribute."],
                        dependsOn: ["PBI-1"], files: ["common/src/Telemetry.kt"], tests: ["TelemetryTest"]
                    }
                ],
                blockingUnknowns: [],
                reviewHistory: [{ attempt: 0, review: { pass: true, findings: [] } }]
            }, designArt.id);
            app.lifecycle.store.artifact(feature.id, "implementation", feature.current.id, {
                mode: "local", maxRounds: 3,
                items: [{
                    itemId: "PBI-1", mode: "local", status: "published", observerStatus: "ready-for-human-merge",
                    branch: "factory/ab-101-pbi-1",
                    roundsCompleted: 3, maxRounds: 3,
                    receipt: { prNumber: 42, headSha: "2f28e37c76810daf213c2db8df05b027e97c3ce0", url: "https://github.com/example/repo/pull/42", files: ["common/src/BrokerController.kt"] },
                    observer: {
                        status: "ready-for-human-merge",
                        prUrl: "https://github.com/example/repo/pull/42",
                        summary: "PR #42 passes all 37 CI checks (36 SUCCESS, 1 SKIPPED) and all review threads are resolved.",
                        evidence: ["Common4j - Build & Test passed.", "Copilot inline thread resolved in commit 2f28e37c."]
                    },
                    repairs: [{
                        key: "repair-op-1", kind: "repair", itemId: "PBI-1", status: "completed",
                        updatedAt: new Date().toISOString(),
                        receipt: { headSha: "2f28e37c76810daf213c2db8df05b027e97c3ce0", prNumber: 42 },
                        repair: {
                            round: 0, expectedHead: "4b84dfb358966defb3e728a0637260366cebcdca",
                            builder: { verdict: "pass", summary: "Fixed null-header edge case in BrokerController.", files: ["common/src/BrokerController.kt"] },
                            review: { verdict: "pass", summary: "Independently verified tactical repair before push." }
                        }
                    }],
                    reviewHistory: [
                        {
                            round: 1, mode: "local",
                            review: {
                                pass: false, summary: "Missing null-safety guard on legacy header.",
                                criteria: [{ criterion: "Existing callers receive identical envelope keys.", status: "partial", evidence: "Null header throws NPE." }],
                                findings: [{
                                    id: "CR-1", severity: "major", category: "compatibility",
                                    file: "common/src/BrokerController.kt", location: "L44",
                                    evidence: "Unchecked header cast.", requiredChange: "Use safe fallback when header is absent."
                                }]
                            }
                        },
                        {
                            round: 2, mode: "local", builderSummary: "Added a fallback without verifying all callers.",
                            files: ["common/src/BrokerController.kt"], testsAddedOrUpdated: ["BrokerControllerTest"],
                            review: {
                                pass: true, summary: "The compatibility criterion still needs verification.",
                                criteria: [{ criterion: "Existing callers receive identical envelope keys.", status: "partial", evidence: "Legacy callers were not tested." }],
                                findings: []
                            }
                        },
                        {
                            round: 3, mode: "local", builderSummary: "Added safe fallback for absent legacy header.",
                            files: ["common/src/BrokerController.kt"], testsAddedOrUpdated: ["BrokerControllerTest"],
                            review: {
                                pass: true, summary: "All acceptance criteria and compatibility checks passed.",
                                criteria: [{ criterion: "Existing callers receive identical envelope keys.", status: "addressed", evidence: "Verified in BrokerControllerTest." }],
                                findings: []
                            }
                        }
                    ]
                }]
            }, planArt.id);
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                delivered: false,
                items: [{ key: "PBI-1", adoId: 101, title: "Add IPC retry envelope header in Common", repository: "example", status: "Committed", url: "https://dev.azure.com/org/proj/_workitems/edit/101" }],
                prs: [{ key: "PBI-1", repository: "example/repo", number: 42, url: "https://github.com/example/repo/pull/42", status: "open", head: "2f28e37c76810daf213c2db8df05b027e97c3ce0", title: "Retry envelope", baseBranch: "dev", workItemIds: [101], checks: "pending" }],
                validation: [{ itemId: "PBI-1", criterion: "Existing callers receive identical envelope keys.", status: "partial", evidence: "Verify off-flight flag." }],
                reviews: [{ itemId: "PBI-1", prNumber: 42, head: "2f28e37c76810daf213c2db8df05b027e97c3ce0", round: 1, maxRounds: 3, pass: false, status: "changes_requested", suggestedFeedback: "@copilot Verify off-flight flag." }],
                errors: []
            }, planArt.id);
        } finally { app.close(); }
    `, application, new URL("../../tests/team-provider.ts", import.meta.url).href], {
        env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8",
    });

    await page.goto(url);
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Studio Control Plane Showcase/ }).click();

    // Ensure competing second tab bar and duplicate bottom deliverables hub are gone
    await expect(page.locator(".studio-lens-bar")).toHaveCount(0);
    await expect(page.locator(".deliverables-hub")).toHaveCount(0);

    const stageNav = page.getByRole("group", { name: "Feature progress" });

    // 1. Verify Design Studio & Author vs. Reviewer Arena (active step = Design)
    const designReview = page.getByRole("region", { name: "Review design" });
    await expect(designReview.getByText("Stage 0 Provenance Verified")).toBeVisible();
    await designReview.getByRole("button", { name: /Author vs\. Reviewer/ }).click();
    await expect(designReview.getByRole("button", { name: /Round 1/ })).toContainText("1 Finding(s)");
    await designReview.getByRole("button", { name: /Round 1/ }).click();
    await expect(designReview.locator(".finding-card")).toContainText("Missing span attribute name for retry count.");
    await expect(designReview.locator(".finding-card")).toContainText("Addressed in next round ✓");

    // 2. Verify Traceability Matrix & Source Evidence Ledger
    await designReview.getByRole("button", { name: /Traceability & Evidence/ }).click();
    await expect(designReview.locator(".evidence-card")).toContainText("BrokerController serializes IPC envelopes with versioned headers.");

    // 3. Verify Unified Stage 3 -> Plan & DAG Studio (no duplicate bottom table/ASCII graph)
    await stageNav.getByRole("button", { name: /Plan/ }).click();
    const planStudio = page.getByRole("region", { name: "Plan Studio" });
    await expect(planStudio.getByText("WAVE 1", { exact: true })).toBeVisible();
    await expect(planStudio.getByText("WAVE 2", { exact: true })).toBeVisible();
    await expect(planStudio.locator(".dependency-graph")).toHaveCount(0);
    await planStudio.locator(".dag-node-card", { hasText: "PBI-2" }).click();
    await expect(planStudio.getByRole("complementary", { name: "Selected PBI Inspector" })).toContainText("Record retry_count on IPC spans.");

    // 4. Verify Stage 5 -> Code Builder vs. Reviewer (including Round 1 file fallback) + PR Observer & CI Repairs
    await stageNav.getByRole("button", { name: /Implementation/ }).click();
    const codeArena = page.getByRole("region", { name: "Code Arena Studio" });
    await expect(codeArena.getByText("branch: factory/ab-101-pbi-1")).toBeVisible();
    await codeArena.getByRole("button", { name: /Round 1/ }).click();
    await expect(codeArena.locator(".finding-card")).toContainText("Unchecked header cast.");
    await expect(codeArena.locator(".builder-pane")).toContainText("BrokerController.kt");
    await expect(codeArena.getByRole("button", { name: /Round 2/ })).toContainText("Changes required");
    await codeArena.getByRole("button", { name: /Round 3/ }).click();
    await expect(codeArena.locator(".reviewer-pane")).toContainText("All acceptance criteria and compatibility checks passed.");

    // Inspect PR Observer & Tactical Repair timeline
    await codeArena.getByRole("button", { name: /PR Observer & CI Repairs/ }).click();
    const observerPanel = codeArena.getByRole("region", { name: "PR Observer and Tactical Repair Timeline" });
    await expect(observerPanel).toContainText("Post-PR CI Supervision & Review Resolution");
    await expect(observerPanel).toContainText("TACTICAL REPAIR ROUND #1");
    await expect(observerPanel).toContainText("Fixed null-header edge case in BrokerController.");
    await expect(observerPanel).toContainText("Independently verified tactical repair before push.");

    // 5. Verify Stage 6 -> Delivery Studio resolves observer-verified CI: PASSING & contextual sign-off drawer
    await stageNav.getByRole("button", { name: /Verify & finish/ }).click();
    const deliveryStudio = page.getByRole("region", { name: "Delivery Studio" });
    await expect(deliveryStudio).toContainText("CI: PASSING ✓");
    await deliveryStudio.getByRole("button", { name: "Sign off gap…" }).click();
    await expect(deliveryStudio.getByLabel("Criterion Text")).toHaveValue("Existing callers receive identical envelope keys.");
    await deliveryStudio.getByText("Post Staged PR Review Comment or Link an External PR", { exact: true }).click();
    await deliveryStudio.getByLabel("PBI Key", { exact: true }).first().fill("PBI-1");
    await page.route("**/api/commands", async (route) => {
        if (route.request().postDataJSON().kind !== "review_pr") return route.continue();
        await route.fulfill({ json: { review: {
            pr: { number: 42, url: "https://github.com/example/repo/pull/42" },
            feedback: {
                inlineComments: [{ user: { login: "reviewer" }, path: "Response.kt", line: 42, body: "Live thread: preserve cancellation on retry." }],
                reviews: [{ body: "Live review summary: compatibility needs verification." }],
                conversation: [{ body: "Live conversation: include a regression test." }],
            },
        } } });
    });
    await deliveryStudio.getByRole("button", { name: "Load live PR threads", exact: true }).click();
    const liveReview = deliveryStudio.getByRole("region", { name: "Live PR review", exact: true });
    await expect(liveReview).toContainText("Live thread: preserve cancellation on retry.");
    await expect(liveReview).toContainText("Response.kt");
    await expect(liveReview).toContainText("Live review summary: compatibility needs verification.");
    await expect(liveReview).toContainText("Live conversation: include a regression test.");
    await expect(liveReview).toContainText("https://github.com/example/repo/pull/42");
    await deliveryStudio.getByLabel("Comment body (editable before posting)").fill("Draft response remains editable after loading threads.");
    await expect(liveReview).toBeVisible();
    await page.unroute("**/api/commands");

    // 6. Verify Stage 1 Scope Studio, Semantic SVG Icons, Revision Diffs Hub & Subagent Transcripts
    await stageNav.getByRole("button", { name: /Define success/ }).click();
    const scopeStudio = page.getByRole("region", { name: "Scope and Criteria Studio" });
    await expect(scopeStudio).toContainText("Stage 0 Scope Approval Recorded");

    // Verify semantic SVG icons render across stage cards, studio view tabs, sidebar, and topbar
    await expect(stageNav.locator(".phase-stage-icon svg.sf-icon")).toHaveCount(6);
    await expect(page.locator(".studio-view-tabs .studio-view-tab svg.sf-icon")).toHaveCount(3);
    await expect(page.locator(".sidebar-primary-nav svg.sf-icon")).toHaveCount(2);
    await expect(page.locator(".topbar-icon-cluster svg.sf-icon")).toHaveCount(3);

    // Inspect Revision Diffs Hub & Stage Diff Icons
    await page.getByRole("tab", { name: /Revision Diffs/ }).click();
    await expect(page.locator(".diff-stage-tabs .diff-stage-tab svg.sf-icon")).toHaveCount(3);

    // Inspect Subagent Transcripts
    await page.getByRole("tab", { name: /Subagent Transcripts/ }).click();
    const flightDock = page.getByRole("region", { name: "Live subagents and transcripts" });
    await expect(flightDock.getByLabel("Subagent Flight Recorder").getByText("48,500")).toBeVisible();
    await flightDock.locator(".swimlane-card").first().click();
    const specialistInspector = flightDock.getByRole("region", { name: "Selected Specialist Inspector" });
    await expect(specialistInspector).toContainText("ENFORCED REPOSITORY STANDARDS (DOMAIN PLAYBOOKS)");
    await expect(specialistInspector).toContainText("Codebase Research Standards");
    await expect(flightDock.getByText("common/src/BrokerController.kt:10-90")).toBeVisible();
    await flightDock.getByText("common/src/BrokerController.kt:10-90").click();
    await expect(flightDock.getByText("class BrokerController { fun execute() {} }")).toBeVisible();
    // Also verify selecting the 2nd specialist ('Design author') shows its Prompt & Deliverable in Prompts, Reasoning & Messages filter
    await flightDock.locator(".swimlane-card").nth(1).click();
    await flightDock.getByRole("tab", { name: /Prompts, Reasoning & Messages/ }).click();
    await expect(flightDock.getByText("Author complete Android design for R1 and R2.")).toBeVisible();
    await expect(flightDock.getByText("Architecture And Data Control Flow")).toBeVisible();

    // 7. Verify HTTP 401 session_required auto-rehandshakes /api/session transparently
    let injected401 = false;
    await page.route("**/api/features*", async (route) => {
        if (!injected401) {
            injected401 = true;
            await route.fulfill({
                status: 401,
                contentType: "application/json",
                body: JSON.stringify({ error: { code: "session_required", message: "Reload the local application to establish a session." } }),
            });
            return;
        }
        await route.continue();
    });
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    expect(injected401).toBe(true);
    await expect(page.locator(".sync-badge")).toHaveText(/^(● Live|Synced)$/);
    await page.unroute("**/api/features*");

    // 8. Verify Dark Studio default theme, Light Mode toggle, Mobile viewport overflow safety & Connections Mapper
    await expect(page.locator(".app-shell")).toHaveAttribute("data-theme", "dark");
    await page.getByRole("button", { name: "Light Mode", exact: true }).click();
    await expect(page.locator(".app-shell")).toHaveAttribute("data-theme", "light");
    await page.getByRole("button", { name: "Dark Studio", exact: true }).click();
    await expect(page.locator(".app-shell")).toHaveAttribute("data-theme", "dark");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.setViewportSize({ width: 1440, height: 900 });

    await page.getByRole("button", { name: "Connections", exact: true }).click();
    await expect(page.getByRole("heading", { name: /Target Repositories/ })).toBeVisible();
    await expect(page.getByRole("heading", { name: /Read-only Evidence Sources/ })).toBeVisible();
    const settings = page.getByLabel("Repository and ADO settings", { exact: true });
    const previousReferences = JSON.parse(await settings.inputValue()).referenceRepositories;
    await page.getByLabel("New reference repository alias").fill("consumer");
    await page.getByRole("button", { name: "+ Add reference repo", exact: true }).click();
    await expect(page.getByText("GITHUB · READ-ONLY")).toBeVisible();
    await page.getByRole("button", { name: "Review & save configuration", exact: true }).click();
    const confirmation = page.getByRole("dialog");
    await expect(confirmation.getByRole("heading", { name: "Read-only reference repositories" })).toBeVisible();
    await expect(confirmation).toContainText("Evidence only; not backlog or coding targets.");
    await expect(confirmation).toContainText("consumer (read-only reference, not a delivery target)");
    await confirmation.getByRole("button", { name: "Not now", exact: true }).click();
    const persisted = await page.request.get(`${url}/api/configuration`);
    const savedConfiguration = await persisted.json();
    expect(savedConfiguration.configuration.value.referenceRepositories).toEqual(previousReferences);
    await page.screenshot({ path: test.info().outputPath("software-factory-studio-dark.png"), fullPage: true });
});

test("design revision diff renders canonical change-record field differences even when summary and sections are unchanged", async ({ page }) => {
    const application = new URL("../../core/application.ts", import.meta.url).href;
    execFileSync(process.execPath, ["--input-type=module", "-e", `
        const { Application } = await import(process.argv[1]);
        const app = new Application();
        const actor = { channel: "chat", sessionId: "canonical-diff-fixture", reference: "canonical-diff-seed" };
        try {
            const feature = app.execute({ kind: "create_feature", requestId: "canonical-field-diff", input: {
                title: "Canonical Design Field Diff Showcase",
                description: "Verify non-summary canonical change-record edits render their before/after field diffs.",
                requirements: [{ id: "R1", text: "Preserve retry compatibility when throttling is inactive." }],
                blockingUnknowns: [],
            } }, actor);
            app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
                { granted: true, revisionId: feature.current.id, actor });
            const sharedSections = {
                problemAndScope: "Keep existing silent request handling unchanged unless cooldown applies.",
            };
            const baseChange = {
                id: "CHG-1",
                repository: "common",
                path: "common/src/RetryPolicy.kt",
                kind: "modify",
                classification: "runtime-modification",
                implementation: "required",
                runtimeBehaviorChange: true,
                flagIds: ["FF_RETRY_GUARD"],
                noFlagReason: "",
                baselineBehavior: "OLD_BASELINE_MARKER: always re-evaluates cooldown on interactive calls.",
                requestedDelta: "Preserve existing interactive bypass semantics.",
                necessity: "Required by R1.",
                verification: "RetryPolicyTest",
                requirementIds: ["R1"],
                sectionIds: ["problemAndScope"],
                traceIds: ["TR-1"],
                evidenceIds: ["E1"],
                counterevidence: {
                    result: "absent",
                    searchSummary: "Searched RetryPolicy call sites in common.",
                    conclusion: "OLD_COUNTEREVIDENCE_CONCLUSION: no interactive bypass found.",
                    referenceIds: ["E1"],
                },
            };
            const revisedChange = {
                ...baseChange,
                classification: "existing-behavior",
                implementation: "regression-only",
                runtimeBehaviorChange: false,
                flagIds: [],
                noFlagReason: "Existing behavior verified; regression test only.",
                baselineBehavior: "NEW_BASELINE_MARKER: interactive callers already bypass cooldown.",
                counterevidence: {
                    result: "present",
                    searchSummary: "Verified interactive caller guard in InteractiveDispatcher.kt.",
                    conclusion: "NEW_COUNTEREVIDENCE_CONCLUSION: bypass already implemented.",
                    referenceIds: ["E1", "E2"],
                },
            };
            app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
                recommendation: "GO to Planning",
                design: {
                    stage0Revision: feature.current.id,
                    sections: sharedSections,
                    changes: [baseChange],
                },
            });
            app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
                recommendation: "GO to Planning",
                design: {
                    stage0Revision: feature.current.id,
                    sections: sharedSections,
                    changes: [revisedChange],
                },
            });
        } finally { app.close(); }
    `, application], {
        env: { ...process.env, SOFTWARE_FACTORY_HOME: directory }, encoding: "utf8",
    });

    await page.goto(url);
    await page.getByRole("navigation", { name: "Features" }).getByRole("button", { name: /Canonical Design Field Diff Showcase/ }).click();

    // Reach Revision Diff directly inside Design Studio (2 generations, no review history)
    const designReview = page.getByRole("region", { name: "Review design" });
    await designReview.getByRole("button", { name: /Revision Diff \(2\)/ }).click();

    const fieldDiffs = designReview.getByRole("definition").first();
    await expect(fieldDiffs).toBeVisible();
    const changeItem = designReview.locator(".diff-chg-item", { hasText: "CHG-1" });
    await expect(changeItem).toContainText("MODIFIED");
    await expect(changeItem).toContainText("Preserve existing interactive bypass semantics.");
    await expect(changeItem).toContainText("Baseline behavior");
    await expect(changeItem).toContainText("OLD_BASELINE_MARKER");
    await expect(changeItem).toContainText("NEW_BASELINE_MARKER");
    await expect(changeItem).toContainText("Implementation");
    await expect(changeItem).toContainText("required");
    await expect(changeItem).toContainText("regression-only");
    await expect(changeItem).toContainText("Classification");
    await expect(changeItem).toContainText("runtime-modification");
    await expect(changeItem).toContainText("existing-behavior");
    await expect(changeItem).toContainText("Runtime behavior change");
    await expect(changeItem).toContainText("FF_RETRY_GUARD");
    await expect(changeItem).toContainText("Existing behavior verified; regression test only.");
    await expect(changeItem).toContainText("Counterevidence");
    await expect(changeItem).toContainText("OLD_COUNTEREVIDENCE_CONCLUSION");
    await expect(changeItem).toContainText("NEW_COUNTEREVIDENCE_CONCLUSION");

    // Also verify the top-level Revision Diffs tab renders the same canonical field diffs cleanly on mobile
    await page.getByRole("tab", { name: /Revision Diffs/ }).click();
    const hub = page.getByRole("region", { name: "Stage 1, 2 and 3 Revision Diff Explorer" });
    await expect(hub.locator(".diff-chg-item", { hasText: "CHG-1" })).toContainText("NEW_BASELINE_MARKER");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
