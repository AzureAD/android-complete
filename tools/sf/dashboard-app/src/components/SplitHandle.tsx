// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { useEffect, useRef, useState } from "react";

/**
 * Smooth vertical drag-resize handle for desktop split panes (Sidebar & Ask Copilot).
 */
export function SplitHandle({
    side,
    onDrag,
}: {
    side: "left" | "right";
    onDrag: (deltaX: number) => void;
}) {
    const [dragging, setDragging] = useState(false);
    const lastXRef = useRef(0);

    useEffect(() => {
        if (!dragging) return;
        const onMove = (e: MouseEvent) => {
            const dx = e.clientX - lastXRef.current;
            lastXRef.current = e.clientX;
            onDrag(side === "left" ? dx : -dx);
        };
        const onUp = () => setDragging(false);
        document.body.style.cursor = "col-resize";
        document.body.style.userSelect = "none";
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
        return () => {
            document.body.style.cursor = "";
            document.body.style.userSelect = "";
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
        };
    }, [dragging, onDrag, side]);

    return (
        <div
            role="separator"
            aria-orientation="vertical"
            onMouseDown={(e) => {
                e.preventDefault();
                lastXRef.current = e.clientX;
                setDragging(true);
            }}
            className={`group relative z-20 w-[5px] shrink-0 cursor-col-resize transition-colors ${
                dragging ? "bg-indigo-400/50" : "bg-transparent hover:bg-indigo-400/30"
            }`}
            title="Drag to resize panel"
        />
    );
}
