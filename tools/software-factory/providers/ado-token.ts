// Copyright (c) Microsoft Corporation. All rights reserved.

import { FactoryError } from "../core/contracts.ts";
import type { CommandRunner } from "./cli.ts";

export const ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798";
export const ADO_TOKEN_ARGS = [
    "account",
    "get-access-token",
    "--resource",
    ADO_RESOURCE_ID,
    "--query",
    "accessToken",
    "-o",
    "tsv",
] as const;

const MIN_TOKEN_TTL_MS = 4 * 60_000;
const FALLBACK_TOKEN_TTL_MS = 25 * 60_000;
const MAX_TOKEN_TTL_MS = 45 * 60_000;
const EXPIRY_SAFETY_MARGIN_MS = 5 * 60_000;
const DEFAULT_RETRY_DELAY_MS = 1_500;
const MAX_RETRIES = 1;

export interface AdoTokenCacheOptions {
    now?: () => number;
    retryDelayMs?: number;
    sleep?: (ms: number) => Promise<void>;
}

/**
 * Decodes the numeric `exp` claim (epoch milliseconds) from a 3-part JWT, or returns null
 * if the token is opaque or malformed.
 */
export function parseJwtExpiryMs(token: string): number | null {
    const parts = token.split(".");
    if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) return null;
    try {
        const payload = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
        if (payload && typeof payload === "object" && typeof payload.exp === "number" && Number.isFinite(payload.exp)) {
            return payload.exp * 1000;
        }
    } catch {
        // Opaque or non-JSON payload; fall back to default TTL.
    }
    return null;
}

/**
 * Computes the cache expiration timestamp (epoch ms) for an ADO access token:
 * - Valid JWT with future `exp`: `min(expMs - 5m, now + 45m)`, clamped to at least `now + 4m`
 *   without exceeding `expMs`.
 * - Already-expired JWT (`expMs <= now`): `expMs` (not cached).
 * - Opaque/non-JWT token: `now + 25m`.
 */
export function computeAdoTokenExpiryMs(token: string, now: number): number {
    const expMs = parseJwtExpiryMs(token);
    if (expMs === null) return now + FALLBACK_TOKEN_TTL_MS;
    if (expMs <= now) return expMs;
    const bounded = Math.min(expMs - EXPIRY_SAFETY_MARGIN_MS, now + MAX_TOKEN_TTL_MS);
    return Math.min(expMs, Math.max(now + MIN_TOKEN_TTL_MS, bounded));
}

export class AdoAccessTokenCache {
    private readonly runner: CommandRunner;
    private readonly now: () => number;
    private readonly retryDelayMs: number;
    private readonly sleep: (ms: number) => Promise<void>;
    private cache?: { value: string; expiresAt: number };
    private pending?: Promise<string>;

    constructor(runner: CommandRunner, options: AdoTokenCacheOptions = {}) {
        this.runner = runner;
        this.now = options.now ?? (() => Date.now());
        this.retryDelayMs = options.retryDelayMs ?? DEFAULT_RETRY_DELAY_MS;
        this.sleep = options.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    }

    async getToken(): Promise<string> {
        if (this.cache && this.now() < this.cache.expiresAt) return this.cache.value;
        this.pending ??= this.fetchWithRetry()
            .then((value) => {
                this.cache = { value, expiresAt: computeAdoTokenExpiryMs(value, this.now()) };
                return value;
            })
            .finally(() => {
                this.pending = undefined;
            });
        return this.pending;
    }

    invalidate(): void {
        this.cache = undefined;
    }

    private async fetchWithRetry(): Promise<string> {
        let attempt = 0;
        while (true) {
            try {
                return await this.runner.run("az", [...ADO_TOKEN_ARGS]);
            } catch (error) {
                const retryable = error instanceof FactoryError && error.code === "provider_command_failed";
                if (!retryable || attempt >= MAX_RETRIES) throw error;
                attempt += 1;
                if (this.retryDelayMs > 0) await this.sleep(this.retryDelayMs);
            }
        }
    }
}
