/**
 * Gateway types — MCP server management, tool discovery, and invocation.
 *
 * Response shapes that exist verbatim in Xylem's OpenAPI schema are derived
 * from `generated/xylem.d.ts` (`make codegen-types`) rather than restated here.
 */

import type { components } from "./generated/xylem";

// ---------------------------------------------------------------------------
// Enums (re-exported from generated const value maps)
// ---------------------------------------------------------------------------

import type { HealthStatus, TransportType } from "./enums";
export { HealthStatus, TransportType } from "./enums";

// ---------------------------------------------------------------------------
// Server registration
// ---------------------------------------------------------------------------

/**
 * A server as returned by GET /gateway/servers and GET /gateway/servers/{id}.
 *
 * Mirrors Xylem's `ServerContractResponse`. This is the *contract* facet: what
 * a server offers. Operational detail — endpoint, metadata, heartbeat
 * configuration — is deliberately not here; it is on
 * `GET /gateway/servers/{id}/operations`, behind platform admin. See PDR-002.
 *
 * The fields are absent from the payload rather than null, so do not reach for
 * them optimistically: a UI that renders `server.endpoint` gets `undefined` for
 * every caller, including an admin.
 */
export interface ServerContract {
    id: string;
    name: string;
    transport: TransportType;
    /** null means the server is globally visible rather than in a tool group. */
    tool_group?: string | null;
    health_status: HealthStatus;
    last_seen?: string | null;
    /**
     * Tools the *caller* can reach — workspace-scoped for a member, every scope
     * for a platform admin, withheld tools excluded for either. Two callers
     * legitimately see different numbers for the same server.
     */
    tool_count: number;
}

/**
 * A server's operational detail — GET /gateway/servers/{id}/operations.
 *
 * Platform-admin only. Mirrors Xylem's `ServerOperationsResponse`.
 */
export interface ServerOperations {
    id: string;
    endpoint: string;
    transport: TransportType;
    heartbeat_enabled: boolean;
    heartbeat_interval_seconds: number;
    consecutive_failures: number;
    registered_at?: string | null;
    metadata?: Record<string, unknown>;
    /**
     * The Helm chart owns this registration, not the API.
     *
     * `register-servers.sh` upserts every declared server on each deploy and
     * prunes rows it does not declare, so unregistering one here is undone by
     * the next deploy. Offer no destructive affordance when this is true.
     */
    declaratively_managed?: boolean;
    /** Every tool, including withheld and other workspaces' — the true total. */
    total_tool_count: number;
}

/**
 * @deprecated Use `ServerContract` for reads and `ServerOperations` for
 * operational detail. Retained because `POST /gateway/servers` still answers
 * with the full record to the admin who created it.
 */
export interface ServerRegistration {
    id: string;
    name: string;
    endpoint: string;
    transport: TransportType;
    tool_group?: string | null;
    heartbeat_enabled: boolean;
    heartbeat_interval_seconds: number;
    health_status: HealthStatus;
    consecutive_failures: number;
    registered_at?: string | null;
    last_seen?: string | null;
    metadata?: Record<string, unknown>;
}

/** A curated override on one tool, as returned to an operator. */
export interface ToolOverride {
    hidden: boolean;
    title?: string | null;
    description?: string | null;
    input_schema?: Record<string, unknown> | null;
    capabilities?: string[] | null;
    updated_by?: string | null;
    updated_at?: string | null;
}

/**
 * One entry on the tool facet.
 *
 * `definition` is always the *effective* tool — what an agent is shown.
 * `override` and `introspected` are populated only for a platform admin, who
 * needs to see what changed in order to change it back.
 */
export interface ServerTool {
    definition: McpTool;
    override?: ToolOverride | null;
    introspected?: McpTool | null;
    /**
     * Whether *this* caller may curate *this* tool.
     *
     * Curation is platform-admin only, whatever the tool's workspace stamp, and
     * this reports the same predicate the write routes are gated on. Do not
     * recompute it — a client that guessed would eventually either hide an
     * action the caller may take or advertise one that 403s.
     */
    curatable_by_me: boolean;
}

