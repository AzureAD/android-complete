// Copyright (c) Microsoft Corporation. All rights reserved.

import { esc, formatDuration, renderMarkdown } from "./markdown.js";

function suggestedPromptsFor(pinned, contextHint) {
    if (pinned) {
        switch (pinned.kind) {
            case "design-section":
                return [
                    `Why was this design approach chosen for "${pinned.title}", and what tradeoffs exist?`,
                    `Check edge cases, flight-OFF isolation, and backward compatibility in "${pinned.title}".`,
                    "Which exact Android Auth source files and classes back up these design claims?",
                ];
            case "review-finding":
                return [
                    "Verify this review finding against the actual repository source code.",
                    "What would happen in production if this finding were left unaddressed?",
                ];
            case "pbi":
                return [
                    `Audit the scope, files, and acceptance criteria of "${pinned.title}" for missing edge cases.`,
                    `Why is "${pinned.title}" ordered in this wave relative to the other PBIs?`,
                ];
            case "implementation":
                return [
                    "Walk through the key code changes and unit tests in this run's diff.",
                    "Audit this diff for concurrency, nullability, Logger PII, and default-off flight isolation.",
                ];
            case "pr":
                return [
                    "Summarize what is blocking this PR and what I should verify before merging.",
                    "Draft a concise response to the open review feedback.",
                ];
        }
    }
    if (contextHint === "feature") {
        return [
            "Summarize the current status of this feature and what is the highest-risk item next.",
            "Are any child PBIs over-sliced or missing cross-repo dependencies?",
        ];
    }
    return [
        "Summarize the key decisions, risks, and verification status of this run.",
        "Check if any Android Auth invariants (flights, OTel attributes, JaCoCo, ABI) could be at risk.",
    ];
}

