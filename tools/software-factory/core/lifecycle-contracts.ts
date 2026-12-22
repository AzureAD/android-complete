// Copyright (c) Microsoft Corporation. All rights reserved.

import { exactKeys, FactoryError, object, parseSuccessCriteria, text, type Actor, type Feature, type Requirement } from "./contracts.ts";
import type { ActivityEntry } from "./progress.ts";

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type Stage = "design" | "plan" | "retirement" | "backlog" | "dispatch" | "complete";
export type WorkflowKind = "intake" | "design" | "plan" | "implement" | "lifecycle" | "monitor" | "check";
export type CodingMode = "local" | "remote";
export const DEFAULT_CODING_MODE: CodingMode = "local";
export const DEFAULT_REVIEW_ROUNDS = 3;
export interface DeliverySettings {
    mode: CodingMode;
    maxReviewRounds: number;
}
export interface RepositoryTarget {
    provider: "github" | "ado";
    hostname: string;
    slug: string;
    baseBranch: string;
    account: string;
    localPath: string;
}
export interface Configuration {
    repositories: Record<string, RepositoryTarget>;
    referenceRepositories?: Record<string, RepositoryTarget>;
    boards: {
        organization: string; project: string; workItemType: string; areaPath: string;
        iterationPath: string; assignee: string; parentId: number | null;
    };
    delivery?: DeliverySettings;
}
export interface ConfigRevision { id: string; value: Configuration; hash: string; createdAt: string }
export interface PlannedItem {
    id: string; title: string; repository: string; description: string;
    requirementIds: string[]; acceptanceCriteria: string[]; dependsOn: string[];
    files: string[]; tests: string[];
}
export interface Plan {
    summary: string;
    planMarkdown?: string;
    items: PlannedItem[];
    blockingUnknowns: string[];
    reviewHistory?: Json[];
}
export interface PlanReviewResult {
    pass: boolean;
    verdict: "GO" | "REVISE";
    findings: string[];
    reviewMarkdown?: string;
    unparseable?: boolean;
}
export interface IntakeProposal { summary: string; requirements: Requirement[]; blockingUnknowns: string[]; designTasks?: string[] }
export interface CodeImplementationFile {
    path: string;
    action: "write" | "delete";
    content: string;
}
export interface CodeImplementationProposal {
    summary: string;
    files: CodeImplementationFile[];
    testsAddedOrUpdated: string[];
    blockingUnknowns: string[];
}
export const CODE_REVIEW_CATEGORIES = [
    "correctness", "acceptance_criteria", "compatibility", "security_privacy", "concurrency", "tests", "telemetry",
] as const;
export type CodeReviewCategory = (typeof CODE_REVIEW_CATEGORIES)[number];
export interface CodeReviewFinding {
    id: string;
    severity: "blocker" | "major" | "minor";
    category: CodeReviewCategory;
    file: string;
    location: string;
    evidence: string;
    requiredChange: string;
}
export interface CodeReviewCriterionResult {
    criterion: string;
    status: "addressed" | "partial" | "missing" | "unknown";
    evidence: string;
}
export interface CodeReviewResult {
    pass: boolean;
    summary: string;
    criteria: CodeReviewCriterionResult[];
    findings: CodeReviewFinding[];
}
export interface CodeReviewRoundSummary {
    itemId: string;
    head: string;
    round: number;
    maxRounds: number;
    pass: boolean;
    status: "approved" | "changes_requested" | "max_rounds_exceeded";
    findings: CodeReviewFinding[];
    suggestedFeedback: string | null;
}
export interface Artifact {
    id: string; kind: "intake" | "design" | "plan" | "retirement" | "implementation" | "implementation_attempt" | "monitor" | "legacy" | "planning_attempt";
    requirementsRevision: string; parentId: string | null; generation: number;
    configurationId: string | null;
    analysisHash: string;
    executionId: string | null;
    hash: string; content: Json; createdAt: string;
}
export interface Decision {
    id: string; stage: Stage; targetId: string; scopeHash: string;
    scope: Json; approved: boolean; actor: Actor; createdAt: string;
}
export interface Feedback { id: string; stage: "design" | "plan"; revision: string; text: string; createdAt: string }
export interface WorkItem {
    key: string; adoId: number; url: string; title: string; repository: string; status: string;
}
export interface PullRequest {
    key: string; repository: string; number: number; url: string; status: "open" | "merged" | "closed";
    head: string; checks: "passing" | "pending" | "failing" | "unknown"; title: string;
    baseBranch: string; workItemIds: number[];
}
export interface PublicationSource {
    head: string; indexTree: string; base: string; tree: string;
}
export interface LocalPublicationBinding {
    branch: string; headSha: string; source: PublicationSource;
    target: {
        provider: RepositoryTarget["provider"]; hostname: string; slug: string; baseBranch: string;
        publisherId: string; publisherAccount: string;
    };
}
export type ObserverMutation =
    | { kind: "stage"; prNumber: number; headSha: string; buildId: number; stageId: string; attempt: number; before: Json }
    | { kind: "policy"; prNumber: number; headSha: string; evaluationId: string; before: Json }
    | { kind: "status"; prNumber: number; headSha: string; before: string; body: string };
export interface ObserverEffectPlan { mutations: ObserverMutation[]; result: Json }
export interface Operation {
    key: string; kind: "work_item" | "links" | "dispatch" | "dispatch_status" | "feedback" | "repair" | "observer"; itemId: string;
    planId: string; configurationId: string;
    claimId: string;
    dispatchMode?: "local" | "remote";
    publicationBinding?: LocalPublicationBinding;
    repair?: {
        publicationKey: string; round: number; expectedHead: string;
        phase: "building" | "reviewed" | "prepared" | "pushed" | "failed";
        builderInFlight?: boolean; preparedTree?: string;
        builder?: Json; review?: Json; source?: PublicationSource; files?: CodeImplementationFile[];
        sourceFingerprint?: string; headSha?: string; mergeParent?: string; mergeConflicts?: string[];
        verification?: Json; threads?: Json[];
    };
    observer?: {
        publicationKey: string; headSha: string; purpose: "checkout" | "transient" | "stale-policy" | "status";
        result: Json; identity: Json;
        mutations: { value: ObserverMutation; status: "prepared" | "sending" | "completed"; receipt: Json | null }[];
    };
    manualConsent?: { scopeHash: string; actor: Actor };
    manualScope?: Json;
    resolution?: { kind: "confirmed_not_sent"; reason: string; actor: Actor; createdAt: string };
    status: "inflight" | "completed" | "reconciliation_required" | "failed";
    approvalId: string; receipt: Json | null; error: string | null; updatedAt: string;
}
export type ExecutionLimits = Record<string, number | null>;
export interface SessionBinding {
    sessionId: string;
    kind: "chat" | "owned";
    established: boolean;
    publishedSessionUri?: string | null;
    hostComputeId?: string;
    publicationError?: string | null;
}
export interface WorkflowAdmission {
    requirementsRevision: string; configurationId: string | null;
    sessionOwner?: { sessionId: string | null; kind: "chat" | "owned" };
}

