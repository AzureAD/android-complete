// Copyright (c) Microsoft Corporation. All rights reserved.

import { exactKeys, FactoryError, object, text, type Requirement } from "./contracts.ts";
import { isDesignReadyRecommendation, jsonValue, parsePlan, strings, type Artifact, type Configuration, type Json, type Plan } from "./lifecycle-contracts.ts";

/**
 * Flight-retirement route.
 *
 * A short, human-approved retirement note replaces the full design and plan phases for a mechanical
 * flight removal: the currently enabled behavior becomes permanent and only the flag and its dead
 * OFF-only code are deleted. Anything beyond that must use the standard design/plan route.
 */
export const RETIREMENT_ITEM_ID = "FLIGHT-RETIREMENT";

export const RETIREMENT_AUTHORIZES = "Approving this note authorizes only its recorded scope as the implementation specification for a mechanical flight removal. " +
    "Remote work items, coding, and PR creation need the separate backlog and dispatch approvals. " +
    "It does not authorize merging, releasing, production configuration changes, approval of any other feature, or deleting a retained fallback.";

const EXCEPTION_KEYS = ["apiIpcContractChange", "behaviorChangeBeyondSwitch", "addsReplacementSwitch", "removesIndependentFallback", "unresolvedDecisions"] as const;
const NOTE_KEYS = ["flights", "repository", "callSites", "permanentBehavior", "deletionBoundaries", "retainedFallbacks", "exposureUncertainty", "focusedTests",
    "proposedReviewer", "rollbackConfiguration", "exceptions", "files", "historicalEnableEvidence", "authorshipContext"];

/** A repository that reads the flight. Its removal is done before the definition is removed. */
export interface RetirementCallSite {
    repository: string;
    deletionBoundaries: string[];
    files: string[];
    focusedTests: string[];
}

export interface RetirementNote {
    flights: string[];
    /** The repository that holds the flight definition. It is always retired last. */
    repository: string;
    /** Other repositories that read the flight. Omitted for a single-repository removal. */
    callSites?: RetirementCallSite[];
    permanentBehavior: string;
    deletionBoundaries: string[];
    retainedFallbacks: string[];
    exposureUncertainty: string;
    focusedTests: string[];
    proposedReviewer: { name: string; assignment: "proposed" };
    rollbackConfiguration: string;
    exceptions: {
        apiIpcContractChange: boolean; behaviorChangeBeyondSwitch: boolean; addsReplacementSwitch: boolean;
        removesIndependentFallback: boolean; unresolvedDecisions: string[];
    };
    files: string[];
    /** Recorded for the reviewer only. Never verified here and never a gate. */
    historicalEnableEvidence: { status: "unverified"; detail: string } | { status: "not_provided" };
    authorshipContext: { status: "unverified"; detail: string } | { status: "not_provided" };
}

function flag(value: unknown, name: string): boolean {
    if (typeof value !== "boolean") throw new FactoryError("invalid_retirement_note", `${name} must be explicitly true or false.`);
    return value;
}

function unverified(value: unknown, name: string): RetirementNote["historicalEnableEvidence"] {
    if (value === undefined || value === null || value === "") return { status: "not_provided" };
    // A saved note is parsed again from its stored form; never upgrade the recorded status.
    if (typeof value === "object" && !Array.isArray(value)) {
        const record = object(value, name);
        exactKeys(record, ["status", "detail"], name);
        if (record.status === "not_provided" && record.detail === undefined) return { status: "not_provided" };
        if (record.status === "unverified") return { status: "unverified", detail: text(record.detail, name) };
        throw new FactoryError("invalid_retirement_note", `${name} can only be recorded as unverified or not provided.`);
    }
    return { status: "unverified", detail: text(value, name) };
}

function reviewer(value: unknown): RetirementNote["proposedReviewer"] {
    if (typeof value === "object" && value !== null && !Array.isArray(value)) {
        const record = object(value, "Proposed reviewer");
        exactKeys(record, ["name", "assignment"], "Proposed reviewer");
        if (record.assignment !== "proposed") throw new FactoryError("invalid_retirement_note", "A reviewer can only be recorded as proposed, never as an accepted assignment.");
        return { name: text(record.name, "Proposed reviewer"), assignment: "proposed" };
    }
    return { name: text(value, "Proposed reviewer"), assignment: "proposed" };
}

