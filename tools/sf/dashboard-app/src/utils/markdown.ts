// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

export interface TocHeading {
    id: string;
    level: number;
    title: string;
}

export interface DiffLine {
    kind: "add" | "del" | "ctx" | "hunk" | "meta";
    text: string;
    oldNum?: number;
    newNum?: number;
}

export interface DiffFileBlock {
    path: string;
    additions: number;
    deletions: number;
    lines: DiffLine[];
}

export function escapeHtml(raw: string): string {
    return String(raw ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function slugify(text: string, seen: Map<string, number>): string {
    const base = text
        .toLowerCase()
        .replace(/`[^`]*`/g, (m) => m.slice(1, -1))
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "") || "section";
    const count = seen.get(base) || 0;
    seen.set(base, count + 1);
    return count === 0 ? `md-${base}` : `md-${base}-${count}`;
}

function renderInline(raw: string): string {
    let s = escapeHtml(raw);
    const codeTokens: string[] = [];
    s = s.replace(/`([^`]+)`/g, (_m, inner: string) => {
        const idx = codeTokens.length;
        codeTokens.push(`<code>${inner}</code>`);
        return `\u0000CODE${idx}\u0000`;
    });
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_m, label: string, url: string) =>
        `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`,
    );
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    s = s.replace(/(^|[\s(>])_([^_\n]+)_(?=[\s).,;:!?<]|$)/g, "$1<em>$2</em>");
    s = s.replace(/\u0000CODE(\d+)\u0000/g, (_m, i: string) => codeTokens[Number(i)] || "");
    return s;
}

export function renderMarkdownWithToc(md: string): { html: string; headings: TocHeading[] } {
    const text = String(md || "")
        .replace(/\r\n/g, "\n")
        .replace(/^\s*<!--[\s\S]*?-->\s*$/gm, "");
    const lines = text.split("\n");
    const out: string[] = [];
    const headings: TocHeading[] = [];
    const seenSlugs = new Map<string, number>();

    const CODE_FENCE_OPEN_RE = /^(`{3,})([^\n`]*)$/;
    let i = 0;
    while (i < lines.length) {
        const line = lines[i];

        // Fenced code block (supports 3+ backticks and optional metadata info strings)
        const fence = line.match(CODE_FENCE_OPEN_RE);
        if (fence) {
            const openTicks = fence[1];
            const rawInfo = (fence[2] || "").trim();
            const langMatch = rawInfo.match(/^([a-zA-Z0-9_-]+)/);
            const lang = langMatch ? langMatch[1] : "";
            const closeFenceRe = new RegExp(`^\\\`{${openTicks.length},}\\s*$`);
            const buf: string[] = [];
            i++;
            while (i < lines.length && !closeFenceRe.test(lines[i])) {
                buf.push(lines[i]);
                i++;
            }
            if (i < lines.length) i++;
            out.push(`<pre><code${lang ? ` class="lang-${escapeHtml(lang)}"` : ""}>${escapeHtml(buf.join("\n"))}</code></pre>`);
            continue;
        }

        // Heading
        const heading = line.match(/^(#{1,4})\s+(.+?)\s*#*$/);
        if (heading) {
            const level = heading[1].length;
            const plain = heading[2].replace(/[*_`]/g, "").trim();
            const id = slugify(plain, seenSlugs);
            if (level === 2 || level === 3) {
                headings.push({ id, level, title: plain });
            }
            out.push(`<h${level} id="${id}">${renderInline(heading[2])}</h${level}>`);
            i++;
            continue;
        }

        // Horizontal rule
        if (/^\s*([-*_])\1\1+\s*$/.test(line)) {
            out.push("<hr />");
            i++;
            continue;
        }

        // Table
        if (
            line.includes("|") &&
            i + 1 < lines.length &&
            /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(lines[i + 1])
        ) {
            const splitRow = (row: string) =>
                row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
            const headers = splitRow(line);
            i += 2;
            const rows: string[][] = [];
            while (i < lines.length && lines[i].includes("|") && lines[i].trim().length > 0) {
                rows.push(splitRow(lines[i]));
                i++;
            }
            const thead = `<thead><tr>${headers.map((h) => `<th>${renderInline(h)}</th>`).join("")}</tr></thead>`;
            const tbody = `<tbody>${rows.map((r) => `<tr>${headers.map((_, idx) => `<td>${renderInline(r[idx] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody>`;
            out.push(`<div class="sf-table-wrap"><table>${thead}${tbody}</table></div>`);
            continue;
        }

        // Blockquote
        if (/^\s*>\s?/.test(line)) {
            const buf: string[] = [];
            while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
                buf.push(lines[i].replace(/^\s*>\s?/, ""));
                i++;
            }
            out.push(`<blockquote>${buf.map(renderInline).join("<br />")}</blockquote>`);
            continue;
        }

        // Unordered list
        if (/^\s*[-*+]\s+/.test(line)) {
            const items: string[] = [];
            while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
                items.push(`<li>${renderInline(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
                i++;
            }
            out.push(`<ul>${items.join("")}</ul>`);
            continue;
        }

        // Ordered list
        if (/^\s*\d+\.\s+/.test(line)) {
            const items: string[] = [];
            while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
                items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
                i++;
            }
            out.push(`<ol>${items.join("")}</ol>`);
            continue;
        }

        // Blank line
        if (line.trim() === "") {
            i++;
            continue;
        }

        // Paragraph (uses exact same fence predicate + guaranteed progress guard)
        const pBuf: string[] = [];
        while (
            i < lines.length &&
            lines[i].trim() !== "" &&
            !CODE_FENCE_OPEN_RE.test(lines[i]) &&
            !/^#{1,4}\s/.test(lines[i]) &&
            !/^\s*[-*+]\s+/.test(lines[i]) &&
            !/^\s*\d+\.\s+/.test(lines[i]) &&
            !/^\s*>\s?/.test(lines[i]) &&
            !/^\s*([-*_])\1\1+\s*$/.test(lines[i])
        ) {
            pBuf.push(lines[i]);
            i++;
        }
        if (pBuf.length === 0 && i < lines.length) {
            pBuf.push(lines[i]);
            i++;
        }
        out.push(`<p>${pBuf.map(renderInline).join(" ")}</p>`);
    }

    return { html: out.join("\n"), headings };
}

export function renderMarkdown(md: string): string {
    return renderMarkdownWithToc(md).html;
}

export function parseUnifiedDiff(patch: string): DiffFileBlock[] {
    if (!patch || !patch.trim()) return [];
    const rawLines = patch.replace(/\r\n/g, "\n").split("\n");
    const files: DiffFileBlock[] = [];
    let current: DiffFileBlock | null = null;
    let oldNum = 0;
    let newNum = 0;
    let inHunk = false;

    for (const line of rawLines) {
        const diffStart = line.match(/^diff --git a\/(.+?) b\/(.+)$/);
        if (diffStart) {
            current = { path: diffStart[2], additions: 0, deletions: 0, lines: [] };
            files.push(current);
            inHunk = false;
            continue;
        }
        if (!current) {
            current = { path: "patch", additions: 0, deletions: 0, lines: [] };
            files.push(current);
        }
        if (line.startsWith("@@")) {
            const m = line.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
            if (m) {
                oldNum = Number(m[1]);
                newNum = Number(m[2]);
            }
            inHunk = true;
            current.lines.push({ kind: "hunk", text: line });
        } else if (
            !inHunk &&
            (line.startsWith("+++") ||
                line.startsWith("---") ||
                line.startsWith("index ") ||
                line.startsWith("new file") ||
                line.startsWith("deleted file"))
        ) {
            current.lines.push({ kind: "meta", text: line });
        } else if (line.startsWith("+")) {
            current.additions++;
            current.lines.push({ kind: "add", text: line, newNum: newNum++ });
        } else if (line.startsWith("-")) {
            current.deletions++;
            current.lines.push({ kind: "del", text: line, oldNum: oldNum++ });
        } else {
            current.lines.push({ kind: "ctx", text: line, oldNum: oldNum++, newNum: newNum++ });
        }
    }
    return files;
}