export interface ExecutionTraceEntry {
    id: string;
    kind: "tool_call" | "agent_turn";
    timestamp: string;
    role?: string;
    label?: string;
    tool?: string;
    target?: string;
    detail?: string;
    status: "running" | "completed" | "failed";
    durationMs?: number;
    outputPreview?: string;
}

export interface Execution {
    id: string; kind: WorkflowKind; requirementsRevision: string; configurationId: string | null;
    sessionId: string; runtimeId: string | null; parentSessionId: string | null;
    sessionKind?: "chat" | "owned";
    reuseSession?: boolean;
    admissionClaim?: string;
    status: "starting" | "running" | "paused" | "completed" | "cancelled" | "error" | "superseded";
    phase: string; generation: { design: number; plan: number }; sourcePins: Record<string, string>;
    runtimeFingerprint: string;
    requestedBy?: Actor;
    delivery?: DeliverySettings;
    errorCode?: string | null;
    registration?: WorkflowRegistration;
    launchContext?: { hostExecutable: string; extensionNode: string; nodeVersion: string; nativeRuntime: string };
    limits: ExecutionLimits;
    usage?: {
        observedAt: number; activeMs: number; subagents: number; nanoAiu: number;
        declaredLimits: Record<string, number>; approvedLimits: Record<string, number> | null;
        agents: { label: string; status: string; requestedModel: string | null; resolvedModel: string | null; activeMs: number }[];
    };
    trace?: ExecutionTraceEntry[];
    observationError?: string | null;
    checkpoints: Record<string, number>; outcome: Json | null; error: string | null;
    createdAt: string; updatedAt: string;
}
export interface WorkflowRegistration {
    sessionId: string; workflowNames: string[]; runtimeFingerprint: string;
    nodeExecutable?: string; nodeVersion?: string;
    readerAgent?: string;
}
export interface ProgressInput {
    stage: "intake" | "research" | "design" | "plan" | "delivery" | "monitor";
    status: "working" | "waiting_for_user" | "blocked" | "idle";
    summary: string; expectedOutput: string; nextStep: string;
    question?: { text: string; whyNeeded: string; recommendation: string };
}
export interface ChatProgress extends ProgressInput {
    id: string; requestId: string; requirementsRevision: string; actor: Actor; createdAt: string;
    auditSequence: number; decisionId: string | null;
}
export interface FactoryState {
    version: 2;
    artifacts: Artifact[]; decisions: Decision[]; feedback: Feedback[];
    operations: Operation[]; executions: Execution[];
    events: { id: string; kind: string; reference: string; createdAt: string; message?: string; actor?: Actor }[];
    progress: ChatProgress[];
    sessionBinding?: SessionBinding | null;
    completed: { revision: string; monitorId: string; decisionId: string } | null;
    cancelled: boolean;
    prBindings: { planId: string; itemId: string; number: number; actor: Actor }[];
    waivers: { id: string; monitorId: string; itemId: string; criterion: string; reason: string; actor: Actor }[];
    schedule: { minutes: number; nextAt: string; actor: Actor; scopeHash: string } | null;
    controls: { id: string; executionId: string; action: "pause" | "resume" | "cancel"; limits: ExecutionLimits;
        status: "pending" | "running" | "completed" | "error"; error: string | null; actor: Actor }[];
}
export interface FactoryFeature extends Feature {
    factory: FactoryState; lifecycleStatus: string;
    sessionOwnerOnline?: boolean | null;
    activity: ActivityEntry[];
    currentProgress: ChatProgress | null;
    currentArtifacts: { intake: string | null; design: string | null; plan: string | null; monitor: string | null; retirement?: string | null; planningAttempt?: string | null };
    recovery?: {
        code: "shared_completion_reconciliation_required"; message: string;
        command: { kind: "reconcile_shared_completion"; featureId: string };
    };
    configurationMismatch?: {
        code: "shared_mapping_required"; message: string;
        sharedConfigurationId: string; localConfigurationId: string | null;
        command: { kind: "update_shared_references"; featureId: string };
    };
    shared?: { target: { organization: string; project: string; workItemId: number }; revision: number; digest: string;
        lock: { id: string; kind: string; actor: { id: string; displayName: string }; createdAt: string } | null };
}
export interface GatePreview {
    stage: Stage; targetId: string; scopeHash: string; scope: Json;
    context?: Json;
    ready: boolean; blockers: string[]; approved: boolean;
}
export interface MonitorReport {
    observedAt: string; items: WorkItem[]; prs: PullRequest[];
    validation: { itemId: string; criterion: string; status: "addressed" | "partial" | "missing" | "unknown"; evidence: string }[];
    reviews?: CodeReviewRoundSummary[];
    errors: string[]; delivered: boolean;
}

export interface TranscriptAgentSummary {
    agentId: string;
    label: string;
    agentType: string;
    status: string;
    model: string | null;
    reasoningEffort: string | null;
    startedAtMs: number | null;
    completedAtMs: number | null;
    activeMs: number;
    nanoAiu: number;
    messageCount: number;
    thoughtCount: number;
    toolCallCount: number;
    totalTokens: number;
}

export interface TranscriptMessageItem {
    id: string;
    kind: "prompt" | "thought" | "assistant" | "tool_call" | "lifecycle";
    timestamp: string;
    turnId?: string;
    title: string;
    content: string;
    attachedDataPreview?: string;
    toolName?: string;
    toolTarget?: string;
    toolStatus?: "running" | "completed" | "failed";
    toolOutput?: string;
    tokens?: {
        input: number;
        reasoning: number;
        output: number;
        durationMs?: number;
    };
}

