// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { AgentRole, SfConfig } from "../core/config.ts";
import type { RunMetrics, RunStore, WorkflowKind } from "../core/store.ts";

export interface WorkflowAgentOptions {
    label?: string;
    schema?: Record<string, unknown>;
    model?: string;
    agent?: string;
    reasoningEffort?: string;
    contextTier?: string;
    timeoutSeconds?: number;
}

export interface WorkflowStepOptions {
    volatile?: boolean;
}

/**
 * Minimal structural contract matching Copilot SDK's Dynamic Workflow `run(ctx)` context
 * (see copilot-sdk/docs/workflows.md). Keeping this structural makes workflows 100%
 * testable with `node:test` without requiring the live Copilot host.
 */
export interface WorkflowCtx<TArgs = Record<string, unknown>> {
    runId: string;
    args: TArgs;
    signal?: AbortSignal;
    session?: { sessionId?: string };
    agent<T = string>(prompt: string, options?: WorkflowAgentOptions): Promise<T | null>;
    step<T>(key: string, producer: () => T | Promise<T>, options?: WorkflowStepOptions): Promise<T>;
    pause(key: string): Promise<void>;
    phase(title: string): void;
    log(message: string): void;
}

export interface BuildSummaryOutput {
    status: "completed" | "blocked";
    summary: string;
    blocker: string;
    testsAdded: Array<{ file: string; coverage: string }>;
    verificationNote: string;
}

export interface ReviewFinding {
    severity: "blocking" | "suggestion";
    file: string;
    issue: string;
    suggestedFix: string;
}

export interface ReviewVerdictOutput {
    verdict: "GO" | "REVISE";
    summary: string;
    findings: ReviewFinding[];
}

export interface ObserverFinding {
    source: string;
    file: string;
    issue: string;
    action: string;
    threadId?: string;
}

export interface ObserverVerdictOutput {
    verdict: "ready" | "repair" | "waiting-for-ci" | "needs-owner-decision";
    repairKind: "none" | "ci-failure" | "review-comment" | "merge-conflict" | "mixed";
    summary: string;
    findings: ObserverFinding[];
}

/**
 * All schemas below strictly conform to Copilot SDK's provider-native structured-output subset:
 * - object root
 * - every property typed and listed in `required`
 * - `additionalProperties: false` on every object
 * - object-shaped array items
 * - no `oneOf`, `allOf`, `const`, or `$ref`
 */
export const BUILD_SUMMARY_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: ["status", "summary", "blocker", "testsAdded", "verificationNote"],
    properties: {
        status: { type: "string", enum: ["completed", "blocked"] },
        summary: { type: "string", description: "Concise summary of code changes made in the worktree." },
        blocker: { type: "string", description: "Blocking issue if status is blocked, otherwise empty string." },
        testsAdded: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["file", "coverage"],
                properties: {
                    file: { type: "string" },
                    coverage: { type: "string" },
                },
            },
        },
        verificationNote: { type: "string", description: "Notes on test/build verification or CI handoff." },
    },
});

export const REVIEW_VERDICT_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: ["verdict", "summary", "findings"],
    properties: {
        verdict: { type: "string", enum: ["GO", "REVISE"] },
        summary: { type: "string", description: "Plain-language review summary." },
        findings: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["severity", "file", "issue", "suggestedFix"],
                properties: {
                    severity: { type: "string", enum: ["blocking", "suggestion"] },
                    file: { type: "string" },
                    issue: { type: "string" },
                    suggestedFix: { type: "string" },
                },
            },
        },
    },
});

export const OBSERVER_VERDICT_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: ["verdict", "repairKind", "summary", "findings"],
    properties: {
        verdict: {
            type: "string",
            enum: ["ready", "repair", "waiting-for-ci", "needs-owner-decision"],
        },
        repairKind: {
            type: "string",
            enum: ["none", "ci-failure", "review-comment", "merge-conflict", "mixed"],
        },
        summary: { type: "string", description: "Plain-language PR status summary." },
        findings: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["source", "file", "issue", "action", "threadId"],
                properties: {
                    source: { type: "string", description: "CI check name or reviewer login." },
                    file: { type: "string", description: "Affected file path or empty string." },
                    issue: { type: "string" },
                    action: { type: "string" },
                    threadId: { type: "string", description: "Exact review thread ID from snapshot if from an inline review comment, else empty string." },
                },
            },
        },
    },
});

export interface DesignMetaOutput {
    title: string;
    summary: string;
    targetRepos: Array<{ alias: string }>;
    featureFlags: Array<{ name: string; repo: string; framework: string; defaultOff: boolean }>;
    openDecisions: Array<{ question: string; recommendation: string }>;
}

