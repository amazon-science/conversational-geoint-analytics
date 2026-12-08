/**
 * Unified execution API types — generated from Entmoot Pydantic models.
 *
 * Types are sourced from `generated/entmoot.d.ts` (produced by
 * `make codegen-types`) and re-exported with clean SDK names.
 */

import type { components } from "./generated/entmoot";

// ---------------------------------------------------------------------------
// Enums (re-exported from generated const value maps)
// ---------------------------------------------------------------------------

export { ExecutionType, ExecutionStatus, ExecutionMode } from "./enums";

// ---------------------------------------------------------------------------
// Execution params (discriminated union variants)
// ---------------------------------------------------------------------------

export type AgentExecutionParams =
    components["schemas"]["AgentExecutionParams"];

export type ScriptExecutionParams =
    components["schemas"]["ScriptExecutionParams"];

// ---------------------------------------------------------------------------
// Submission and response types
// ---------------------------------------------------------------------------

export type ExecutionSubmission =
    components["schemas"]["ExecutionSubmission"];

export type ExecutionSubmissionResponse =
    components["schemas"]["ExecutionSubmissionResponse"];

export type ExecutionStateResponse =
    components["schemas"]["ExecutionStateResponse"];

export type CancelResponse = components["schemas"]["CancelResponse"];

/** The browser's reply to an agent's `ui.snapshot()` request. */
export type MapSnapshotSubmission =
    components["schemas"]["MapSnapshotSubmission"];

export type MapSnapshotAccepted = components["schemas"]["MapSnapshotAccepted"];

export type MessageInput = components["schemas"]["MessageInput"];

// ---------------------------------------------------------------------------
// Map state the browser reports to the agent
// ---------------------------------------------------------------------------

/** One layer as the browser draws it. */
export type MapLayerState = components["schemas"]["MapLayerState"];

/** One open map viewport: camera, size, visible bounds, layers in draw order. */
export type MapViewportState = components["schemas"]["MapViewportState"];

/** Every open map viewport, sent with each chat turn as `params.ui_state`. */
export type UIStateSnapshot = components["schemas"]["UIStateSnapshot"];

/** Mid-turn report after the browser applied an execution's UI actions. */
export type UIStateReport = components["schemas"]["UIStateReport"];