export interface WorkflowProgressItem {
    seq: number;
    kind: string;
    title: string;
    summary?: string;
    outcome?: string;
    prUrl?: string | null;
    recordedAt: number;
}

export interface ExecutionTranscriptResponse {
    executionId: string;
    runtimeId: string | null;
    source: "session_events" | "trace_fallback";
    agents: TranscriptAgentSummary[];
    progress: WorkflowProgressItem[];
    selectedAgentId: string | null;
    transcript: TranscriptMessageItem[];
}

export function strings(value: unknown, name: string, nonempty = false): string[] {
    if (!Array.isArray(value) || (nonempty && !value.length)) throw new FactoryError("invalid_input", `${name} must be ${nonempty ? "a nonempty" : "an"} array.`);
    return value.map((item) => text(item, name));
}

export function jsonValue(value: unknown): Json {
    if (value === null || typeof value === "boolean" || typeof value === "string") return value;
    if (typeof value === "number" && Number.isFinite(value)) return value;
    if (Array.isArray(value)) return value.map(jsonValue);
    if (typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, jsonValue(item)]));
    throw new FactoryError("invalid_json_value", "Artifacts must be finite JSON values.");
}

export function parseIntakeProposal(value: unknown, previous: Requirement[] = []): IntakeProposal {
    const proposal = object(value, "Intake proposal");
    exactKeys(proposal, ["summary", "requirements", "blockingUnknowns", "designTasks"], "Intake proposal");
    const requirements = parseSuccessCriteria(proposal.requirements, previous);
    if (!requirements.length || new Set(requirements.map((entry) => entry.text)).size !== requirements.length) {
        throw new FactoryError("invalid_intake_proposal", "Factory must propose at least one distinct, reviewable success criterion.", 502);
    }
    const blockingUnknowns = proposal.blockingUnknowns === undefined ? [] : strings(proposal.blockingUnknowns, "Open questions");
    const designTasks = proposal.designTasks === undefined ? [] : strings(proposal.designTasks, "Design tasks");
    return { summary: text(proposal.summary, "Proposal explanation"), requirements, blockingUnknowns,
        ...(designTasks.length ? { designTasks } : {}) };
}

export function deliverySettings(config?: Configuration | null, overrides?: { mode?: unknown; maxReviewRounds?: unknown }): DeliverySettings {
    const rawMode = overrides?.mode !== undefined ? overrides.mode : config?.delivery?.mode ?? DEFAULT_CODING_MODE;
    if (rawMode !== "local" && rawMode !== "remote") {
        throw new FactoryError("invalid_configuration", "Coding mode must be local or remote.");
    }
    const rawRounds = overrides?.maxReviewRounds !== undefined ? overrides.maxReviewRounds : config?.delivery?.maxReviewRounds ?? DEFAULT_REVIEW_ROUNDS;
    if (typeof rawRounds !== "number" || !Number.isSafeInteger(rawRounds) || rawRounds < 1 || rawRounds > 10) {
        throw new FactoryError("invalid_configuration", "maxReviewRounds must be an integer between 1 and 10.");
    }
    return { mode: rawMode, maxReviewRounds: rawRounds };
}

export function parseConfiguration(value: unknown): Configuration {
    const config = object(value, "Configuration");
    exactKeys(config, ["repositories", "referenceRepositories", "boards", "delivery"], "Configuration");
    const repositories = parseRepositories(config.repositories);
    if (!Object.keys(repositories).length) throw new FactoryError("invalid_configuration", "Configure at least one target repository.");
    const references = config.referenceRepositories === undefined ? {} : parseRepositories(config.referenceRepositories);
    if (Object.keys(references).some((alias) => Object.hasOwn(repositories, alias))) {
        throw new FactoryError("invalid_configuration", "Target and read-only reference repositories must use distinct aliases.");
    }
    const boards = object(config.boards, "Boards");
    exactKeys(boards, ["organization", "project", "workItemType", "areaPath", "iterationPath", "assignee", "parentId"], "Boards");
    const metadata = (value: unknown, name: string) => {
        if (typeof value !== "string") throw new FactoryError("invalid_configuration", `${name} must be a string; leave it empty until configured.`);
        return value.trim();
    };
    const organization = metadata(boards.organization, "Boards organization");
    if (organization && !/^[a-zA-Z0-9_-]+$/.test(organization)) throw new FactoryError("invalid_configuration", "Boards organization must be a name, not a URL.");
    if (boards.parentId !== null && (!Number.isSafeInteger(boards.parentId) || Number(boards.parentId) <= 0)) throw new FactoryError("invalid_configuration", "Parent ID must be a positive integer or null.");
    let delivery: DeliverySettings | undefined;
    if (config.delivery !== undefined) {
        const rawDelivery = object(config.delivery, "Delivery settings");
        exactKeys(rawDelivery, ["mode", "maxReviewRounds"], "Delivery settings");
        delivery = deliverySettings(null, rawDelivery);
    }
    return {
        repositories,
        ...(Object.keys(references).length ? { referenceRepositories: references } : {}),
        boards: {
            organization, project: metadata(boards.project, "Boards project"), workItemType: metadata(boards.workItemType, "Work item type"),
            areaPath: metadata(boards.areaPath, "Area path"), iterationPath: metadata(boards.iterationPath, "Iteration path"),
            assignee: typeof boards.assignee === "string" ? boards.assignee.trim() : text(boards.assignee, "Assignee"),
            parentId: boards.parentId === null ? null : Number(boards.parentId),
        },
        ...(delivery ? { delivery } : {}),
    };
}

