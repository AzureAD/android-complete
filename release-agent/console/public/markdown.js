export function escapeHtml(str = '') {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatInline(raw) {
  let text = escapeHtml(raw);

  // Inline code `...`
  const codeSlots = [];
  text = text.replace(/`([^`]+)`/g, (_, code) => {
    const token = `@@INLINECODE_${codeSlots.length}@@`;
    codeSlots.push(`<code class="inline-code">${code}</code>`);
    return token;
  });

  // Markdown links [label](url)
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });

  // Bold & italic
  text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');

  for (let i = 0; i < codeSlots.length; i++) {
    text = text.replace(`@@INLINECODE_${i}@@`, codeSlots[i]);
  }
  return text;
}

/**
 * Lightweight, safe Markdown renderer supporting fenced code blocks, tables,
 * headings, lists, blockquotes, and inline formatting.
 */
export function renderMarkdown(markdown = '') {
  if (!markdown) return '';
  const src = String(markdown).replace(/\r\n/g, '\n');

  const codeBlocks = [];
  const withPlaceholders = src.replace(/```([A-Za-z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    const cleanLang = escapeHtml(lang || 'text');
    const escapedCode = escapeHtml(code.replace(/\n$/, ''));
    codeBlocks.push(
      `<div class="code-block"><div class="code-header"><span>${cleanLang}</span><button type="button" class="copy-code-btn" data-code="${encodeURIComponent(
        code.replace(/\n$/, '')
      )}">Copy</button></div><pre><code>${escapedCode}</code></pre></div>`
    );
    return `\n@@CODEBLOCK_${idx}@@\n`;
  });

  const lines = withPlaceholders.split('\n');
  const html = [];
  let inList = null; // 'ul' | 'ol'
  let tableRows = [];

  const flushList = () => {
    if (inList) {
      html.push(`</${inList}>`);
      inList = null;
    }
  };

  const flushTable = () => {
    if (tableRows.length === 0) return;
    if (tableRows.length >= 2 && /^[\s|:-]+$/.test(tableRows[1].replace(/\|/g, ''))) {
      const parseCells = (row) =>
        row
          .trim()
          .replace(/^\||\|$/g, '')
          .split('|')
          .map((c) => formatInline(c.trim()));
      const headers = parseCells(tableRows[0]);
      const body = tableRows.slice(2).map(parseCells);
      html.push(
        `<div class="table-wrap"><table><thead><tr>${headers
          .map((h) => `<th>${h}</th>`)
          .join('')}</tr></thead><tbody>${body
          .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`)
          .join('')}</tbody></table></div>`
      );
    } else {
      for (const r of tableRows) html.push(`<p>${formatInline(r)}</p>`);
    }
    tableRows = [];
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();

    const blockMatch = trimmed.match(/^@@CODEBLOCK_(\d+)@@$/);
    if (blockMatch) {
      flushList();
      flushTable();
      html.push(codeBlocks[Number(blockMatch[1])]);
      continue;
    }

    if (trimmed.startsWith('|') && trimmed.endsWith('|') && trimmed.length > 2) {
      flushList();
      tableRows.push(trimmed);
      continue;
    } else {
      flushTable();
    }

    if (!trimmed) {
      flushList();
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushList();
      const level = headingMatch[1].length;
      html.push(`<h${level}>${formatInline(headingMatch[2])}</h${level}>`);
      continue;
    }

    if (/^---+$/.test(trimmed)) {
      flushList();
      html.push('<hr />');
      continue;
    }

    const ulMatch = rawLine.match(/^\s*[-*]\s+(.+)$/);
    if (ulMatch) {
      if (inList !== 'ul') {
        flushList();
        inList = 'ul';
        html.push('<ul>');
      }
      html.push(`<li>${formatInline(ulMatch[1])}</li>`);
      continue;
    }

    const olMatch = rawLine.match(/^\s*\d+\.\s+(.+)$/);
    if (olMatch) {
      if (inList !== 'ol') {
        flushList();
        inList = 'ol';
        html.push('<ol>');
      }
      html.push(`<li>${formatInline(olMatch[1])}</li>`);
      continue;
    }

    if (trimmed.startsWith('>')) {
      flushList();
      html.push(`<blockquote>${formatInline(trimmed.replace(/^>\s?/, ''))}</blockquote>`);
      continue;
    }

    flushList();
    html.push(`<p>${formatInline(rawLine)}</p>`);
  }

  flushList();
  flushTable();
  return html.join('\n');
}