export interface PlannedPbiItem {
    localId: string;
    title: string;
    repository: string;
    dependsOn: Array<{ id: string }>;
    isPremortem: boolean;
    summary: string;
    acceptanceCriteria: Array<{ criterion: string }>;
    files: Array<{ path: string }>;
    tests: Array<{ path: string }>;
}

export interface PlanOutput {
    summary: string;
    pbis: PlannedPbiItem[];
}

export interface RetirementCallSiteOutput {
    repository: string;
    deletionBoundaries: Array<{ detail: string }>;
    files: Array<{ path: string }>;
    focusedTests: Array<{ path: string }>;
}

export interface RetirementNoteOutput {
    flights: Array<{ name: string }>;
    definitionRepository: string;
    callSites: RetirementCallSiteOutput[];
    permanentBehavior: string;
    deletionBoundaries: Array<{ detail: string }>;
    retainedFallbacks: Array<{ detail: string }>;
    exposureUncertainty: string;
    rollbackConfiguration: string;
    proposedReviewer: string;
    files: Array<{ path: string }>;
    focusedTests: Array<{ path: string }>;
    historicalEnableNote: string;
    authorshipNote: string;
    exceptions: {
        apiIpcContractChange: boolean;
        behaviorChangeBeyondSwitch: boolean;
        addsReplacementSwitch: boolean;
        removesIndependentFallback: boolean;
        unresolvedDecisions: Array<{ decision: string }>;
    };
}

export const RETIREMENT_NOTE_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: [
        "flights",
        "definitionRepository",
        "callSites",
        "permanentBehavior",
        "deletionBoundaries",
        "retainedFallbacks",
        "exposureUncertainty",
        "rollbackConfiguration",
        "proposedReviewer",
        "files",
        "focusedTests",
        "historicalEnableNote",
        "authorshipNote",
        "exceptions",
    ],
    properties: {
        flights: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["name"],
                properties: { name: { type: "string" } },
            },
        },
        definitionRepository: {
            type: "string",
            description: "Repository alias holding the flight definition (retired last if cross-repo).",
        },
        callSites: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["repository", "deletionBoundaries", "files", "focusedTests"],
                properties: {
                    repository: { type: "string" },
                    deletionBoundaries: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["detail"],
                            properties: { detail: { type: "string" } },
                        },
                    },
                    files: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["path"],
                            properties: { path: { type: "string" } },
                        },
                    },
                    focusedTests: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["path"],
                            properties: { path: { type: "string" } },
                        },
                    },
                },
            },
        },
        permanentBehavior: { type: "string", description: "Enabled behavior becoming permanent." },
        deletionBoundaries: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["detail"],
                properties: { detail: { type: "string" } },
            },
        },
        retainedFallbacks: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["detail"],
                properties: { detail: { type: "string" } },
            },
        },
        exposureUncertainty: { type: "string" },
        rollbackConfiguration: { type: "string", description: "Older-binary ECS/config retention note." },
        proposedReviewer: { type: "string", description: "Proposed reviewer (recorded as proposed only)." },
        files: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["path"],
                properties: { path: { type: "string" } },
            },
        },
        focusedTests: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["path"],
                properties: { path: { type: "string" } },
            },
        },
        historicalEnableNote: {
            type: "string",
            description: "Informational 90+ day enablement context (recorded as unverified; empty string if unavailable).",
        },
        authorshipNote: {
            type: "string",
            description: "Informational original-author context from git history (recorded as unverified; empty string if unavailable).",
        },
        exceptions: {
            type: "object",
            additionalProperties: false,
            required: [
                "apiIpcContractChange",
                "behaviorChangeBeyondSwitch",
                "addsReplacementSwitch",
                "removesIndependentFallback",
                "unresolvedDecisions",
            ],
            properties: {
                apiIpcContractChange: { type: "boolean" },
                behaviorChangeBeyondSwitch: { type: "boolean" },
                addsReplacementSwitch: { type: "boolean" },
                removesIndependentFallback: { type: "boolean" },
                unresolvedDecisions: {
                    type: "array",
                    items: {
                        type: "object",
                        additionalProperties: false,
                        required: ["decision"],
                        properties: { decision: { type: "string" } },
                    },
                },
            },
        },
    },
});

