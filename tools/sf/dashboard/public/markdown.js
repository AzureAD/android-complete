// Copyright (c) Microsoft Corporation. All rights reserved.

export function esc(s) {
    return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

export function plural(n, singular, pluralWord) {
    const count = Number(n || 0);
    return `${count} ${count === 1 ? singular : (pluralWord || `${singular}s`)}`;
}

export function formatDuration(ms) {
    const sec = Math.max(0, Number(ms || 0) / 1000);
    if (sec < 1) return `${Math.round(Number(ms || 0))}ms`;
    if (sec < 60) return `${sec.toFixed(1)}s`;
    const mins = Math.floor(sec / 60);
    const rem = Math.round(sec % 60);
    return `${mins}m ${rem}s`;
}

function slugId(text, idx) {
    const base = String(text || "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "")
        .slice(0, 40);
    return `sec-${idx}-${base || "section"}`;
}

function inlineMd(text) {
    return esc(text)
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\*([^*]+)\*/g, "<em>$1</em>")
        .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}

export function renderMarkdownWithToc(md) {
    if (!md || !String(md).trim()) {
        return { html: '<div class="empty-state">Empty document</div>', headings: [] };
    }
    const lines = String(md).split(/\r?\n/);
    const out = [];
    const headings = [];
    let inCode = false;
    let codeBuf = [];
    let listType = null;
    let tableRows = [];

    const closeList = () => { if (listType) { out.push(`</${listType}>`); listType = null; } };
    const flushTable = () => {
        if (tableRows.length === 0) return;
        const header = tableRows[0];
        const body = tableRows.slice(2);
        out.push("<table><thead><tr>" + header.map((c) => `<th>${inlineMd(c)}</th>`).join("") + "</tr></thead>");
        if (body.length > 0) {
            out.push("<tbody>" + body.map((r) => "<tr>" + r.map((c) => `<td>${inlineMd(c)}</td>`).join("") + "</tr>").join("") + "</tbody>");
        }
        out.push("</table>");
        tableRows = [];
    };

    for (const line of lines) {
        if (line.trim().startsWith("```")) {
            closeList(); flushTable();
            if (!inCode) { inCode = true; codeBuf = []; }
            else { out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`); inCode = false; }
            continue;
        }
        if (inCode) { codeBuf.push(line); continue; }
        if (/^\s*<!--[\s\S]*?-->\s*$/.test(line)) continue;

        if (/^\s*\|.+\|\s*$/.test(line)) {
            closeList();
            tableRows.push(line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
            continue;
        }
        flushTable();

        const h = line.match(/^(#{1,4})\s+(.+?)\s*#*$/);
        if (h) {
            closeList();
            const level = h[1].length;
            const title = h[2].trim();
            const id = slugId(title, headings.length);
            if (level === 2 || level === 3) headings.push({ id, level, title });
            out.push(`<h${level} id="${id}">${inlineMd(title)}</h${level}>`);
            continue;
        }
        if (/^\s*>\s?/.test(line)) {
            closeList();
            out.push(`<blockquote>${inlineMd(line.replace(/^\s*>\s?/, ""))}</blockquote>`);
            continue;
        }
        const ul = line.match(/^\s*[-*]\s+(.*)$/);
        if (ul) {
            if (listType !== "ul") { closeList(); out.push("<ul>"); listType = "ul"; }
            out.push(`<li>${inlineMd(ul[1])}</li>`);
            continue;
        }
        const ol = line.match(/^\s*\d+\.\s+(.*)$/);
        if (ol) {
            if (listType !== "ol") { closeList(); out.push("<ol>"); listType = "ol"; }
            out.push(`<li>${inlineMd(ol[1])}</li>`);
            continue;
        }
        closeList();
        if (!line.trim()) continue;
        if (/^-{3,}$/.test(line.trim())) {
            out.push('<hr style="border:0;border-top:1px solid var(--border-subtle);margin:14px 0" />');
            continue;
        }
        out.push(`<p>${inlineMd(line)}</p>`);
    }
    closeList(); flushTable();
    if (inCode) out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
    return { html: out.join("\n"), headings };
}

export function renderMarkdown(md) {
    return renderMarkdownWithToc(md).html;
}

/**
 * Pro-grade unified diff viewer: Files Changed jump-bar + collapsible file cards + line-number gutter.
 */
export function renderUnifiedDiff(patchText) {
    if (!patchText || !patchText.trim()) {
        return '<div class="empty-state">No diff patch captured for this run.</div>';
    }
    const rawFiles = patchText.split(/^diff --git /m).filter((c) => c.trim().length > 0);
    if (rawFiles.length === 0) {
        return `<pre class="prose wide"><code>${esc(patchText)}</code></pre>`;
    }

    let totalAdds = 0;
    let totalDels = 0;
    const parsedFiles = rawFiles.map((chunk, idx) => {
        const lines = chunk.split(/\r?\n/);
        const match = (lines[0] || "").match(/a\/(.+?)\s+b\/(.+)$/);
        const filePath = match ? match[2] : (lines[0] || "file").slice(0, 100);
        const shortName = filePath.split("/").pop() || filePath;
        const anchor = `diff-file-${idx}`;
        let adds = 0;
        let dels = 0;
        let oldLn = 0;
        let newLn = 0;
        const rows = [];

        let inHunk = false;
        for (let i = 1; i < lines.length; i++) {
            const l = lines[i];
            if (l.startsWith("@@")) {
                inHunk = true;
                const hm = l.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
                if (hm) { oldLn = Number(hm[1]); newLn = Number(hm[2]); }
                rows.push(`<tr class="diff-tr-hunk"><td class="diff-ln">…</td><td class="diff-ln">…</td><td>${esc(l)}</td></tr>`);
            } else if (
                !inHunk &&
                (l.startsWith("+++") || l.startsWith("---") || l.startsWith("index ") || l.startsWith("new file") || l.startsWith("deleted file"))
            ) {
                continue;
            } else if (l.startsWith("+")) {
                adds++; totalAdds++;
                rows.push(`<tr class="diff-tr-add"><td class="diff-ln"></td><td class="diff-ln">${newLn++}</td><td>${esc(l)}</td></tr>`);
            } else if (l.startsWith("-")) {
                dels++; totalDels++;
                rows.push(`<tr class="diff-tr-del"><td class="diff-ln">${oldLn++}</td><td class="diff-ln"></td><td>${esc(l)}</td></tr>`);
            } else {
                rows.push(`<tr><td class="diff-ln">${oldLn++}</td><td class="diff-ln">${newLn++}</td><td>${esc(l)}</td></tr>`);
            }
        }
        return { anchor, filePath, shortName, adds, dels, rows };
    });

    const summaryBar = `<div class="diff-summary-bar">
        <span style="font-size:12.5px;font-weight:600">${plural(parsedFiles.length, "file")} changed</span>
        <span class="diff-stats tabular-nums"><span class="plus">+${totalAdds}</span><span class="minus">-${totalDels}</span></span>
    </div>`;

    const chips = `<div class="diff-file-chips">
        ${parsedFiles.map((f) => `<button class="diff-file-chip" data-scroll-id="${f.anchor}" title="${esc(f.filePath)}">
            <span>${esc(f.shortName)}</span>
            <span class="plus" style="color:var(--emerald)">+${f.adds}</span>
            ${f.dels ? `<span class="minus" style="color:var(--coral)">-${f.dels}</span>` : ""}
        </button>`).join("")}
    </div>`;

    const cards = parsedFiles.map((f) => `
        <details class="diff-file-card" id="${f.anchor}" open>
            <summary>
                <span class="diff-path" title="${esc(f.filePath)}">${esc(f.filePath)}</span>
                <span class="diff-stats tabular-nums"><span class="plus">+${f.adds}</span><span class="minus">-${f.dels}</span></span>
            </summary>
            <div class="diff-scroll">
                <table class="diff-table"><tbody>${f.rows.join("")}</tbody></table>
            </div>
        </details>
    `).join("");

    return summaryBar + chips + cards;
}
