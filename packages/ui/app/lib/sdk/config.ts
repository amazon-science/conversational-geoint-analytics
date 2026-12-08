"use client";

import type { FangornConfig } from "@fangorn/core";
import { sessionTokenProvider } from "@/lib/auth/session-token";

export function createAppFangornConfig(
    workspaceId?: string,
): FangornConfig {
    // In the browser, use the current origin (Envoy routes everything).
    // In SSR, fall back to localhost.
    const baseUrl =
        typeof window !== "undefined"
            ? window.location.origin
            : "http://localhost:3000";

    return {
        baseUrl,
        // Shared with getHeaders(): one token cache for the whole app.
        auth: sessionTokenProvider,
        defaultWorkspace: workspaceId,
        onAuthExpired: async () => {
            // sessionTokenProvider.onExpired() runs handleSessionExpired.
        },
    };
}

