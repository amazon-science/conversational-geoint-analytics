"use client";

/**
 * NextAuthTokenProvider — bridges the existing Next.js auth flow
 * (session cookie → Warden session exchange → execution token) into
 * the SDK's pluggable TokenProvider interface.
 *
 * Maintains a per-workspace token cache so switching workspaces
 * immediately uses the correct workspace-scoped token. The app shares one
 * instance (`sessionTokenProvider` in lib/auth/session-token) between the
 * SDK and the legacy `getHeaders()` path, so there is one cache.
 */

import type { TokenProvider } from "@fangorn/core";

interface TokenEntry {
    accessToken: string;
    expiresAt: number;
}

/** Retries for a 503 from the session exchange (warden failing closed). */
const SESSION_EXCHANGE_MAX_RETRIES = 2;
const SESSION_EXCHANGE_RETRY_DELAY_MS = 250;

/**
 * Everything a workspace role may do. Warden grants the part the caller's role
 * allows, so a viewer gets a read token and a member a read/write/execute token
 * from the same request; only an owner's token carries `manage` (needed to save
 * workspace skills).
 */
const SESSION_SCOPES = ["user", "read", "write", "execute", "manage"];

const delay = (ms: number) =>
    new Promise<void>((resolve) => setTimeout(resolve, ms));

export class NextAuthTokenProvider implements TokenProvider {
    private cacheMap = new Map<string, TokenEntry>();
    private refreshPromises = new Map<string, Promise<string | null>>();
    private readonly getWorkspace: () => string | null;
    private readonly onSessionExpired?: () => Promise<void> | void;

    constructor(options?: {
        getWorkspace?: () => string | null;
        /** The app's session-expired flow, run after the cache is cleared. */
        onSessionExpired?: () => Promise<void> | void;
    }) {
        this.getWorkspace = options?.getWorkspace ?? (() => null);
        this.onSessionExpired = options?.onSessionExpired;
    }

    /** Drop every cached and in-flight token, for all workspaces. */
    clearCache(): void {
        this.cacheMap.clear();
        this.refreshPromises.clear();
    }

    async getToken(): Promise<string | null> {
        let workspaceId = this.getWorkspace();
        if (!workspaceId) {
            try {
                const mod = await import("@/lib/store/workspace-slice");
                workspaceId = mod.useWorkspaceStore.getState().activeWorkspaceId;
            } catch {
                // Store not available
            }
        }
        workspaceId = workspaceId || "system";

        const now = Date.now();
        const cached = this.cacheMap.get(workspaceId);
        if (cached && cached.expiresAt > now + 5 * 60 * 1000) {
            return cached.accessToken;
        }

        const inflight = this.refreshPromises.get(workspaceId);
        if (inflight) {
            return inflight;
        }

        const promise = this.exchangeToken(workspaceId);
        this.refreshPromises.set(workspaceId, promise);

        try {
            return await promise;
        } finally {
            this.refreshPromises.delete(workspaceId);
        }
    }

    async onExpired(): Promise<void> {
        this.clearCache();
        await this.onSessionExpired?.();
    }

    /**
     * Exchange the session cookie for a workspace token. A 503 means Warden
     * could not reach a dependency and failed closed, so the exchange is
     * retried rather than proceeding without a token.
     */
    private async exchangeToken(workspaceId: string): Promise<string | null> {
        for (let attempt = 0; attempt <= SESSION_EXCHANGE_MAX_RETRIES; attempt++) {
            try {
                const response = await fetch(
                    "/warden/api/v1/token/sessions",
                    {
                        method: "POST",
                        credentials: "include",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ workspace_id: workspaceId, scope: SESSION_SCOPES }),
                    },
                );

                if (response.ok) {
                    const data = await response.json();
                    if (data?.access_token && data?.expires_in) {
                        this.cacheMap.set(workspaceId, {
                            accessToken: data.access_token,
                            expiresAt: Date.now() + data.expires_in * 1000,
                        });
                        return data.access_token;
                    }
                    return null;
                }

                if (response.status === 401) {
                    await this.onExpired();
                    return null;
                }

                if (
                    response.status === 503 &&
                    attempt < SESSION_EXCHANGE_MAX_RETRIES
                ) {
                    await delay(SESSION_EXCHANGE_RETRY_DELAY_MS * (attempt + 1));
                    continue;
                }

                return null;
            } catch (error) {
                console.debug("Token exchange failed:", error);
                return null;
            }
        }

        return null;
    }
}
