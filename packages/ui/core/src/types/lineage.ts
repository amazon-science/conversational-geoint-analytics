/**
 * Dataset lineage graph types.
 */

export interface LineageNode {
    id: string;
    type: "dataset" | "invocation";
    label: string;
    // Dataset fields
    dataset_id?: string | null;
    workspace_id?: string | null;
    status?: string | null;
    structure?: string | null;
    source?: string | null;
    is_spatial?: boolean;
    /** What operation produced the dataset (its `provenance.transformation`). */
    transformation?: string | null;
    // Invocation fields
    server_id?: string | null;
    tool_name?: string | null;
    arguments?: Record<string, unknown> | null;
    execution_id?: string | null;
    started_at?: string | null;
    completed_at?: string | null;
}

export interface LineageEdge {
    source: string;
    target: string;
}

export interface LineageGraphResponse {
    root_id: string;
    nodes: LineageNode[];
    edges: LineageEdge[];
}
