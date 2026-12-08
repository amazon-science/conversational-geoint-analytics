/**
 * @fangorn/core — Framework-agnostic Fangorn client SDK.
 *
 * This package has zero React dependencies. It provides:
 *  - FangornClient: the main entry point for API access
 *  - Service clients: XylemClient, WardenClient, EntmootClient
 *  - Streaming: SSE async generators for chat/agent streaming
 *  - Types: all domain types (datasets, messages, workspaces, viewports, etc.)
 *  - Auth: pluggable TokenProvider system
 */

// Main client
export { FangornClient } from "./fangorn-client";

// Service clients
export { XylemClient } from "./client/xylem";
export { WardenClient } from "./client/warden";
export { EntmootClient } from "./client/entmoot";
export { GatewayClient } from "./client/gateway";
export {
    createServiceClient,
    ApiError,
    NotFoundError,
    type FangornConfig,
    type ServiceClient,
} from "./client/http";

// Auth
export {
    type TokenProvider,
    StaticTokenProvider,
    CachingTokenProvider,
} from "./auth/token-manager";

// Streaming
export {
    streamSSEGet,
    SSEIdleTimeoutError,
    type StreamEvent,
    type SSEFrame,
    type StreamSSEOptions,
} from "./streaming/sse";

// Utils
export { generateUUID } from "./utils/uuid";

// Types — re-export everything for convenience
export * from "./types/index";
