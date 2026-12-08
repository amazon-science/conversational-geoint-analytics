import { describe, it, expect, vi, beforeEach } from "vitest";
import { XylemClient } from "../../src/client/xylem.js";
import { ApiError } from "../../src/client/http.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

/**
 * Extended XylemClient coverage — complements xylem.test.ts.
 *
 * Contract under test (observable behavior at the ServiceClient boundary):
 *  - Every method maps to a specific HTTP verb + path, with dataset IDs
 *    URL-encoded via encodeURIComponent.
 *  - getDatasetDataArrow issues a raw fetch with an Arrow Accept header,
 *    appends ?limit=N only when a limit is given, returns the response's
 *    ArrayBuffer on success, and throws on non-OK responses.
 *  - deleteDataset resolves with the service's body on success (only 404
 *    is translated to { status: "not_found" }).
 *  - getDatasetLineage forwards direction/depth options as query params
 *    and omits them when absent.
 *  - Write operations (create/register/pending/status/expire) pass the
 *    request body through unmodified and return the service response.
 */
describe("XylemClient (extended)", () => {
    const http = createMockServiceClient();
    let client: XylemClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new XylemClient(http);
    });

    describe("getDatasetDataArrow", () => {
        it("fetches /datasets/{id}/data/arrow with Arrow Accept header and returns the buffer", async () => {
            const buf = new ArrayBuffer(8);
            http.fetch.mockResolvedValue({
                ok: true,
                status: 200,
                arrayBuffer: vi.fn().mockResolvedValue(buf),
            } as unknown as Response);

            const result = await client.getDatasetDataArrow("ds-1");

            expect(http.fetch).toHaveBeenCalledWith(
                "/datasets/ds-1/data/arrow",
                {
                    headers: {
                        Accept: "application/vnd.apache.arrow.stream",
                    },
                },
            );
            expect(result).toBe(buf);
        });

        it("appends ?limit=N when a limit is provided and encodes the ID", async () => {
            const buf = new ArrayBuffer(0);
            http.fetch.mockResolvedValue({
                ok: true,
                status: 200,
                arrayBuffer: vi.fn().mockResolvedValue(buf),
            } as unknown as Response);

            await client.getDatasetDataArrow("a/b", 250);

            expect(http.fetch).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("a/b")}/data/arrow?limit=250`,
                expect.objectContaining({
                    headers: {
                        Accept: "application/vnd.apache.arrow.stream",
                    },
                }),
            );
        });

        it("throws with the HTTP status when the response is not OK", async () => {
            http.fetch.mockResolvedValue({
                ok: false,
                status: 503,
                arrayBuffer: vi.fn(),
            } as unknown as Response);

            await expect(client.getDatasetDataArrow("ds-1")).rejects.toThrow(
                "Arrow fetch failed: 503",
            );
        });

        it("throws an ApiError carrying the HTTP status", async () => {
            http.fetch.mockResolvedValue({
                ok: false,
                status: 400,
                arrayBuffer: vi.fn(),
            } as unknown as Response);

            const error = await client
                .getDatasetDataArrow("ds-1")
                .catch((e: unknown) => e);

            expect(error).toBeInstanceOf(ApiError);
            expect((error as ApiError).status).toBe(400);
        });
    });

    describe("dataset lifecycle (success paths)", () => {
        it("deleteDataset returns the service body on success", async () => {
            http.delete.mockResolvedValue({ status: "deleted" });

            const result = await client.deleteDataset("ds/2");

            expect(http.delete).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("ds/2")}`,
            );
            expect(result).toEqual({ status: "deleted" });
        });

        it("getDatasetSchema sends GET to /datasets/{id}/schema and returns the schema", async () => {
            const schema = { columns: [{ name: "lon", type: "DOUBLE" }] };
            http.get.mockResolvedValue(schema);

            const result = await client.getDatasetSchema("ds-1");

            expect(http.get).toHaveBeenCalledWith("/datasets/ds-1/schema");
            expect(result).toEqual(schema);
        });

        it("getDocumentContent sends GET to /datasets/{id}/content", async () => {
            const content = { content: "# doc", content_type: "text/markdown" };
            http.get.mockResolvedValue(content);

            const result = await client.getDocumentContent("doc 1");

            expect(http.get).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("doc 1")}/content`,
            );
            expect(result).toEqual(content);
        });
    });

    describe("dataset creation and registration", () => {
        it("createDataset POSTs the request body to /datasets", async () => {
            const created = { id: "ds-new" };
            http.post.mockResolvedValue(created);

            const result = await client.createDataset({ name: "n", rows: 3 });

            expect(http.post).toHaveBeenCalledWith("/datasets", {
                name: "n",
                rows: 3,
            });
            expect(result).toEqual(created);
        });

        it("registerDataset POSTs to /datasets/register", async () => {
            const created = { id: "ds-reg" };
            http.post.mockResolvedValue(created);

            const request = { name: "reg", s3_uri: "s3://b/k" };
            const result = await client.registerDataset(request as never);

            expect(http.post).toHaveBeenCalledWith(
                "/datasets/register",
                request,
            );
            expect(result).toEqual(created);
        });

        it("updateDatasetStatus PATCHes /datasets/{id}/status with the request body", async () => {
            http.patch.mockResolvedValue(undefined);

            await client.updateDatasetStatus("ds 3", {
                status: "ready",
            } as never);

            expect(http.patch).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("ds 3")}/status`,
                { status: "ready" },
            );
        });

        it("updateDimensions PATCHes /datasets/{id}/dimensions and returns the object", async () => {
            const updated = { id: "ds 5" };
            http.patch.mockResolvedValue(updated);

            const result = await client.updateDimensions("ds 5", {
                temporal: { timestamp_column: "ts" },
            });

            expect(http.patch).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("ds 5")}/dimensions`,
                { temporal: { timestamp_column: "ts" } },
            );
            expect(result).toEqual(updated);
        });

        it("expireDataset POSTs to /datasets/{id}/expire with no body", async () => {
            http.post.mockResolvedValue(undefined);

            await client.expireDataset("ds-4");

            expect(http.post).toHaveBeenCalledWith("/datasets/ds-4/expire");
        });
    });

    describe("lineage", () => {
        it("getDatasetLineage forwards direction and depth as query params", async () => {
            const graph = { nodes: [], edges: [] };
            http.get.mockResolvedValue(graph);

            const result = await client.getDatasetLineage("ds-5", {
                direction: "ancestors",
                depth: 3,
            });

            expect(http.get).toHaveBeenCalledWith("/lineage/ds-5", {
                direction: "ancestors",
                depth: 3,
            });
            expect(result).toEqual(graph);
        });

        it("getDatasetLineage sends empty params when no options given and encodes the ID", async () => {
            http.get.mockResolvedValue({ nodes: [], edges: [] });

            await client.getDatasetLineage("ds/6");

            expect(http.get).toHaveBeenCalledWith(
                `/lineage/${encodeURIComponent("ds/6")}`,
                {},
            );
        });
    });

    describe("search defaults", () => {
        it("searchDatasets defaults limit to 20 and omits cursor", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.searchDatasets("ports");

            expect(http.get).toHaveBeenCalledWith("/datasets/search", {
                query: "ports",
                limit: 20,
            });
        });
    });
});