export const DESIGN_META_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: ["title", "summary", "targetRepos", "featureFlags", "openDecisions"],
    properties: {
        title: { type: "string", description: "Concise engineering design title." },
        summary: { type: "string", description: "2-4 sentence plain-language summary of the design." },
        targetRepos: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["alias"],
                properties: { alias: { type: "string" } },
            },
        },
        featureFlags: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["name", "repo", "framework", "defaultOff"],
                properties: {
                    name: { type: "string" },
                    repo: { type: "string" },
                    framework: { type: "string" },
                    defaultOff: { type: "boolean" },
                },
            },
        },
        openDecisions: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: ["question", "recommendation"],
                properties: {
                    question: { type: "string" },
                    recommendation: { type: "string" },
                },
            },
        },
    },
});

export const PLAN_OUTPUT_SCHEMA = Object.freeze({
    type: "object",
    additionalProperties: false,
    required: ["summary", "pbis"],
    properties: {
        summary: { type: "string", description: "Concise rollout & vertical-slicing summary." },
        pbis: {
            type: "array",
            items: {
                type: "object",
                additionalProperties: false,
                required: [
                    "localId",
                    "title",
                    "repository",
                    "dependsOn",
                    "isPremortem",
                    "summary",
                    "acceptanceCriteria",
                    "files",
                    "tests",
                ],
                properties: {
                    localId: { type: "string", description: "Stable ID such as PBI-1, PBI-2." },
                    title: { type: "string" },
                    repository: { type: "string", description: "Single target repository alias." },
                    dependsOn: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["id"],
                            properties: { id: { type: "string" } },
                        },
                    },
                    isPremortem: { type: "boolean" },
                    summary: { type: "string" },
                    acceptanceCriteria: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["criterion"],
                            properties: { criterion: { type: "string" } },
                        },
                    },
                    files: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["path"],
                            properties: { path: { type: "string" } },
                        },
                    },
                    tests: {
                        type: "array",
                        items: {
                            type: "object",
                            additionalProperties: false,
                            required: ["path"],
                            properties: { path: { type: "string" } },
                        },
                    },
                },
            },
        },
    },
});

const GENERIC_FILENAMES = new Set(["design", "plan", "spec", "requirements", "readme", "brief", "task"]);

/**
 * Extract a meaningful title from a Markdown document's first `# H1` heading (skipping code fences),
 * avoiding generic filename leaks like `"design"` or `"plan"`.
 */
