/**
 * Streaming event types for Fangorn SSE channels.
 *
 * The event-type taxonomy is OpenAPI-bound: StreamingEventType and
 * ContentSegmentingEventType are generated from entmoot's spec (source of
 * truth: src/heartwood/fangorn/heartwood/streaming/taxonomy.py, regenerate via
 * `make codegen-types`). The per-event field interfaces below are still
 * manually maintained — keep in sync with BaseEvent subclasses in
 * src/heartwood/fangorn/heartwood/streaming/events.py when fields change.
 */

import type { StreamingEventType } from "./enums";

// Re-export the generated taxonomy so consumers keep importing from here.
export { StreamingEventType, ContentSegmentingEventType } from "./enums";

/** Common fields shared by all streaming events. */
export interface BaseStreamingEvent {
    type: StreamingEventType;
    response_id: string;
    sequence?: number;
    emit?: boolean;
    persist?: boolean;
    timestamp?: string;
    content_block_index?: number | undefined;
    block_sequence?: number | undefined;
    /**
     * Parent lineage. For SDK tool calls made inside an execute_python step,
     * this is the enclosing step's Strands tool_use_id — clients nest the
     * call under its sandbox step instead of rendering a sibling. For events
     * produced by a spawned worker it is the worker's role.
     */
    source?: string | null;
    /**
     * Unique subagent instance id ("role#ordinal") for multi-agent streams.
     * Unlike `source` (a role, not unique across a bake-off or spawn rounds),
     * this keys each worker's sub-stream so interleaved events from two
     * same-role workers stay in distinct boxes. Null/undefined for the lead.
     */
    source_id?: string | null;
}

export interface ArtifactEvent extends BaseStreamingEvent {
    type: "artifact";
    artifact_id: string;
    title: string;
    content: string;
    artifact_type: string;
    language?: string | undefined;
    persisted: boolean;
}

/** Page-relative rectangle, 0-1 ratios of the page. */
export interface BoundingBox {
    left: number;
    top: number;
    width: number;
    height: number;
}

export interface CitationEvent extends BaseStreamingEvent {
    type: "citation";
    document_id: string;
    text: string;
    page?: number | undefined;
    section?: string | undefined;
    citation_id?: string | undefined;
    reference_number?: number | undefined;
    document_title?: string | undefined;
    document_pointer?: string | undefined;
    dataset_id?: string | undefined;
    block_id?: string | undefined;
    bbox?: BoundingBox | undefined;
}

export interface ContentEvent extends BaseStreamingEvent {
    type: "content";
    content: string;
}

export interface DocumentEvent extends BaseStreamingEvent {
    type: "document";
    document_id: string;
    title: string;
    pointer: string;
    mime_type: string;
    page_count?: number | undefined;
    word_count?: number | undefined;
}

export interface ErrorEvent extends BaseStreamingEvent {
    type: "error";
    error_type: string;
    message: string;
    /** `null` when the server had no details to attach — ErrorEvent.details is
     *  `dict | None` on the wire, so null is a real value here, not just
     *  absence. */
    details?: Record<string, unknown> | null | undefined;
    chat_id?: string | undefined;
    /**
     * Machine-readable code from the originating FangornError (heartwood
     * `ErrorCode`), when the failure carried one. Lets the client distinguish
     * a retryable turn failure from an unrecoverable session.
     */
    error_code?: string | undefined;
}

export interface MetadataEvent extends BaseStreamingEvent {
    type: "metadata";
    metadata: Record<string, unknown>;
}

export interface ReasoningEvent extends BaseStreamingEvent {
    type: "reasoning";
    text?: string | undefined;
    signature?: string | undefined;
    redacted_content?: string | undefined;
}

export interface ResponseEndEvent extends BaseStreamingEvent {
    type: "response_end";
    metadata: Record<string, unknown>;
    status: string;
    chat_id?: string | undefined;
}

