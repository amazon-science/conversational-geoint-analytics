/**
 * Dataset types (Xylem) — request/response shapes for dataset endpoints.
 */

import type { components } from "./generated/xylem";
import type { ObjectStatus } from "./workspace-object";

// ---------------------------------------------------------------------------
// Request / response types
// ---------------------------------------------------------------------------

export interface DatasetDataResponse {
    dataset_id: string;
    workspace_id: string;
    structure: string;
    is_spatial: boolean;
    data: GeoJSONFeatureCollection | Record<string, unknown>[];
    pagination?: {
        limit: number;
        offset: number;
        count: number;
        has_more: boolean;
    };
    metadata: {
        source: string;
        title: string | null;
        description: string | null;
    };
}

export interface DatasetSchema {
    dataset_id: string;
    workspace_id: string;
    columns: Array<{ name: string; type: string; nullable: boolean }>;
    geometry_column: string | null;
}

export interface GeoJSONFeatureCollection {
    type: "FeatureCollection";
    features: Array<{
        type: "Feature";
        id?: string | number;
        geometry: Record<string, unknown>;
        properties: Record<string, unknown>;
    }>;
}

export interface DocumentCreateRequest {
    document_id: string;
    source: string;
    title: string;
    content: string;
    description?: string;
    mime_type?: string;
    language?: string;
    version?: number;
}

export interface DocumentContentResponse {
    id: string;
    workspace_id: string;
    title: string;
    content: string;
    mime_type: string | null;
    language: string | null;
}

// ---------------------------------------------------------------------------
// Upload (presigned)
// ---------------------------------------------------------------------------

type PresignRequestSchema = components["schemas"]["PresignRequest"];

/**
 * Describe an object about to be uploaded (`POST /upload/presign`).
 *
 * `description` and `structure` have server-side defaults (empty, and
 * UNSTRUCTURED), so they are optional here. `source` is not a field: Xylem
 * fixes it to `user-upload` and refuses unknown fields.
 */
export type PresignUploadRequest = Omit<
    PresignRequestSchema,
    "description" | "structure"
> &
    Partial<Pick<PresignRequestSchema, "description" | "structure">>;

/**
 * The presigned PUT and the PENDING object it fills.
 *
 * `upload_url` is a write credential — never log or persist it. The PUT must
 * send the same `Content-Type` as the presign's `mime_type`.
 */
export type PresignUploadResponse = components["schemas"]["PresignResponse"];

/** Close a pending upload (`POST /upload/complete`) — by id, nothing else. */
export type CompleteUploadRequest = components["schemas"]["CompleteRequest"];

type DimensionUpdateSchema = components["schemas"]["DimensionUpdateRequest"];

/**
 * Body of `PATCH /datasets/{id}/dimensions`: the axes Xylem accepts, each a
 * partial patch. Only fields Xylem marks mutable change.
 */
export type DimensionUpdateRequest = {
    [Axis in keyof DimensionUpdateSchema]?: Partial<NonNullable<DimensionUpdateSchema[Axis]>>;
};

// ---------------------------------------------------------------------------
// Download (presigned)
// ---------------------------------------------------------------------------

/**
 * A time-limited direct-download URL for an object's raw bytes.
 *
 * `url` is a bearer credential for those bytes: anyone holding it can read the
 * object until `expires_at`, with no further authorization check. Hand it
 * straight to the browser — never log it, persist it, or surface it anywhere a
 * later reader would mistake it for a stable link.
 */
export interface DownloadUrlResponse {
    object_id: string;
    url: string;
    /** Name the browser will save the file under. */
    filename: string;
    /** ISO-8601 UTC instant at which the URL stops working. */
    expires_at: string;
    expires_in: number;
    mime_type: string | null;
    /** Byte count for a BLOB/document, else a row count. */
    size: number | null;
}

// ---------------------------------------------------------------------------
// Registration & status
// ---------------------------------------------------------------------------

export interface RegisterDatasetRequest {
    source: string;
    title?: string;
    description?: string;
    location: string;
}

export interface UpdateDatasetStatusRequest {
    status: ObjectStatus;
    progress?: number;
    progress_message?: string;
    error_message?: string;
}
