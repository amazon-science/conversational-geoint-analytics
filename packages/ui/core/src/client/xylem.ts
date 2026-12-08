/**
 * Xylem service client — workspace objects, schema, data access, documents.
 */

import { ApiError, type ServiceClient } from "./http";
import type { WorkspaceObject, WorkspaceRef } from "../types/workspace-object";
import type {
    CompleteUploadRequest,
    DatasetDataResponse,
    DatasetSchema,
    DimensionUpdateRequest,
    DocumentContentResponse,
    DownloadUrlResponse,
    PresignUploadRequest,
    PresignUploadResponse,
    RegisterDatasetRequest,
    UpdateDatasetStatusRequest,
} from "../types/dataset";
import type { LineageGraphResponse } from "../types/lineage";
import type { PaginatedResponse } from "../types/pagination";

export interface PaginatedWorkspaceObjects {
    items: WorkspaceObject[];
    next_cursor: string | null;
    has_more: boolean;
}

/**
 * One search hit — the object plus its relevance score.
 *
 * Mirrors xylem's `WorkspaceObjectSearchResult`: the object is nested under
 * `dataset`, it is not flattened onto the item.
 */
export interface DatasetSearchResult {
    dataset: WorkspaceObject;
    relevance_score: number;
}

/** Server-side narrowing for `searchDatasets` / `searchDatasetObjects`. */
export interface DatasetSearchFilters {
    structure?: string;
    source?: string;
}

export class XylemClient {
    constructor(private readonly http: ServiceClient) {}

    // -----------------------------------------------------------------------
    // Workspace objects
    // -----------------------------------------------------------------------

    /**
     * Fetch ONE page of workspace objects, newest first.
     *
     * There is deliberately no fetch-everything counterpart. A workspace
     * accumulates a tool-result dataset per agent step, so "the whole
     * workspace" is unbounded: walking every page cost 25 sequential
     * requests / 3.34 MB at 2,466 objects, and — because a walk outlasts the
     * caller's poll interval — walks overlapped into a request storm that
     * starved the connection. Consumers that need a specific object must
     * resolve it by id (`getWorkspaceObject`); consumers that need a subset
     * must filter server-side (`searchDatasets`).
     */
    async listWorkspaceObjects(
        limit = 50,
        cursor?: string,
    ): Promise<PaginatedWorkspaceObjects> {
        const params: Record<string, string | number | boolean> = { limit };
        if (cursor) params.cursor = cursor;
        return this.http.get<PaginatedWorkspaceObjects>("/datasets", params);
    }

    async getWorkspaceObject(objectId: string): Promise<WorkspaceObject> {
        return this.http.get<WorkspaceObject>(
            `/datasets/${encodeURIComponent(objectId)}`,
        );
    }

    async getDatasetData(datasetId: string): Promise<DatasetDataResponse> {
        return this.http.get<DatasetDataResponse>(
            `/datasets/${encodeURIComponent(datasetId)}/data`,
        );
    }

    async getDatasetDataArrow(
        datasetId: string,
        limit?: number,
    ): Promise<ArrayBuffer> {
        const queryParams: Record<string, string | number | boolean> = {};
        if (limit) queryParams.limit = limit;
        const id = encodeURIComponent(datasetId);

        // Build the full path so rawFetch gets it from the ServiceClient's
        // base path via the request() helper.  We use http.get-style path
        // construction to avoid the base-path-missing bug in rawFetch.
        const paramEntries = Object.entries(queryParams);
        const qs = paramEntries.length
            ? `?${new URLSearchParams(paramEntries.map(([k, v]) => [k, String(v)])).toString()}`
            : "";
        const url = `/datasets/${id}/data/arrow${qs}`;

        const response = await this.http.fetch(url, {
            headers: {
                Accept: "application/vnd.apache.arrow.stream",
            },
        });

        if (!response.ok) {
            // Same ApiError the JSON paths throw, so callers classify the
            // status (e.g. 400 = no data) identically for both.
            throw new ApiError(
                `Arrow fetch failed: ${response.status}`,
                response.status,
            );
        }
        return response.arrayBuffer();
    }

