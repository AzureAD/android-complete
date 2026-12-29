// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { useMemo } from "react";
import { renderMarkdownWithToc } from "../utils/markdown";

export function MarkdownView({
    markdown,
    withToc = false,
    className = "",
}: {
    markdown: string;
    withToc?: boolean;
    className?: string;
}) {
    const { html, headings } = useMemo(() => renderMarkdownWithToc(markdown), [markdown]);

    const scrollToHeading = (id: string) => {
        document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    if (withToc && headings.length > 0) {
        return (
            <div className="grid grid-cols-1 gap-5 xl:grid-cols-[210px_minmax(0,1fr)]">
                <nav
                    aria-label="Document sections"
                    className="hidden xl:flex xl:sticky xl:top-4 xl:max-h-[calc(100vh-180px)] xl:flex-col xl:gap-0.5 xl:overflow-y-auto xl:pr-2"
                >
                    <div className="px-2 pb-2 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-slate-500">
                        On this page
                    </div>
                    {headings.map((h) => (
                        <button
                            key={h.id}
                            type="button"
                            onClick={() => scrollToHeading(h.id)}
                            className={`rounded-md px-2 py-1 text-left text-xs text-slate-400 transition hover:bg-white/[0.04] hover:text-slate-100 cursor-pointer ${
                                h.level === 3 ? "pl-4 text-[11.5px] text-slate-500" : ""
                            }`}
                        >
                            <span className="line-clamp-2">{h.title}</span>
                        </button>
                    ))}
                </nav>
                <div className={`sf-card rounded-xl p-6 ${className}`}>
                    <div className="sf-prose" dangerouslySetInnerHTML={{ __html: html }} />
                </div>
            </div>
        );
    }

    return (
        <div className={`sf-prose ${className}`} dangerouslySetInnerHTML={{ __html: html }} />
    );
}
