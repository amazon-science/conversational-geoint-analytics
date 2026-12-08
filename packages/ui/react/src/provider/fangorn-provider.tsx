/**
 * FangornProvider — the single provider that replaces the 6-deep stack
 * (Theme → QueryClient → Auth → Registry → Rendering → Message).
 *
 * Creates a FangornClient, wires up React Query, and syncs workspace state.
 */

"use client";

import React, { useMemo, useEffect, useRef } from "react";
import { FangornClient } from "@fangorn/core";
import type { FangornConfig } from "@fangorn/core";
import { FangornContext } from "../context";

export interface FangornProviderProps {
    /** Client configuration (baseUrl, auth, defaultWorkspace). */
    config: FangornConfig;

    /**
     * Optional pre-constructed client. When provided, `config` is ignored.
     * Useful for tests or when the client is created externally.
     */
    client?: FangornClient;

    children: React.ReactNode;
}

/**
 * Top-level provider for the Fangorn SDK.
 *
 * Wrap your app (or a subtree) with this to enable all @fangorn/react hooks.
 *
 * ```tsx
 * <FangornProvider config={{ baseUrl: "http://localhost:3000", auth: tokenProvider }}>
 *   <App />
 * </FangornProvider>
 * ```
 */
export function FangornProvider({
    config,
    client: externalClient,
    children,
}: FangornProviderProps) {
    const clientRef = useRef<FangornClient | null>(externalClient ?? null);

    // Create the client once (or use the external one).
    // Config is only read on first render — changes after mount are
    // handled via the workspace sync effect below.
    const client = useMemo(() => {
        if (externalClient) return externalClient;
        if (clientRef.current) return clientRef.current;
        const c = new FangornClient(config);
        clientRef.current = c;
        return c;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [externalClient]);

    // Sync workspace changes from config into the client
    useEffect(() => {
        if (config.defaultWorkspace) {
            client.workspace = config.defaultWorkspace;
        }
    }, [client, config.defaultWorkspace]);

    return (
        <FangornContext.Provider value={client}>
            {children}
        </FangornContext.Provider>
    );
}