export function renderQaDrawer(qaState) {
    const { open, scopeKey, scopeLabel, pinned, entries, loading, error, contextHint } = qaState;
    const isRunning = entries.some((e) => e.status === "running");
    const suggestions = suggestedPromptsFor(pinned, contextHint);

    const pinnedHtml = pinned
        ? `<div class="qa-pinned">
            <div style="min-width:0">
                <div class="eyebrow" style="color:var(--violet)">PINNED · ${esc(pinned.kind.toUpperCase())}</div>
                <div style="font-weight:600;margin-top:2px;overflow-wrap:anywhere">${esc(pinned.title)}</div>
                ${pinned.subtitle ? `<div class="muted" style="font-size:11.5px">${esc(pinned.subtitle)}</div>` : ""}
            </div>
            <button class="btn btn-ghost btn-icon" style="width:24px;height:24px" data-qa-unpin title="Clear pinned context">✕</button>
        </div>`
        : "";

    const suggestButtons = `<div class="qa-suggest-list">
        ${suggestions.map((s) => `<button class="qa-suggest-btn" data-qa-suggest="${esc(s)}" ${isRunning ? "disabled" : ""}>${esc(s)}</button>`).join("")}
    </div>`;

    let threadHtml = "";
    if (loading && entries.length === 0) {
        threadHtml = '<div class="empty-state">Loading Q&A history...</div>';
    } else if (entries.length === 0) {
        threadHtml = `<div class="qa-welcome">
            <h4>Read-only codebase &amp; artifact Q&amp;A</h4>
            <p>Inspects saved Markdown artifacts and your local Android Auth repo checkouts via read-only <code>view/grep/glob</code>. Never edits files or mutates ADO/GitHub.</p>
            ${suggestButtons}
        </div>`;
    } else {
        threadHtml = entries.map((e) => {
            const ansBody = e.status === "running"
                ? '<div class="muted"><span class="dot blue" style="margin-right:8px"></span>Inspecting artifacts and repository source...</div>'
                : e.status === "failed"
                    ? `<div style="color:var(--coral)"><strong>Error:</strong> ${esc(e.error || "Q&A failed")}</div>`
                    : `<div class="prose wide">${renderMarkdown(e.answer || "")}</div>`;
            const elapsed = e.elapsedMs ? formatDuration(e.elapsedMs) : "";
            return `
                <div class="qa-msg-q">
                    ${e.contextTitle ? `<div style="font-size:10.5px;color:var(--violet);margin-bottom:3px">Pinned: ${esc(e.contextTitle)}</div>` : ""}
                    ${esc(e.question)}
                </div>
                <div class="qa-msg-a">
                    ${ansBody}
                    <div class="qa-msg-foot">
                        <span>${e.status === "completed" ? `Read-only Copilot${elapsed ? ` · ${elapsed}` : ""}` : esc(e.status)}</span>
                        ${e.answer ? `<button class="btn btn-ghost btn-xs" data-copy-qa="${esc(e.id)}">Copy</button>` : ""}
                    </div>
                </div>`;
        }).join("") + (pinned ? `<div style="margin-top:4px">${suggestButtons}</div>` : "");
    }

    const drawerEl = document.getElementById("qa-drawer");
    // Capture unsent composer draft, focus, and caret selection before rerendering so SSE updates never wipe user typing.
    const prevInput = document.getElementById("qa-input");
    const wasFocused = Boolean(prevInput && document.activeElement === prevInput);
    const prevSelStart = wasFocused ? prevInput.selectionStart : null;
    const prevSelEnd = wasFocused ? prevInput.selectionEnd : null;
    if (prevInput) {
        qaState.draft = prevInput.value;
    }
    const draftValue = typeof qaState.draft === "string" ? qaState.draft : "";

    drawerEl.classList.toggle("open", open);
    drawerEl.setAttribute("aria-hidden", open ? "false" : "true");
    document.getElementById("app").classList.toggle("qa-open", open);
    document.getElementById("qa-open-btn").classList.toggle("active", open);

    drawerEl.innerHTML = `
        <div class="qa-head">
            <div class="qa-head-title">
                <span class="qa-sparkle" aria-hidden="true">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3L12 3Z"/></svg>
                </span>
                <div>
                    <h3>Ask Copilot</h3>
                    <div class="muted" style="font-size:11px">${esc(scopeLabel || scopeKey)}</div>
                </div>
            </div>
            <div class="badge-row">
                ${entries.length > 0 ? '<button class="btn btn-ghost btn-xs" data-qa-reset>Clear</button>' : ""}
                <button class="btn btn-ghost btn-icon" data-qa-close title="Close sidebar">✕</button>
            </div>
        </div>
        ${pinnedHtml}
        <div class="qa-thread" id="qa-thread-body">
            ${error ? `<div class="callout red">${esc(error)}</div>` : ""}
            ${threadHtml}
        </div>
        <form class="qa-composer" id="qa-form">
            <textarea id="qa-input" placeholder="Ask about design tradeoffs, code diffs, review findings, or repo source..." ${isRunning ? "disabled" : ""}></textarea>
            <div class="qa-composer-row">
                <span class="muted" style="font-size:11px">Read-only · Ctrl+Enter to send</span>
                <button type="submit" class="btn btn-primary btn-sm" ${isRunning ? "disabled" : ""}>${isRunning ? "Thinking..." : "Ask"}</button>
            </div>
        </form>
    `;

    const nextInput = document.getElementById("qa-input");
    if (nextInput) {
        nextInput.value = draftValue;
        nextInput.addEventListener("input", () => {
            qaState.draft = nextInput.value;
        });
        if (wasFocused && !nextInput.disabled) {
            nextInput.focus();
            if (typeof prevSelStart === "number" && typeof prevSelEnd === "number") {
                nextInput.setSelectionRange(prevSelStart, prevSelEnd);
            }
        }
    }

    const threadBody = document.getElementById("qa-thread-body");
    if (threadBody && entries.length > 0) threadBody.scrollTop = threadBody.scrollHeight;
}
