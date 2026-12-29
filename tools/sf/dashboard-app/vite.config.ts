// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
    plugins: [react(), tailwindcss()],
    base: "/",
    build: {
        outDir: "dist",
        emptyOutDir: true,
        sourcemap: false,
    },
    server: {
        host: "127.0.0.1",
        port: 5178,
        strictPort: true,
        proxy: {
            "/api": {
                target: "http://127.0.0.1:4318",
                changeOrigin: false,
            },
        },
    },
});
