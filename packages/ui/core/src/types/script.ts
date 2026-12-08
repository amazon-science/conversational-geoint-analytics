/**
 * Script types — agent-authored "plans-as-code".
 *
 * A Script is a FLAT unit of repeatable work: metadata + Python ``code`` +
 * optional cron. Scripts live in a dedicated ``entmoot.scripts`` table (not the
 * dataset catalogue) and are served by the flat ``/api/v1/scripts`` endpoints.
 *
 * Source of truth: src/entmoot/fangorn/entmoot/domain/models/script.py (ScriptResponse in
 * src/entmoot/fangorn/entmoot/api/routes/scripts.py). Model-training scripts are the same
 * primitive — there is no script-vs-template distinction.
 */

/** One step in a script's dataflow graph (server-derived from the AST). */
export interface ScriptGraphNode {
    id: string;
    /** Plain-English label — the same text as the matching `steps[]` entry. */
    label: string;
    /** Coarse category for styling: source/transform/model/report/persist/script/alert/other. */
    kind: string;
    /** The dotted SDK call, e.g. "analytics.sql". */
    call: string;
    /** 1-indexed line in the script's code. */
    line: number;
}

/** A dataflow dependency: `source`'s output is read by `target`. */
export interface ScriptGraphEdge {
    source: string;
    target: string;
}

/**
 * A script's steps as a dataflow graph.
 *
 * Computed server-side from the code's AST (nodes + edges), so the viewport
 * renders the flow without parsing Python or inferring structure.
 */
export interface ScriptGraph {
    nodes: ScriptGraphNode[];
    edges: ScriptGraphEdge[];
}

export interface Script {
    id: string;
    workspace_id: string;
    name: string;
    description: string;
    /** The Python source the ScriptExecutor runs. */
    code: string;
    /** Default parameter values, keyed by name. */
    params: Record<string, unknown>;
    /** SDK namespaces the sandbox exposes to the code. */
    sdk_scopes: string[];
    version: string;
    cron_schedule: string | null;
    schedule_timezone: string;
    schedule_enabled: boolean;
    schedule_context: Record<string, unknown> | null;
    /** Authoring provenance (source conversation/trace ids, etc.). */
    provenance: Record<string, unknown> | null;
    last_execution_id: string | null;
    last_run_at: string | null;
    /** Next scheduled fire time (ISO, UTC) — server-computed from the cron;
     * null when unscheduled or the cron is invalid. The UI never parses cron. */
    next_run_at: string | null;
    /** Plain-English "what this does" steps, derived server-side from the code's
     * AST (for non-coders), in run order. The UI never parses Python. */
    steps: string[];
    /** The same steps as a dataflow graph, for the viewport's diagram. */
    graph: ScriptGraph;
    created_at: string | null;
    updated_at: string | null;
}

/**
 * The writable half of a script — the body `POST /scripts` takes.
 *
 * Schedule fields are absent by design: the cron and its timezone belong to
 * `setScriptSchedule`, so a content write cannot disturb a live schedule. The write REPLACES content, so a caller changing one
 * field sends the others back unchanged.
 */
export interface ScriptContent {
    id: string;
    name: string;
    code: string;
    description?: string;
    params?: Record<string, unknown>;
    version?: string;
    provenance?: Record<string, unknown> | null;
}

/** Lean script metadata returned by the paginated list endpoint. */
export type ScriptSummary = Pick<
    Script,
    | "id"
    | "workspace_id"
    | "name"
    | "description"
    | "cron_schedule"
    | "schedule_timezone"
    | "schedule_enabled"
    | "last_execution_id"
    | "last_run_at"
    | "next_run_at"
    | "created_at"
    | "updated_at"
>;