/** Reasons the removal is not mechanical. An empty list means the note may use the retirement route. */
export function retirementExceptions(note: RetirementNote): string[] {
    const reasons: string[] = [];
    if (note.exceptions.apiIpcContractChange) reasons.push("It changes an API or IPC contract.");
    if (note.exceptions.behaviorChangeBeyondSwitch) reasons.push("It changes behavior beyond removing the switch.");
    if (note.exceptions.addsReplacementSwitch) reasons.push("It adds a replacement flight or kill switch.");
    if (note.exceptions.removesIndependentFallback) reasons.push("It removes an independent capability, error, security, or lifecycle fallback.");
    for (const decision of note.exceptions.unresolvedDecisions) reasons.push(`Unresolved material decision: ${decision}`);
    return reasons;
}

export function assertMechanical(note: RetirementNote): void {
    const reasons = retirementExceptions(note);
    if (reasons.length) {
        throw new FactoryError("full_design_required",
            `This is not a mechanical flight removal; use the standard design and plan route.\n${reasons.join("\n")}`, 409);
    }
}

/**
 * A design run that stopped at an evidence gate authored no design and is not review-ready. It is retained
 * history, not a design, so it does not keep a feature off the retirement route. Anything that authored a
 * design (even a not-ready one) or explicitly reports readiness is conservatively treated as a design.
 */
export function isEvidenceOnlyDesignAttempt(artifact: Pick<Artifact, "kind" | "content">): boolean {
    if (artifact.kind !== "design" || artifact.content === null || typeof artifact.content !== "object" || Array.isArray(artifact.content)) return false;
    const packet = artifact.content;
    return packet.design === null && packet.reviewReady !== true && packet.planningReady !== true && !isDesignReadyRecommendation(packet.recommendation);
}

function parseCallSites(value: unknown, definitionRepository: string, config: Configuration): RetirementCallSite[] {
    if (!Array.isArray(value) || !value.length) throw new FactoryError("invalid_retirement_note", "callSites must be a non-empty list when provided.");
    const sites = value.map((entry, index): RetirementCallSite => {
        const raw = object(entry, `Call site ${index + 1}`);
        exactKeys(raw, ["repository", "deletionBoundaries", "files", "focusedTests"], `Call site ${index + 1}`);
        const repository = text(raw.repository, "Call-site repository key");
        if (!Object.hasOwn(config.repositories, repository)) throw new FactoryError("invalid_retirement_note", `Unknown repository: ${repository}.`);
        return {
            repository, deletionBoundaries: strings(raw.deletionBoundaries, "Call-site deletion boundaries", true),
            files: raw.files === undefined ? [] : strings(raw.files, "Call-site expected files"),
            focusedTests: strings(raw.focusedTests, "Call-site focused tests", true),
        };
    });
    const repositories = sites.map((site) => site.repository);
    if (new Set(repositories).size !== repositories.length || repositories.includes(definitionRepository)) {
        throw new FactoryError("invalid_retirement_note", "Each call-site repository must be unique and different from the definition repository.");
    }
    return sites;
}

export function parseRetirementNote(value: unknown, config: Configuration): RetirementNote {
    const raw = object(value, "Retirement note");
    exactKeys(raw, NOTE_KEYS, "Retirement note");
    const repository = text(raw.repository, "Repository key");
    if (!Object.hasOwn(config.repositories, repository)) throw new FactoryError("invalid_retirement_note", `Unknown repository: ${repository}.`);
    const rawExceptions = object(raw.exceptions, "Retirement exceptions");
    exactKeys(rawExceptions, [...EXCEPTION_KEYS], "Retirement exceptions");
    const exceptions = {
        apiIpcContractChange: flag(rawExceptions.apiIpcContractChange, "apiIpcContractChange"),
        behaviorChangeBeyondSwitch: flag(rawExceptions.behaviorChangeBeyondSwitch, "behaviorChangeBeyondSwitch"),
        addsReplacementSwitch: flag(rawExceptions.addsReplacementSwitch, "addsReplacementSwitch"),
        removesIndependentFallback: flag(rawExceptions.removesIndependentFallback, "removesIndependentFallback"),
        unresolvedDecisions: strings(rawExceptions.unresolvedDecisions, "unresolvedDecisions"),
    };
    const flights = strings(raw.flights, "Flights", true);
    if (new Set(flights).size !== flights.length) throw new FactoryError("invalid_retirement_note", "Flights must be unique.");
    const callSites = raw.callSites === undefined ? undefined : parseCallSites(raw.callSites, repository, config);
    return {
        flights, repository,
        ...(callSites ? { callSites } : {}),
        permanentBehavior: text(raw.permanentBehavior, "Behavior becoming permanent"),
        deletionBoundaries: strings(raw.deletionBoundaries, "Deletion boundaries", true),
        retainedFallbacks: strings(raw.retainedFallbacks, "Retained fallbacks and contracts", true),
        exposureUncertainty: text(raw.exposureUncertainty, "Known exposure uncertainty"),
        focusedTests: strings(raw.focusedTests, "Focused tests", true),
        proposedReviewer: reviewer(raw.proposedReviewer),
        rollbackConfiguration: text(raw.rollbackConfiguration, "Rollback and older-binary configuration retention"),
        exceptions,
        files: raw.files === undefined ? [] : strings(raw.files, "Expected files"),
        historicalEnableEvidence: unverified(raw.historicalEnableEvidence, "Historical enable evidence"),
        authorshipContext: unverified(raw.authorshipContext, "Authorship context"),
    };
}

