/**
 * Agent and execution history types (Entmoot).
 *
 * Types sourced from `generated/entmoot.d.ts` where API endpoints exist.
 */

import type { components } from "./generated/entmoot";

// ---------------------------------------------------------------------------
// Agent CRUD (generated)
// ---------------------------------------------------------------------------

export type Agent = components["schemas"]["AgentDefinition"];

export type AgentCreateRequest =
    components["schemas"]["AgentCreateRequest"];

export type AgentUpdateRequest =
    components["schemas"]["AgentUpdateRequest"];

// ---------------------------------------------------------------------------
// Execution history (generated)
// ---------------------------------------------------------------------------

export type ExecutionRecord =
    components["schemas"]["ExecutionRecord"];

export type ExecutionListOptions = {
    status?: string;
    start_time?: string;
    end_time?: string;
    cursor?: string;
    limit?: number;
    /** Filter to a single script's runs (the scripts run-history feed). */
    scriptId?: string;
};