    async deleteDataset(
        datasetId: string,
    ): Promise<{ status: string }> {
        try {
            return await this.http.delete<{ status: string }>(
                `/datasets/${encodeURIComponent(datasetId)}`,
            );
        } catch (e: unknown) {
            if (
                e &&
                typeof e === "object" &&
                "status" in e &&
                (e as { status: number }).status === 404
            ) {
                return { status: "not_found" };
            }
            throw e;
        }
    }

    async getDatasetSchema(datasetId: string): Promise<DatasetSchema> {
        return this.http.get<DatasetSchema>(
            `/datasets/${encodeURIComponent(datasetId)}/schema`,
        );
    }

    /**
     * Mint a short-lived presigned URL for an object's raw bytes.
     *
     * This is the only way to read a BLOB: `/data` and `/content` both refuse
     * one with a 415, because opaque binary has no rows to page and no text to
     * render. The returned `url` points at S3 directly, so the bytes never
     * transit Xylem.
     *
     * Call it at the moment the user clicks, not ahead of time — the URL
     * expires (see `expires_in`), and one fetched on page load is likely dead
     * by the time it is used. It is a bearer credential; do not log it.
     *
     * Throws 415 for an Iceberg table (a set of files, not one file) and 404
     * when the object is catalogued but its bytes are gone or expired.
     */
    async getDatasetDownloadUrl(
        datasetId: string,
    ): Promise<DownloadUrlResponse> {
        return this.http.get<DownloadUrlResponse>(
            `/datasets/${encodeURIComponent(datasetId)}/download`,
        );
    }

    // -----------------------------------------------------------------------
    // Documents
    // -----------------------------------------------------------------------

    async getDocumentContent(
        documentId: string,
    ): Promise<DocumentContentResponse> {
        return this.http.get<DocumentContentResponse>(
            `/datasets/${encodeURIComponent(documentId)}/content`,
        );
    }

    // -----------------------------------------------------------------------
    // Search
    // -----------------------------------------------------------------------

    /**
     * Server-side dataset search in the active workspace.
     *
     * The param is `query`, not `q`. FastAPI silently drops unknown query
     * params, so sending `q` left the route's `query` at None — which is its
     * "no query supplied" branch, returning the newest N datasets for every
     * search term. It failed by answering plausibly, not by erroring.
     *
     * Results are relevance-ranked envelopes, not bare objects: each item is
     * `{ dataset, relevance_score }`. Use `searchDatasetObjects` when the
     * score is not needed.
     */
    async searchDatasets(
        query: string,
        limit = 20,
        cursor?: string,
        filters?: DatasetSearchFilters,
    ): Promise<PaginatedResponse<DatasetSearchResult>> {
        const params: Record<string, string | number | boolean> = {
            query,
            limit,
        };
        if (cursor) params.cursor = cursor;
        if (filters?.structure) params.structure = filters.structure;
        if (filters?.source) params.source = filters.source;
        return this.http.get("/datasets/search", params);
    }

    /**
     * Search, unwrapped to plain objects — the common case for list UIs.
     *
     * Passing an empty query is the supported way to fetch a server-filtered
     * slice (e.g. every artifact) without walking the whole workspace.
     */
    async searchDatasetObjects(
        query: string,
        limit = 20,
        filters?: DatasetSearchFilters,
    ): Promise<WorkspaceObject[]> {
        const res = await this.searchDatasets(query, limit, undefined, filters);
        return (res.items ?? []).map((item) => item.dataset);
    }

    // -----------------------------------------------------------------------
    // Dataset creation & registration
    // -----------------------------------------------------------------------

    async createDataset(
        request: Record<string, unknown>,
    ): Promise<WorkspaceObject> {
        return this.http.post<WorkspaceObject>("/datasets", request);
    }

    async registerDataset(
        request: RegisterDatasetRequest,
    ): Promise<WorkspaceObject> {
        return this.http.post<WorkspaceObject>("/datasets/register", request);
    }