function parseRepositories(value: unknown): Record<string, RepositoryTarget> {
    const repositories: Record<string, RepositoryTarget> = {};
    for (const [key, raw] of Object.entries(object(value, "Repositories")).sort(([a], [b]) => a.localeCompare(b))) {
        if (!/^[a-zA-Z0-9_-]+$/.test(key) || ["__proto__", "constructor", "prototype"].includes(key)) throw new FactoryError("invalid_configuration", "Repository keys must use safe, non-reserved aliases.");
        const repo = object(raw, "Repository");
        exactKeys(repo, ["provider", "hostname", "slug", "baseBranch", "account", "localPath"], "Repository");
        if (repo.provider !== "github" && repo.provider !== "ado") throw new FactoryError("invalid_configuration", "Repository provider must be github or ado.");
        const hostname = text(repo.hostname, "Hostname").toLowerCase();
        if (!/^(?=.{1,253}$)[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(hostname) || !hostname.includes(".")) {
            throw new FactoryError("invalid_configuration", "Use an explicit DNS hostname without a scheme, port, or credentials.");
        }
        const slug = text(repo.slug, "Repository slug");
        const segments = slug.split("/");
        if (segments.length !== (repo.provider === "github" ? 2 : 3) || segments.some((segment) => !/^[a-zA-Z0-9_. -]+$/.test(segment) || segment === "..")) {
            throw new FactoryError("invalid_configuration", "Use owner/repo for GitHub or organization/project/repo for ADO.");
        }
        if (repo.provider === "ado" && hostname !== "dev.azure.com") throw new FactoryError("invalid_configuration", "The ADO adapter currently requires dev.azure.com.");
        if (repo.provider === "ado" && repo.account !== "") throw new FactoryError("invalid_configuration", "ADO uses the explicitly documented current az identity; leave its GitHub account field empty.");
        const baseBranch = text(repo.baseBranch, "Base branch");
        if (/[\s~^:?*[\]\\]/.test(baseBranch) || baseBranch.includes("..") || baseBranch.startsWith("-")) {
            throw new FactoryError("invalid_configuration", "Invalid base branch.");
        }
        repositories[key] = {
            provider: repo.provider, hostname, slug, baseBranch,
            account: repo.provider === "github" ? text(repo.account, "GitHub account") : "",
            localPath: text(repo.localPath, "Repository local path"),
        };
    }
    return repositories;
}

export function sourceRepositories(config: Configuration | null): Record<string, RepositoryTarget> {
    return { ...config?.repositories, ...config?.referenceRepositories };
}

export function analysisConfiguration(config: Configuration | null): Json {
    const describe = (repositories: Record<string, RepositoryTarget>) => Object.fromEntries(Object.entries(repositories).sort(([a], [b]) => a.localeCompare(b)).map(([key, repo]) => [key, {
        provider: repo.provider, hostname: repo.hostname, slug: repo.slug, baseBranch: repo.baseBranch,
    }]));
    const references = config?.referenceRepositories || {};
    return { repositories: describe(config?.repositories || {}),
        ...(Object.keys(references).length ? { referenceRepositories: describe(references) } : {}) };
}

export function sharedConfiguration(config: Configuration): Configuration {
    const normalized = parseConfiguration(config);
    const sharedRepositories = (repositories: Record<string, RepositoryTarget>) =>
        Object.fromEntries(Object.entries(repositories).sort(([a], [b]) => a.localeCompare(b)).map(([key, repo]) =>
            [key, { ...repo, localPath: ".", account: repo.provider === "github" ? "local-account-required" : "" }]));
    return {
        boards: { ...normalized.boards },
        repositories: sharedRepositories(normalized.repositories),
        ...(normalized.referenceRepositories ? { referenceRepositories: sharedRepositories(normalized.referenceRepositories) } : {}),
        ...(normalized.delivery ? { delivery: { ...normalized.delivery } } : {}),
    };
}

function normalizedPlanStrings(value: unknown, name: string, nonempty = false): string[] {
    let rawItems: unknown[];
    if (value === undefined || value === null) {
        if (nonempty) throw new FactoryError("invalid_plan", `${name} must be a nonempty array.`);
        return [];
    } else if (typeof value === "string") {
        const trimmed = value.trim();
        rawItems = trimmed ? [trimmed] : [];
    } else if (Array.isArray(value)) {
        rawItems = value;
    } else {
        throw new FactoryError("invalid_plan", `${name} must be ${nonempty ? "a nonempty" : "an"} array.`);
    }
    const seen = new Set<string>();
    const result: string[] = [];
    for (const entry of rawItems) {
        if (typeof entry !== "string") {
            throw new FactoryError("invalid_plan", `${name} entries must be strings.`);
        }
        const trimmed = entry.trim();
        if (!trimmed || seen.has(trimmed)) continue;
        seen.add(trimmed);
        result.push(trimmed);
    }
    if (nonempty && !result.length) {
        throw new FactoryError("invalid_plan", `${name} must be a nonempty array.`);
    }
    return result;
}

function tryParseJsonRecord(textValue: string): Record<string, unknown> | null {
    const trimmed = textValue.trim();
    if (!trimmed.startsWith("{") || !trimmed.endsWith("}")) return null;
    try {
        const parsed = JSON.parse(trimmed);
        return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed as Record<string, unknown> : null;
    } catch {
        return null;
    }
}

function extractFencedJsonRecords(raw: string): Array<{ index: number; length: number; data: Record<string, unknown> }> {
    const matches: Array<{ index: number; length: number; data: Record<string, unknown> }> = [];
    const lines = raw.split(/\r?\n/);
    let offset = 0;
    let openFence: { char: string; length: number; start: number; bodyStart: number } | null = null;
    for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i]!;
        const lineStart = offset;
        const newlineMatch = raw.slice(lineStart + line.length).match(/^\r?\n/);
        const lineEnd = lineStart + line.length + (newlineMatch ? newlineMatch[0].length : 0);
        if (!openFence) {
            const openMatch = line.match(/^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)$/);
            if (openMatch && !(openMatch[1]![0] === "`" && openMatch[2]!.includes("`"))) {
                openFence = {
                    char: openMatch[1]![0]!,
                    length: openMatch[1]!.length,
                    start: lineStart,
                    bodyStart: lineEnd,
                };
            }
        } else {
            const closeMatch = line.match(/^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$/);
            if (closeMatch && closeMatch[1]![0] === openFence.char && closeMatch[1]!.length >= openFence.length) {
                const body = raw.slice(openFence.bodyStart, lineStart);
                const parsed = tryParseJsonRecord(body);
                if (parsed) {
                    matches.push({ index: openFence.start, length: lineEnd - openFence.start, data: parsed });
                }
                openFence = null;
            }
        }
        offset = lineEnd;
    }
    return matches;
}