/**
 * Derives the single execution item from the approved note so the existing backlog, dispatch, coding,
 * and independent-review machinery runs unchanged. The result is validated like any other plan.
 */
export function deriveRetirementPlan(note: RetirementNote, config: Configuration, requirements: Requirement[]): Plan {
    const flights = note.flights.join(", ");
    const list = (title: string, entries: string[]) => `${title}:\n${entries.map((entry) => `- ${entry}`).join("\n")}`;
    const common = (boundaries: string[], definitionNote: string) => [
        `Mechanical flight retirement of ${flights}. Remove only the flight definition(s), their checks, and the code that runs only when they are OFF. Do not change any other behavior.`,
        ...(definitionNote ? [definitionNote] : []),
        `Behavior that becomes permanent: ${note.permanentBehavior}`,
        list("Delete exactly", boundaries),
        list("Retain unchanged", note.retainedFallbacks),
        `Do not add a replacement flight, kill switch, or configuration toggle. Do not change any API or IPC contract.`,
        `Rollback and older-binary configuration retention: ${note.rollbackConfiguration}`,
        `Known exposure uncertainty: ${note.exposureUncertainty}`,
    ].join("\n\n");
    const criteria = [
        ...requirements.map((entry) => entry.text),
        `${flights} and the code reachable only when it is OFF are removed exactly within the approved deletion boundaries.`,
        "Every retained fallback and contract listed in the approved retirement note is unchanged.",
        "No replacement flight, kill switch, or API/IPC contract change is introduced.",
    ];
    // Call-site items only remove their own repository's readers; the definition outcome is verified by the last item.
    const callSiteCriteria = [
        `Every read of ${flights} in this repository and the code reachable only when it is OFF are removed exactly within the approved deletion boundaries; the flight definition is untouched.`,
        criteria[criteria.length - 2]!,
        criteria[criteria.length - 1]!,
    ];
    const requirementIds = requirements.map((entry) => entry.id);
    const callSites = note.callSites ?? [];
    const callSiteIds = callSites.map((site) => `${RETIREMENT_ITEM_ID}-${site.repository}`);
    const title = `Retire flight${note.flights.length > 1 ? "s" : ""}: ${flights}`;
    // Call-site repositories are independent of each other and always precede the definition.
    const items = [
        ...callSites.map((site, index) => ({
            id: callSiteIds[index]!, title: `${title} (call sites in ${site.repository})`, repository: site.repository,
            description: common(site.deletionBoundaries, `This is a call-site removal. Leave the flight definition in ${note.repository} untouched; it is removed by a later item once every call site is gone.`),
            requirementIds, acceptanceCriteria: callSiteCriteria, dependsOn: [], files: site.files, tests: site.focusedTests,
        })),
        {
            id: RETIREMENT_ITEM_ID, title: callSites.length ? `${title} (definition in ${note.repository})` : title,
            repository: note.repository,
            description: common(note.deletionBoundaries, callSites.length
                ? `This is the definition removal. It runs only after the call sites in ${callSites.map((site) => site.repository).join(", ")} are removed.` : ""),
            requirementIds, acceptanceCriteria: criteria, dependsOn: callSiteIds, files: note.files, tests: note.focusedTests,
        },
    ];
    return parsePlan({
        summary: `Mechanical retirement of ${flights} in ${[...callSites.map((site) => site.repository), note.repository].join(", ")}.`,
        items,
        blockingUnknowns: [],
    }, config, requirementIds);
}

/** Facts the human approver sees. Unknowns stay visible and are never inferred safe. */
export function retirementReview(note: RetirementNote): Json {
    return {
        flights: note.flights, repository: note.repository, ...(note.callSites ? { callSites: jsonValue(note.callSites) } : {}),
        permanentBehavior: note.permanentBehavior,
        deletionBoundaries: note.deletionBoundaries, retainedFallbacks: note.retainedFallbacks,
        exposureUncertainty: note.exposureUncertainty, focusedTests: note.focusedTests,
        proposedReviewer: note.proposedReviewer, rollbackConfiguration: note.rollbackConfiguration,
        historicalEnableEvidence: note.historicalEnableEvidence, authorshipContext: note.authorshipContext,
    };
}