/** GET /gateway/servers/{id}/tools. */
export interface ServerToolsResult {
    server_id: string;
    tools: ServerTool[];
    tool_count: number;
    /**
     * Tools withheld by an operator. Reported rather than silently omitted: a
     * shorter list with no explanation makes an agent's refusal to use a tool
     * impossible to diagnose.
     */
    hidden_count: number;
}

/** Body for PUT /gateway/servers/{id}/tools/{tool}/override. */
export interface ToolOverrideRequest {
    hidden?: boolean;
    /** null/omitted keeps what the server advertises; "" blanks it on purpose. */
    title?: string | null;
    description?: string | null;
    input_schema?: Record<string, unknown> | null;
    capabilities?: string[] | null;
}

export interface ServerCreateRequest {
    id: string;
    name: string;
    endpoint: string;
    transport: TransportType;
    tool_group?: string | null;
    heartbeat_enabled?: boolean;
    heartbeat_interval_seconds?: number;
    metadata?: Record<string, unknown>;
    /** Connect and call list_tools during registration. Defaults to true. */
    introspect?: boolean;
}

export interface ServerRefreshResult {
    server_id: string;
    tools: McpTool[];
    tool_count: number;
}

export interface ServerHealthResult {
    server_id: string;
    status: HealthStatus;
    last_seen?: string | null;
    consecutive_failures: number;
}

// ---------------------------------------------------------------------------
// Tools
// ---------------------------------------------------------------------------

export interface McpTool {
    name: string;
    /** Display name; null when the server advertises none. */
    title?: string | null;
    description: string;
    server_id: string;
    input_schema?: Record<string, unknown>;
    capabilities?: string[];
    annotations?: Record<string, unknown>;
}

/**
 * The trimmed server projection returned alongside discovery results.
 *
 * Mirrors Xylem's `DiscoveryServerResponse` — deliberately narrower than
 * `ServerRegistration`: the discovery path omits operational fields
 * (heartbeat, failure counts, metadata).
 */
export interface DiscoveryServer {
    id: string;
    name: string;
    endpoint: string;
    transport: TransportType;
    tool_group?: string | null;
    health_status: HealthStatus;
}

export interface ToolSearchResult {
    tool: McpTool;
    server: DiscoveryServer;
    relevance_score?: number;
}

export interface ToolSearchOptions {
    query?: string;
    limit?: number;
    server_id?: string;
    tool_group?: string;
    capabilities?: string[];
}

/**
 * GET /gateway/tools/audit/unscoped — tools with no workspace scope.
 *
 * Derived from Xylem's `UnscopedToolsAuditResponse`. `Required` because
 * openapi-typescript marks server-defaulted fields optional: `by_server` has a
 * Pydantic default, but the route always populates it, and callers enumerate it
 * directly.
 */
export type UnscopedToolsAudit = Required<
    components["schemas"]["UnscopedToolsAuditResponse"]
>;

// ---------------------------------------------------------------------------
// Tool invocation
// ---------------------------------------------------------------------------

export interface ToolContent {
    type: "text" | "image" | "resource";
    text?: string;
    data?: string;
    mimeType?: string;
    uri?: string;
}

export interface ArtifactReference {
    dataset_id: string;
    name: string;
    format: string;
}

export interface ToolInvocationResult {
    content: ToolContent[];
    is_error: boolean;
    datastore_ref?: string;
    persisted: boolean;
    artifact?: ArtifactReference;
}

export interface ToolProgressEvent {
    type: "progress";
    progress: number;
    message?: string;
    total?: number;
    completed?: number;
}

export interface ToolInvokeOptions {
    signal?: AbortSignal;
    persist?: boolean;
}

// ---------------------------------------------------------------------------
// Health
// ---------------------------------------------------------------------------

export interface GatewayHealthResponse {
    status: HealthStatus;
    servers: Record<string, HealthStatus>;
}

/** GET /gateway/health — live probe of every registered server. */
export interface AllServersHealthResult {
    servers: Record<string, HealthStatus>;
    healthy_count: number;
    total_count: number;
}