export interface ResponseStartEvent extends BaseStreamingEvent {
    type: "response_start";
    request_id: string;
    chat_id: string;
    task: string;
    model_id: string;
    parent_id?: string | undefined;
}

export interface StatusEvent extends BaseStreamingEvent {
    type: "status";
    status: string;
    message?: string | undefined;
}

export interface ToolCallEvent extends BaseStreamingEvent {
    type: "tool_call";
    tool_name: string;
    tool_args: Record<string, unknown>;
    tool_id: string;
}

export interface ToolReturnEvent extends BaseStreamingEvent {
    type: "tool_return";
    tool_name: string;
    tool_id: string;
    result: unknown;
}

export interface UIActionEvent extends BaseStreamingEvent {
    type: "ui_action";
    action: string;
    params: Record<string, unknown>;
    /**
     * Whether Xylem's UIAction tool validated this action (dataset exists and
     * is spatial) before it was emitted. Absent or true for every action the
     * sandbox `ui` namespace emits; false marks one synthesized outside that
     * tool, which the browser re-checks permissively before applying.
     */
    validated?: boolean;
}

export interface ScheduledExecutionStartedEvent extends BaseStreamingEvent {
    type: "scheduled_execution_started";
    execution_type: string;
    source_id: string;
    workspace_id: string;
}

export interface ScheduledExecutionProgressEvent extends BaseStreamingEvent {
    type: "scheduled_execution_progress";
    execution_type: string;
    source_id: string;
    step_id: string;
    status: string;
}

export interface ScheduledExecutionCompletedEvent extends BaseStreamingEvent {
    type: "scheduled_execution_completed";
    execution_type: string;
    source_id: string;
    status: string;
    duration_ms: number;
}

/**
 * A spawned worker subagent began. Brackets the worker's sub-stream so a UI
 * can open a box for it; `source`/`source_id` identify which.
 */
export interface WorkerStartEvent extends BaseStreamingEvent {
    type: "worker_start";
    role: string;
    goal?: string;
}

/**
 * A spawned worker subagent finished. Closes the box opened by
 * WorkerStartEvent (the worker's own response_end is swallowed server-side —
 * only the lead ends the execution).
 */
export interface WorkerEndEvent extends BaseStreamingEvent {
    type: "worker_end";
    role: string;
    status: string;
}

/**
 * A note written to the conversation's research board, mirrored onto the
 * stream. The board itself is the source of truth; the UI renders nothing.
 */
export interface NoteEvent extends BaseStreamingEvent {
    type: "note";
    author: string;
    topic: string;
    content: string;
    note_seq: number;
}

/** Union of all streaming events emitted over the SSE channel. */
export type StreamingEvent =
    | ArtifactEvent
    | CitationEvent
    | ContentEvent
    | DocumentEvent
    | ErrorEvent
    | MetadataEvent
    | ReasoningEvent
    | ResponseEndEvent
    | ResponseStartEvent
    | ScheduledExecutionStartedEvent
    | ScheduledExecutionProgressEvent
    | ScheduledExecutionCompletedEvent
    | StatusEvent
    | ToolCallEvent
    | ToolReturnEvent
    | UIActionEvent
    | WorkerStartEvent
    | WorkerEndEvent
    | NoteEvent;

/**
 * Virtual event type: pairs a tool_call with its tool_return into a single unit.
 * Created client-side — never sent over the wire.
 */
export interface ToolActivityEvent {
    type: "tool_activity";
    response_id: string;
    sequence?: number;
    timestamp?: string;
    tool_id: string;
    tool_name: string;
    call: ToolCallEvent;
    result: ToolReturnEvent | null;
    /**
     * SDK calls made inside this activity's execute_python step, nested by
     * the events' `source` lineage (fallback: sequence-range containment for
     * events from before lineage stamping). Populated client-side.
     */
    children?: ToolActivityEvent[];
}
