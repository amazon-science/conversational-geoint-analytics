/**
 * FangornClient — the main entry point for the @fangorn/core SDK.
 *
 * Provides direct data access via sub-clients
 * (client.xylem, client.entmoot, client.warden, client.gateway)
 * and a mutable workspace context that scopes all operations.
 *
 * Usage:
 *   const client = new FangornClient({
 *     baseUrl: "http://localhost:3000",
 *     auth: new StaticTokenProvider("my-token"),
 *     defaultWorkspace: "ws-123",
 *   });
 *
 *   const objects = await client.xylem.listWorkspaceObjects();
 *   const chat = await client.entmoot.createChat({ title: "Analysis" });
 *   const servers = await client.gateway.listServers();
 */

import type { FangornConfig } from "./client/http";
import { createServiceClient } from "./client/http";
import { XylemClient } from "./client/xylem";
import { WardenClient } from "./client/warden";
import { EntmootClient } from "./client/entmoot";
import { GatewayClient } from "./client/gateway";
import type { TokenProvider } from "./auth/token-manager";

export class FangornClient {
    /** Xylem — workspace objects, schema, data, documents, upload. */
    readonly xylem: XylemClient;

    /** Warden — workspaces, members, permissions, audit. */
    readonly warden: WardenClient;

    /** Entmoot — chat sessions, streaming, agents, executions. */
    readonly entmoot: EntmootClient;

    /** Gateway — MCP server management, tool discovery, tool invocation. */
    readonly gateway: GatewayClient;

    /** Active workspace ID. Automatically sent as X-Fangorn-Workspace header. */
    workspace: string | null;

    private readonly tokenProvider: TokenProvider;

    constructor(config: FangornConfig) {
        this.workspace = config.defaultWorkspace ?? null;

        // Normalize auth to a TokenProvider
        if ("token" in config.auth) {
            const staticToken = config.auth.token;
            this.tokenProvider = {
                getToken: async () => staticToken,
            };
        } else {
            this.tokenProvider = config.auth;
        }

        const getToken = () => this.tokenProvider.getToken();
        const getWorkspace = () => this.workspace;
        const onAuthExpired = async () => {
            await this.tokenProvider.onExpired?.();
            await config.onAuthExpired?.();
        };

        const apiVersion = config.apiVersion ?? "v1";
        const base = config.baseUrl.replace(/\/$/, "");

        // Service clients — one per backend service
        const xylemHttp = createServiceClient(
            `${base}/xylem/api/${apiVersion}`,
            getToken,
            getWorkspace,
            onAuthExpired,
        );

        const wardenHttp = createServiceClient(
            `${base}/warden/api/${apiVersion}`,
            getToken,
            getWorkspace,
            onAuthExpired,
        );

        const entmootHttp = createServiceClient(
            `${base}/entmoot/api/${apiVersion}`,
            getToken,
            getWorkspace,
            onAuthExpired,
        );

        this.xylem = new XylemClient(xylemHttp);
        this.warden = new WardenClient(wardenHttp);
        this.entmoot = new EntmootClient(entmootHttp);
        this.gateway = new GatewayClient(xylemHttp); // shares xylem base, prefixes /gateway/
    }

}
