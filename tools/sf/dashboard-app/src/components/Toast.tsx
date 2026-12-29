// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { CheckCircle2 } from "lucide-react";

export function Toast({ message }: { message: string | null }) {
    if (!message) return null;
    return (
        <div className="pointer-events-none fixed right-5 bottom-5 z-50 flex items-center gap-2 rounded-xl border border-emerald-400/30 bg-[#111725]/95 px-3.5 py-2.5 text-xs font-medium text-slate-100 shadow-[0_12px_36px_rgba(0,0,0,0.65)] backdrop-blur-md">
            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            <span>{message}</span>
        </div>
    );
}