export function extractTitleFromMarkdown(markdown: string, fallback = ""): string {
    let inFence = false;
    const lines = markdown.split(/\r?\n/).slice(0, 50);
    for (const raw of lines) {
        const line = raw.trim();
        if (line.startsWith("```")) {
            inFence = !inFence;
            continue;
        }
        if (inFence) continue;
        const h1 = line.match(/^#\s+(.+?)\s*#*$/);
        if (h1) {
            const cleaned = h1[1]
                .replace(/^(?:Engineering\s+Design|Design(?:\s+Document)?|Implementation\s+Plan|Requirements|Specification)\s*:\s*/i, "")
                .trim()
                .slice(0, 100);
            if (cleaned && !GENERIC_FILENAMES.has(cleaned.toLowerCase())) {
                return cleaned;
            }
        }
    }
    const cleanFallback = fallback.trim();
    return cleanFallback && !GENERIC_FILENAMES.has(cleanFallback.toLowerCase()) ? cleanFallback : "";
}

/**
 * Extract distinct upstream Software Factory run IDs referenced via `.factory/runs/<runId>`
 * paths in workflow args or artifacts (for deterministic cross-phase feature grouping).
 */
export function extractLineageRunIds(
    sources: ReadonlyArray<string | null | undefined>,
    excludeRunId?: string,
): string[] {
    const found = new Set<string>();
    const re = /\.factory[/\\]runs[/\\]([a-zA-Z0-9._-]{4,128})(?:[/\\]|$)/g;
    for (const src of sources) {
        if (!src) continue;
        re.lastIndex = 0;
        let match: RegExpExecArray | null;
        while ((match = re.exec(src)) !== null) {
            const id = match[1];
            if (id && id !== excludeRunId) found.add(id);
        }
    }
    return [...found];
}

export function loadAndroidAuthLessons(workspaceRoot: string): string {
    const candidate = path.join(workspaceRoot, "tools", "sf", "lessons", "android-auth-lessons.md");
    return readTextIfExists(candidate) ?? "";
}

export function roleAgentOptions(
    config: SfConfig,
    role: AgentRole,
    options: {
        agent: string;
        label: string;
        schema?: Record<string, unknown>;
        timeoutSeconds?: number;
    },
): WorkflowAgentOptions {
    const roleCfg = config.roles[role];
    const out: WorkflowAgentOptions = {
        agent: options.agent,
        label: options.label,
    };
    if (options.schema) out.schema = options.schema;
    if (roleCfg?.model) out.model = roleCfg.model;
    if (roleCfg?.reasoningEffort) out.reasoningEffort = roleCfg.reasoningEffort;
    if (options.timeoutSeconds) out.timeoutSeconds = options.timeoutSeconds;
    return out;
}

export function ensureRunDir(config: SfConfig, runId: string): string {
    const safeId = runId.replace(/[^a-zA-Z0-9._-]+/g, "_");
    const dir = path.join(config.runsDir, safeId);
    mkdirSync(dir, { recursive: true });
    return dir;
}

export function writeRunArtifact(runDir: string, fileName: string, content: string): string {
    const fullPath = path.join(runDir, fileName);
    mkdirSync(path.dirname(fullPath), { recursive: true });
    writeFileSync(fullPath, content, "utf8");
    return fullPath;
}

export function readTextIfExists(filePath: string): string | null {
    if (!existsSync(filePath)) return null;
    return readFileSync(filePath, "utf8");
}

/**
 * Lightweight reporter wrapping `ctx.phase`, `ctx.log`, and the single SQLite `RunStore`.
 * Never throws on SQLite write contention so observability never kills a healthy workflow.
 */
export class RunTracker {
    private readonly store: RunStore | null;
    private readonly runId: string;
    private readonly workflow: WorkflowKind;
    private readonly ctx: WorkflowCtx<unknown>;
    private currentPhase = "Starting";
    private readonly recordedEvents = new Set<string>();

    constructor(ctx: WorkflowCtx<unknown>, workflow: WorkflowKind, store: RunStore | null, artifactDir: string) {
        this.ctx = ctx;
        this.workflow = workflow;
        this.runId = ctx.runId;
        this.store = store;
        this.safe(() => {
            for (const ev of this.store?.listEvents(this.runId, 200) ?? []) {
                this.recordedEvents.add(`${ev.phase}\u0000${ev.message}`);
            }
            this.store?.upsertRun({
                id: this.runId,
                workflow: this.workflow,
                status: "running",
                phase: this.currentPhase,
                artifactDir,
                sessionId: this.ctx.session?.sessionId ?? null,
            });
        });
    }

    private appendUniqueEvent(phase: string, message: string): void {
        const key = `${phase}\u0000${message}`;
        if (this.recordedEvents.has(key)) return;
        this.recordedEvents.add(key);
        this.store?.appendEvent(this.runId, phase, message);
    }

    phase(title: string, message?: string): void {
        this.currentPhase = title;
        this.ctx.phase(title);
        if (message) this.ctx.log(message);
        this.safe(() => {
            this.appendUniqueEvent(title, message ?? `Entered phase: ${title}`);
        });
    }

    log(message: string): void {
        this.ctx.log(message);
        this.safe(() => {
            this.appendUniqueEvent(this.currentPhase, message);
        });
    }

    update(fields: {
        status?: "running" | "paused" | "completed" | "failed" | "cancelled";
        featureId?: string | null;
        pbiId?: string | null;
        repo?: string | null;
        branch?: string | null;
        worktreePath?: string | null;
        prUrl?: string | null;
        summary?: string | null;
        error?: string | null;
        metrics?: RunMetrics | null;
    }): void {
        this.safe(() => {
            this.store?.upsertRun({
                id: this.runId,
                workflow: this.workflow,
                phase: this.currentPhase,
                ...fields,
            });
        });
    }

    private safe(fn: () => void): void {
        try {
            fn();
        } catch {
            // Observability writes must never abort workflow execution.
        }
    }
}

/**
 * Prevents runaway repair loops on the same commit SHA.
 */
export class RunawayGuard {
    private readonly maxRepairsPerSha: number;
    private readonly counts = new Map<string, number>();

    constructor(maxRepairsPerSha = 1) {
        this.maxRepairsPerSha = maxRepairsPerSha;
    }

    recordRepair(headSha: string): { allowed: boolean; count: number } {
        const key = headSha || "unknown";
        const next = (this.counts.get(key) ?? 0) + 1;
        this.counts.set(key, next);
        return { allowed: next <= this.maxRepairsPerSha, count: next };
    }
}

export function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        if (signal?.aborted) {
            reject(new Error("Workflow cancelled while waiting."));
            return;
        }
        const timer = setTimeout(() => {
            signal?.removeEventListener("abort", onAbort);
            resolve();
        }, ms);
        const onAbort = () => {
            clearTimeout(timer);
            reject(new Error("Workflow cancelled while waiting."));
        };
        signal?.addEventListener("abort", onAbort, { once: true });
    });
}