function extractMarkdownAndJson(
    raw: string,
    predicate: (data: Record<string, unknown>) => boolean = () => true,
): { markdown: string; data: Record<string, unknown> | null } {
    const trimmed = raw.trim();
    if (!trimmed) return { markdown: "", data: null };
    const direct = tryParseJsonRecord(trimmed);
    if (direct && predicate(direct)) return { markdown: "", data: direct };

    const matches = extractFencedJsonRecords(raw).filter((entry) => predicate(entry.data));
    if (matches.length) {
        const chosen = matches[matches.length - 1]!;
        const before = raw.slice(0, chosen.index).trim();
        const after = raw.slice(chosen.index + chosen.length).trim();
        const markdown = [before, after].filter(Boolean).join("\n\n").trim();
        return { markdown, data: chosen.data };
    }

    if (trimmed.endsWith("}")) {
        for (let idx = trimmed.lastIndexOf("{"); idx >= 0; idx = idx > 0 ? trimmed.lastIndexOf("{", idx - 1) : -1) {
            const candidate = tryParseJsonRecord(trimmed.slice(idx));
            if (candidate && predicate(candidate)) {
                return { markdown: trimmed.slice(0, idx).trim(), data: candidate };
            }
        }
    }
    return { markdown: trimmed, data: null };
}