    async updateDatasetStatus(
        datasetId: string,
        request: UpdateDatasetStatusRequest,
    ): Promise<void> {
        await this.http.patch(
            `/datasets/${encodeURIComponent(datasetId)}/status`,
            request,
        );
    }

    /**
     * Patch a dataset's dimensions. Only fields Xylem marks mutable change;
     * naming `temporal.timestamp_column` declares the time column (adding the
     * temporal dimension when the dataset has none).
     */
    async updateDimensions(
        datasetId: string,
        request: DimensionUpdateRequest,
    ): Promise<WorkspaceObject> {
        return this.http.patch<WorkspaceObject>(
            `/datasets/${encodeURIComponent(datasetId)}/dimensions`,
            request,
        );
    }

    async expireDataset(datasetId: string): Promise<void> {
        await this.http.post(
            `/datasets/${encodeURIComponent(datasetId)}/expire`,
        );
    }

    // -----------------------------------------------------------------------
    // Upload (presigned)
    // -----------------------------------------------------------------------

    /**
     * Open a PENDING object in the caller's workspace and sign the PUT that
     * fills it. The response's `upload_url` is a write credential — do not
     * log it.
     */
    async presignUpload(
        request: PresignUploadRequest,
    ): Promise<PresignUploadResponse> {
        return this.http.post<PresignUploadResponse>(
            "/upload/presign",
            request,
        );
    }

    /**
     * Close a pending upload once its bytes have landed.
     *
     * Xylem HEADs the stored location and answers 409 if the bytes are not
     * there yet (or the object is not a pending upload), 404 if the id names
     * nothing in the caller's workspace.
     */
    async completeUpload(objectId: string): Promise<WorkspaceRef> {
        const request: CompleteUploadRequest = { id: objectId };
        return this.http.post<WorkspaceRef>("/upload/complete", request);
    }

    /**
     * Upload a file end to end: presign → PUT straight to storage → complete.
     *
     * The bytes go browser → S3; they never transit Xylem or the UI server.
     * The PUT is a bare `fetch` — the URL carries its own authorization, so
     * the service client's auth headers must not ride along.
     *
     * If the PUT fails, the PENDING object it was meant to fill is deleted
     * (best-effort) so an abandoned upload does not linger in the workspace.
     *
     * @throws when any step fails; the message names the failing step.
     */
    async uploadObject(
        body: Blob,
        request: PresignUploadRequest,
    ): Promise<WorkspaceRef> {
        const presigned = await this.presignUpload(request);

        let response: Response;
        try {
            response = await fetch(presigned.upload_url, {
                method: "PUT",
                // Must match the presign's mime_type — it is bound into the
                // signature, and S3 refuses a PUT whose Content-Type differs.
                headers: { "Content-Type": request.mime_type },
                body,
            });
        } catch (e) {
            await this.discardPendingUpload(presigned.ref.id);
            throw e;
        }
        if (!response.ok) {
            await this.discardPendingUpload(presigned.ref.id);
            throw new Error(`Upload to storage failed: ${response.status}`);
        }

        return this.completeUpload(presigned.ref.id);
    }

    private async discardPendingUpload(objectId: string): Promise<void> {
        try {
            await this.deleteDataset(objectId);
        } catch {
            // Best-effort: an undeleted PENDING upload is inert — it can never
            // be completed once its URL expires.
        }
    }

    // -----------------------------------------------------------------------
    // Lineage
    // -----------------------------------------------------------------------

    async getDatasetLineage(
        datasetId: string,
        options?: {
            direction?: "ancestors" | "descendants" | "both";
            depth?: number;
        },
    ): Promise<LineageGraphResponse> {
        const params: Record<string, string | number> = {};
        if (options?.direction) params.direction = options.direction;
        if (options?.depth) params.depth = options.depth;
        return this.http.get<LineageGraphResponse>(
            `/lineage/${encodeURIComponent(datasetId)}`,
            params,
        );
    }
}