function deriveSummaryFromMarkdown(markdown: string): string {
    const blocks = markdown
        .replace(/\r\n/g, "\n")
        .split(/\n{2,}/)
        .map((block) => block.trim())
        .filter(Boolean);
    for (const block of blocks) {
        if (!/^#{1,6}\s+/.test(block) && !/^```/.test(block)) {
            return block.replace(/\s+/g, " ").slice(0, 400).trim();
        }
    }
    for (const block of blocks) {
        const heading = block.replace(/^#{1,6}\s+/, "").trim();
        if (heading) return heading.slice(0, 400);
    }
    return "";
}

export function parsePlan(value: unknown, config: Configuration, requirementIds: string[]): Plan {
    if (typeof value === "string") {
        return parsePlanOutput(value, config, requirementIds);
    }
    const plan = object(value, "Plan");
    if (!Array.isArray(plan.items) || !plan.items.length) throw new FactoryError("invalid_plan", "A plan must contain work items.");
    const items: PlannedItem[] = plan.items.map((raw: unknown) => {
        const item = object(raw, "Planned work item");
        const repository = text(item.repository, "Repository key");
        if (!Object.hasOwn(config.repositories, repository)) throw new FactoryError("invalid_plan", `Unknown repository: ${repository}.`);
        const description = text(item.description, "Self-contained description");
        if (/design-docs[\\/]|file:\/\/|(?:^|[^A-Za-z0-9])[A-Za-z]:[\\/]/i.test(description)) throw new FactoryError("invalid_plan", "Cloud coding specifications cannot depend on local design files or drive paths.");
        const covered = normalizedPlanStrings(item.requirementIds, "Requirement IDs", true);
        if (covered.some((id) => !requirementIds.includes(id))) throw new FactoryError("invalid_plan", "A work item references an unknown requirement.");
        const criteria = normalizedPlanStrings(item.acceptanceCriteria, "Acceptance criteria", true);
        const files = normalizedPlanStrings(item.files, "Expected files");
        if (files.some((file) => /^(?:[\\/]|[A-Za-z]:[\\/])|(?:^|[\\/])\.\.(?:[\\/]|$)/.test(file))) throw new FactoryError("invalid_plan", "Expected files must stay within the target repository.");
        return {
            id: text(item.id, "Work item key"), title: text(item.title, "Work item title"), repository, description,
            requirementIds: covered, acceptanceCriteria: criteria,
            dependsOn: normalizedPlanStrings(item.dependsOn, "Dependencies"), files,
            tests: normalizedPlanStrings(item.tests, "Expected tests"),
        };
    });
    const ids = new Set(items.map((item) => item.id));
    if (ids.size !== items.length || items.some((item) => item.dependsOn.some((id) => !ids.has(id) || id === item.id))) {
        throw new FactoryError("invalid_plan", "Work item keys must be unique and dependencies must name other known items.");
    }

    if (requirementIds.some((id) => !items.some((item) => item.requirementIds.includes(id)))) throw new FactoryError("invalid_plan", "Every approved requirement must be covered.");
    const remaining = new Set(ids);
    while (remaining.size) {
        const ready = items.filter((item) => remaining.has(item.id) && item.dependsOn.every((id) => !remaining.has(id)));
        if (!ready.length) throw new FactoryError("invalid_plan", "The work item dependency graph contains a cycle.");
        ready.forEach((item) => remaining.delete(item.id));
    }
    const planMarkdown = typeof plan.planMarkdown === "string" && plan.planMarkdown.trim() ? plan.planMarkdown.trim() : undefined;
    const rawSummary = typeof plan.summary === "string" && plan.summary.trim()
        ? plan.summary.trim()
        : (planMarkdown ? deriveSummaryFromMarkdown(planMarkdown) : "");
    const summary = text(rawSummary, "Plan summary");
    return {
        summary,
        ...(planMarkdown ? { planMarkdown } : {}),
        items,
        blockingUnknowns: normalizedPlanStrings(plan.blockingUnknowns, "Blocking unknowns"),
        ...(Array.isArray(plan.reviewHistory) ? { reviewHistory: plan.reviewHistory.map(jsonValue) } : {}),
    };
}

export function parsePlanOutput(raw: unknown, config: Configuration, requirementIds: string[]): Plan {
    if (typeof raw === "string") {
        const { markdown, data } = extractMarkdownAndJson(raw);
        if (!data) {
            throw new FactoryError("invalid_plan", "Planner output must include a JSON object or trailing fenced JSON block with planned work items.");
        }
        const existingMarkdown = typeof data.planMarkdown === "string" && data.planMarkdown.trim() ? data.planMarkdown.trim() : "";
        const planMarkdown = markdown || existingMarkdown || undefined;
        return parsePlan({ ...data, ...(planMarkdown ? { planMarkdown } : {}) }, config, requirementIds);
    }
    return parsePlan(raw, config, requirementIds);
}

function isTrivialFinding(line: string): boolean {
    return /^(?:none|no(?:\s+blocking)?\s+(?:findings|issues|problems|changes)|n\/?a|all\s+clear)\.?$/i.test(line.trim());
}

function extractReviewFindingsFromJson(rawFindings: unknown): string[] | null {
    if (rawFindings === undefined || rawFindings === null) return [];
    let list: unknown[];
    if (typeof rawFindings === "string") {
        list = [rawFindings];
    } else if (Array.isArray(rawFindings)) {
        list = rawFindings;
    } else if (typeof rawFindings === "object") {
        list = [rawFindings];
    } else {
        return null;
    }
    const out: string[] = [];
    const seen = new Set<string>();
    for (const entry of list) {
        let findingText = "";
        if (typeof entry === "string") {
            findingText = entry.trim();
        } else if (entry && typeof entry === "object" && !Array.isArray(entry)) {
            const rec = entry as Record<string, unknown>;
            const severity = typeof rec.severity === "string" ? rec.severity.trim().toLowerCase() : "";
            if (["suggestion", "minor", "nit", "info", "non-blocking"].includes(severity)) continue;
            const candidates = [
                rec.issue,
                rec.message,
                rec.description,
                rec.text,
                rec.finding,
                rec.reason,
                rec.summary,
                rec.requiredChange,
            ];
            const matched = candidates.find((v): v is string => typeof v === "string" && v.trim().length > 0);
            if (matched) {
                findingText = matched.trim();
            } else if (Object.keys(rec).length > 0) {
                findingText = JSON.stringify(rec);
            } else {
                return null;
            }
        } else {
            return null;
        }
        if (!findingText || isTrivialFinding(findingText) || seen.has(findingText)) continue;
        seen.add(findingText);
        out.push(findingText);
    }
    return out;
}

function extractMarkdownReviewBullets(markdown: string, passingVerdict: boolean): string[] {
    const lines = markdown.replace(/\r\n/g, "\n").split("\n");
    const findingsSectionBullets: string[] = [];
    const allBullets: string[] = [];
    const explicitBlockingBullets: string[] = [];
    let inFindingsSection = false;
    let sawFindingsHeading = false;

    const headingRe = /^[ \t]*(?:#{1,6}[ \t]+|\*{1,2})([^*\n]+?)(?:\*{1,2})?[ \t]*:?[ \t]*$/;
    const findingsHeadingRe = /\b(?:(?:blocking|critical|major|review)\s+)?(?:findings?|issues?|problems?|defects?|blockers?|gaps?|required\s+changes?)\b/i;
    const bulletRe = /^[ \t]*(?:[-*•]|\d+[.)])[ \t]+(.+?)[ \t]*$/;
    const explicitBlockingRe = /^(?:\*{1,2})?(?:\[(?:blocking|blocker|critical|defect|finding|issue)\](?:\*{1,2})?(?:\s*[:\-]|\s+)|(?:blocking|blocker|critical|defect|finding|issue)(?:\*{1,2})?\s*[:\-](?:\*{1,2})?)/i;

    for (const line of lines) {
        const headingMatch = line.match(headingRe);
        if (headingMatch && !bulletRe.test(line)) {
            const headingTitle = headingMatch[1]!.trim();
            if (findingsHeadingRe.test(headingTitle)) {
                inFindingsSection = true;
                sawFindingsHeading = true;
            } else {
                inFindingsSection = false;
            }
            continue;
        }
        const bulletMatch = line.match(bulletRe);
        if (!bulletMatch) continue;
        const item = bulletMatch[1]!.trim();
        if (!item || isTrivialFinding(item)) continue;
        allBullets.push(item);
        if (inFindingsSection) findingsSectionBullets.push(item);
        if (explicitBlockingRe.test(item)) {
            explicitBlockingBullets.push(item);
        }
    }

    const dedupe = (items: string[]) => [...new Set(items)];
    if (sawFindingsHeading) return dedupe([...findingsSectionBullets, ...explicitBlockingBullets]);
    if (!passingVerdict) return dedupe(allBullets);
    return dedupe(explicitBlockingBullets);
}

const PLAN_REVIEW_JSON_FIELDS = [
    "pass", "verdict", "findings", "issues", "blockingFindings", "blocking_findings", "reviewMarkdown",
] as const;

const PLAN_MARKDOWN_VERDICT_RE = /^[ \t]*(?:#{1,6}[ \t]*)?(?:\*{1,2})?verdict(?:\*{1,2})?[ \t]*[:\-](?:\*{1,2})?[ \t]*(?:\*{1,2})?(go|pass|approve|approved|revise|fail|no[- ]?go|nogo|reject|changes[_ -]?requested)(?:\*{1,2})?\b/im;

function isPlanReviewJsonRecord(rec: Record<string, unknown>): boolean {
    return PLAN_REVIEW_JSON_FIELDS.some((key) => Object.hasOwn(rec, key));
}

function parseMarkdownPlanVerdict(markdown: string): boolean | null {
    const match = markdown.match(PLAN_MARKDOWN_VERDICT_RE);
    if (!match) return null;
    const verdictWord = match[1]!.toLowerCase();
    return ["go", "pass", "approve", "approved"].includes(verdictWord);
}

export function parsePlanReviewOutput(raw: unknown): PlanReviewResult {
    const unparseable = (reviewMarkdown?: string): PlanReviewResult => ({
        pass: false,
        verdict: "REVISE",
        findings: ["Independent plan review returned empty or unparseable output."],
        unparseable: true,
        ...(reviewMarkdown ? { reviewMarkdown } : {}),
    });

    const normalizeRecord = (rec: Record<string, unknown>, markdownContext?: string): PlanReviewResult => {
        const inlineMarkdown = typeof rec.reviewMarkdown === "string" && rec.reviewMarkdown.trim() ? rec.reviewMarkdown.trim() : "";
        const outerMarkdown = markdownContext?.trim() || "";
        const proseSources = [...new Set([outerMarkdown, inlineMarkdown].filter(Boolean))];
        const reviewMarkdown = proseSources.join("\n\n");

        let hasDecision = false;
        let verdictPassed = true;
        if (rec.pass !== undefined) {
            if (typeof rec.pass !== "boolean") return unparseable(reviewMarkdown || undefined);
            hasDecision = true;
            if (!rec.pass) verdictPassed = false;
        }
        if (rec.verdict !== undefined) {
            if (typeof rec.verdict !== "string") return unparseable(reviewMarkdown || undefined);
            const norm = rec.verdict.trim().toLowerCase();
            if (["go", "pass", "approve", "approved"].includes(norm)) {
                hasDecision = true;
            } else if (["revise", "fail", "no-go", "nogo", "no go", "reject", "changes_requested", "changes-requested"].includes(norm)) {
                hasDecision = true;
                verdictPassed = false;
            } else {
                return unparseable(reviewMarkdown || undefined);
            }
        }
        if (!hasDecision) return unparseable(reviewMarkdown || undefined);

        const combinedFindings: string[] = [];
        const seen = new Set<string>();
        const addFinding = (item: string) => {
            if (!seen.has(item)) {
                seen.add(item);
                combinedFindings.push(item);
            }
        };

        for (const fieldName of ["findings", "issues", "blockingFindings", "blocking_findings"] as const) {
            if (rec[fieldName] === undefined) continue;
            const parsed = extractReviewFindingsFromJson(rec[fieldName]);
            if (parsed === null) return unparseable(reviewMarkdown || undefined);
            for (const item of parsed) addFinding(item);
        }

        for (const prose of proseSources) {
            const mdVerdict = parseMarkdownPlanVerdict(prose);
            if (mdVerdict === false) verdictPassed = false;
            const proseBullets = extractMarkdownReviewBullets(prose, verdictPassed && mdVerdict !== false);
            for (const item of proseBullets) addFinding(item);
        }

        const pass = verdictPassed && combinedFindings.length === 0;
        return {
            pass,
            verdict: pass ? "GO" : "REVISE",
            findings: !pass && !combinedFindings.length
                ? ["Independent plan review did not pass; verify every approved requirement and criterion."]
                : combinedFindings,
            ...(reviewMarkdown ? { reviewMarkdown } : {}),
        };
    };

    if (raw === null || raw === undefined) return unparseable();
    if (typeof raw === "object" && !Array.isArray(raw)) {
        return normalizeRecord(raw as Record<string, unknown>);
    }
    if (typeof raw !== "string") return unparseable();

    const trimmed = raw.trim();
    if (!trimmed) return unparseable();

    const { markdown, data } = extractMarkdownAndJson(trimmed, isPlanReviewJsonRecord);
    if (data) return normalizeRecord(data, markdown);

    const verdictPassed = parseMarkdownPlanVerdict(trimmed);
    if (verdictPassed === null) return unparseable(trimmed);

    const findings = extractMarkdownReviewBullets(trimmed, verdictPassed);
    const pass = verdictPassed && findings.length === 0;
    return {
        pass,
        verdict: pass ? "GO" : "REVISE",
        findings: !pass && !findings.length
            ? ["Independent plan review requested revisions without listing specific bullets; inspect reviewMarkdown."]
            : findings,
        reviewMarkdown: trimmed,
    };
}

export function parseMonitor(value: unknown): MonitorReport {
    const report = object(value, "Monitor report");
    if (!Array.isArray(report.items) || !Array.isArray(report.prs) || !Array.isArray(report.validation) || typeof report.delivered !== "boolean") {
        throw new FactoryError("invalid_monitor", "Monitor report has an invalid shape.");
    }
    const items = report.items.map((raw: unknown): WorkItem => {
        const item = object(raw, "Observed work item");
        if (!Number.isSafeInteger(item.adoId) || Number(item.adoId) <= 0) throw new FactoryError("invalid_monitor", "Observed work item ID is invalid.");
        return { key: text(item.key, "Item key"), adoId: Number(item.adoId), url: text(item.url, "Work item URL"),
            title: text(item.title, "Title"), repository: text(item.repository, "Repository"), status: text(item.status, "Status") };
    });
    const prs = report.prs.map((raw: unknown): PullRequest => {
        const pr = object(raw, "Observed PR");
        if (!Number.isSafeInteger(pr.number) || Number(pr.number) <= 0 || !["open", "merged", "closed"].includes(String(pr.status)) ||
            !["passing", "pending", "failing", "unknown"].includes(String(pr.checks)) ||
            !Array.isArray(pr.workItemIds) || !pr.workItemIds.every((id) => Number.isSafeInteger(id) && Number(id) > 0)) throw new FactoryError("invalid_monitor", "Observed PR state is invalid.");
        return {
            key: text(pr.key, "PR item key"), repository: text(pr.repository, "PR repository"), number: Number(pr.number),
            url: text(pr.url, "PR URL"), status: pr.status as PullRequest["status"], head: text(pr.head, "PR head"),
            checks: pr.checks as PullRequest["checks"], title: text(pr.title, "PR title"), baseBranch: text(pr.baseBranch, "PR base"),
            workItemIds: pr.workItemIds.map(Number),
        };
    });
    const validation = report.validation.map((raw: unknown): MonitorReport["validation"][number] => {
        const criterion = object(raw, "Criterion result");
        if (!["addressed", "partial", "missing", "unknown"].includes(String(criterion.status))) throw new FactoryError("invalid_monitor", "Criterion result is invalid.");
        return { itemId: text(criterion.itemId, "Criterion item"), criterion: text(criterion.criterion, "Criterion"),
            status: criterion.status as MonitorReport["validation"][number]["status"], evidence: text(criterion.evidence, "Criterion evidence") };
    });
    const observedAt = text(report.observedAt, "Observation timestamp");
    if (!Number.isFinite(Date.parse(observedAt))) throw new FactoryError("invalid_monitor", "Observation timestamp is invalid.");
    const reviews = Array.isArray(report.reviews) ? report.reviews.map((raw: unknown): CodeReviewRoundSummary => {
        const entry = object(raw, "Code review summary");
        const round = Number(entry.round);
        const maxRounds = Number(entry.maxRounds);
        if (!Number.isSafeInteger(round) || round < 1 || !Number.isSafeInteger(maxRounds) || maxRounds < 1 ||
            typeof entry.pass !== "boolean" || !["approved", "changes_requested", "max_rounds_exceeded"].includes(String(entry.status))) {
            throw new FactoryError("invalid_monitor", "Code review summary is invalid.");
        }
        return {
            itemId: text(entry.itemId, "Review item ID"),
            head: text(entry.head, "Reviewed PR head"),
            round, maxRounds, pass: entry.pass,
            status: entry.status as CodeReviewRoundSummary["status"],
            findings: parseCodeReviewFindings(entry.findings),
            suggestedFeedback: entry.suggestedFeedback === null || entry.suggestedFeedback === undefined ? null : text(entry.suggestedFeedback, "Suggested feedback"),
        };
    }) : undefined;
    return {
        observedAt, items, prs, validation,
        ...(reviews ? { reviews } : {}),
        errors: strings(report.errors, "Observation errors"), delivered: report.delivered,
    };
}

export function parseCodeImplementation(value: unknown): CodeImplementationProposal {
    const raw = object(value, "Code implementation");
    const blockingUnknowns = raw.blockingUnknowns === undefined ? [] : strings(raw.blockingUnknowns, "Blocking unknowns");
    const summary = text(raw.summary, "Implementation summary");
    if (!Array.isArray(raw.files) || (!raw.files.length && !blockingUnknowns.length)) {
        throw new FactoryError("invalid_implementation", "Builder must return at least one file change or a blocking unknown.");
    }
    const seen = new Set<string>();
    const files: CodeImplementationFile[] = raw.files.map((entry: unknown) => {
        const file = object(entry, "Implementation file");
        const filePath = text(file.path, "File path").replaceAll("\\", "/");
        if (filePath.startsWith("/") || /^[A-Za-z]:/.test(filePath) ||
            filePath.split("/").some((segment) => !segment || segment === "." || segment === ".." ||
                segment.toLowerCase() === ".git" || /[:\0]/.test(segment) ||
                (process.platform === "win32" && /[. ]$/.test(segment)))) {
            throw new FactoryError("invalid_implementation", `File path must stay within the target repository: ${filePath}.`);
        }
        if (seen.has(filePath)) throw new FactoryError("invalid_implementation", `Duplicate file entry in builder output: ${filePath}.`);
        seen.add(filePath);
        const action = file.action === undefined ? "write" : file.action;
        if (action !== "write" && action !== "delete") {
            throw new FactoryError("invalid_implementation", `Unsupported file action for ${filePath}.`);
        }
        if (typeof file.content !== "string") {
            throw new FactoryError("invalid_implementation", `String content is required for ${filePath}.`);
        }
        return { path: filePath, action, content: file.content };
    });
    const testsAddedOrUpdated = raw.testsAddedOrUpdated === undefined ? [] : strings(raw.testsAddedOrUpdated, "Tests added or updated");
    return { summary, files, testsAddedOrUpdated, blockingUnknowns };
}

export function parseCodeReviewFindings(value: unknown): CodeReviewFinding[] {
    if (!Array.isArray(value)) throw new FactoryError("invalid_code_review", "Review findings must be an array.");
    const ids = new Set<string>();
    return value.map((raw: unknown): CodeReviewFinding => {
        const finding = object(raw, "Code review finding");
        const id = text(finding.id, "Finding ID");
        if (ids.has(id)) throw new FactoryError("invalid_code_review", `Duplicate finding ID: ${id}.`);
        ids.add(id);
        if (!["blocker", "major", "minor"].includes(String(finding.severity))) {
            throw new FactoryError("invalid_code_review", `Invalid finding severity for ${id}.`);
        }
        const category = finding.category === undefined ? "correctness" : String(finding.category);
        if (!CODE_REVIEW_CATEGORIES.includes(category as CodeReviewCategory)) {
            throw new FactoryError("invalid_code_review", `Invalid finding category for ${id}.`);
        }
        return {
            id,
            severity: finding.severity as CodeReviewFinding["severity"],
            category: category as CodeReviewCategory,
            file: text(finding.file, "Finding file"),
            location: text(finding.location, "Finding location"),
            evidence: text(finding.evidence, "Finding evidence"),
            requiredChange: text(finding.requiredChange, "Required change"),
        };
    });
}

export function parseCodeReview(value: unknown, expectedCriteria: string[]): CodeReviewResult {
    const raw = object(value, "Independent code review");
    if (typeof raw.pass !== "boolean") throw new FactoryError("invalid_code_review", "Independent code review must include a boolean pass field.");
    if (!Array.isArray(raw.criteria) || raw.criteria.length !== expectedCriteria.length) {
        throw new FactoryError("invalid_code_review", "Independent code review did not cover every acceptance criterion.");
    }
    const criteria: CodeReviewCriterionResult[] = raw.criteria.map((entry: unknown) => {
        const item = object(entry, "Acceptance-criteria result");
        const criterion = text(item.criterion, "Criterion");
        if (!expectedCriteria.includes(criterion) || !["addressed", "partial", "missing", "unknown"].includes(String(item.status))) {
            throw new FactoryError("invalid_code_review", "Independent code review returned an unknown criterion or status.");
        }
        return {
            criterion,
            status: item.status as CodeReviewCriterionResult["status"],
            evidence: text(item.evidence, "Evidence"),
        };
    });
    if (new Set(criteria.map((entry) => entry.criterion)).size !== expectedCriteria.length) {
        throw new FactoryError("invalid_code_review", "Independent code review duplicated or omitted an acceptance criterion.");
    }
    const findings = parseCodeReviewFindings(raw.findings ?? []);
    const summary = typeof raw.summary === "string" && raw.summary.trim() ? raw.summary.trim()
        : findings.length ? `${findings.length} finding(s) require builder revision.` : "All acceptance criteria and independent review checks passed.";
    return { pass: raw.pass, summary, criteria, findings };
}

export function formatReviewFeedback(item: PlannedItem, round: number, maxRounds: number, review: CodeReviewResult): string {
    const unaddressed = review.criteria.filter((entry) => entry.status !== "addressed");
    return [
        `@copilot Independent code review round ${round}/${maxRounds} for ${item.id} (${item.title}) requested changes:`,
        "",
        review.summary,
        ...(review.findings.length ? [
            "",
            "### Required Code Changes",
            ...review.findings.map((finding) => `- **[${finding.severity.toUpperCase()}] ${finding.id} (${finding.category})** in \`${finding.file}\` (${finding.location}): ${finding.evidence} -> **Fix:** ${finding.requiredChange}`),
        ] : []),
        ...(unaddressed.length ? [
            "",
            "### Unresolved Acceptance Criteria",
            ...unaddressed.map((entry) => `- **${entry.criterion}** (${entry.status}): ${entry.evidence}`),
        ] : []),
    ].join("\n");
}

export const isDesignReadyRecommendation = (recommendation: unknown): boolean =>
    recommendation === "Ready for human review" || recommendation === "GO to Planning";
