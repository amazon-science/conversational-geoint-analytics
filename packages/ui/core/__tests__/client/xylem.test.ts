import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { XylemClient } from "../../src/client/xylem.js";
import { installFetchMock, mockResponse } from "../helpers/mock-fetch.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

describe("XylemClient", () => {
    const http = createMockServiceClient();
    let client: XylemClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new XylemClient(http);
    });

    describe("workspace objects", () => {
        it("listWorkspaceObjects sends GET with limit and optional cursor", async () => {
            http.get.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
            await client.listWorkspaceObjects(20, "cursor-abc");
            expect(http.get).toHaveBeenCalledWith("/datasets", {
                limit: 20,
                cursor: "cursor-abc",
            });
        });

        it("listWorkspaceObjects omits cursor when not provided", async () => {
            http.get.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
            await client.listWorkspaceObjects();
            expect(http.get).toHaveBeenCalledWith("/datasets", { limit: 50 });
        });

        it("exposes no fetch-every-page helper", () => {
            // A fetch-everything primitive is not a missing feature, it is the
            // bug: walking every page cost 25 sequential requests / 3.34 MB at
            // 2,466 objects, and since a walk outlasted its caller's poll
            // interval, walks overlapped into a request storm. Callers page,
            // resolve by id, or filter server-side.
            expect(
                (client as unknown as Record<string, unknown>)
                    .listAllWorkspaceObjects,
            ).toBeUndefined();
        });

        it("getWorkspaceObject sends GET to /datasets/{id}", async () => {
            http.get.mockResolvedValue({ id: "d1" });
            await client.getWorkspaceObject("d1");
            expect(http.get).toHaveBeenCalledWith("/datasets/d1");
        });

        it("getWorkspaceObject URL-encodes the ID", async () => {
            http.get.mockResolvedValue({ id: "a/b" });
            await client.getWorkspaceObject("a/b");
            expect(http.get).toHaveBeenCalledWith(`/datasets/${encodeURIComponent("a/b")}`);
        });
    });

    describe("dataset data and lifecycle", () => {
        it("getDatasetData sends GET to /datasets/{id}/data", async () => {
            http.get.mockResolvedValue({ rows: [] });
            await client.getDatasetData("d1");
            expect(http.get).toHaveBeenCalledWith("/datasets/d1/data");
        });

        it("deleteDataset returns not_found on 404", async () => {
            const error = Object.assign(new Error("not found"), { status: 404 });
            http.delete.mockRejectedValue(error);
            const result = await client.deleteDataset("d-gone");
            expect(result).toEqual({ status: "not_found" });
        });

        it("deleteDataset re-throws non-404 errors", async () => {
            const error = Object.assign(new Error("server error"), { status: 500 });
            http.delete.mockRejectedValue(error);
            await expect(client.deleteDataset("d1")).rejects.toThrow("server error");
        });

        it("getDatasetDownloadUrl sends GET to /datasets/{id}/download", async () => {
            http.get.mockResolvedValue({ object_id: "d1", url: "https://s3/x" });
            await client.getDatasetDownloadUrl("d1");
            expect(http.get).toHaveBeenCalledWith("/datasets/d1/download");
        });

        it("getDatasetDownloadUrl URL-encodes the ID", async () => {
            http.get.mockResolvedValue({ object_id: "a/b", url: "https://s3/x" });
            await client.getDatasetDownloadUrl("a/b");
            expect(http.get).toHaveBeenCalledWith(
                `/datasets/${encodeURIComponent("a/b")}/download`,
            );
        });

        it("getDatasetDownloadUrl propagates a 415 refusal", async () => {
            // An Iceberg table is a set of files, so it has no single download.
            // The caller must see that verdict rather than a resolved value.
            const error = Object.assign(new Error("not one file"), { status: 415 });
            http.get.mockRejectedValue(error);
            await expect(client.getDatasetDownloadUrl("tbl")).rejects.toThrow(
                "not one file",
            );
        });
    });

    describe("search", () => {
        it("sends the search term as `query`, not `q`", async () => {
            // The route's parameter is `query`. FastAPI drops unknown query
            // params silently, so sending `q` left `query` unset — which is the
            // route's "no query supplied" branch, returning the newest N
            // datasets for every term. It failed by answering plausibly.
            http.get.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
            await client.searchDatasets("floods", 10, "c1");
            expect(http.get).toHaveBeenCalledWith("/datasets/search", {
                query: "floods",
                limit: 10,
                cursor: "c1",
            });
            expect(http.get.mock.calls[0]?.[1]).not.toHaveProperty("q");
        });

        it("forwards structure and source filters when given", async () => {
            http.get.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
            await client.searchDatasets("", 100, undefined, {
                structure: "unstructured",
                source: "roots-platform-artifacts",
            });
            expect(http.get).toHaveBeenCalledWith("/datasets/search", {
                query: "",
                limit: 100,
                structure: "unstructured",
                source: "roots-platform-artifacts",
            });
        });

        it("omits filters that are not supplied", async () => {
            http.get.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
            await client.searchDatasets("ports");
            expect(http.get).toHaveBeenCalledWith("/datasets/search", {
                query: "ports",
                limit: 20,
            });
        });

        it("searchDatasetObjects unwraps the {dataset, relevance_score} envelope", async () => {
            // The route returns ranked envelopes, not bare objects. Treating an
            // item as the object left every field undefined (`item.title`), so a
            // list bound to it rendered blank rows.
            http.get.mockResolvedValue({
                items: [
                    { dataset: { id: "d1", title: "Ports" }, relevance_score: 0.9 },
                    { dataset: { id: "d2", title: "Vessels" }, relevance_score: 0.4 },
                ],
                next_cursor: null,
                has_more: false,
            });

            const objects = await client.searchDatasetObjects("ports");

            expect(objects).toEqual([
                { id: "d1", title: "Ports" },
                { id: "d2", title: "Vessels" },
            ]);
        });

        it("searchDatasetObjects tolerates a response with no items", async () => {
            http.get.mockResolvedValue({ next_cursor: null, has_more: false });
            await expect(client.searchDatasetObjects("ports")).resolves.toEqual([]);
        });
    });

    describe("presigned upload", () => {
        const PRESIGNED = {
            upload_url: "https://bucket.s3.amazonaws.com/ws/user-upload/k?sig=1",
            expires_in: 900,
            s3_key: "ws/user-upload/k",
            ref: { id: "upload-abc", structure: "blob", mime_type: "application/pdf" },
        };
        const COMPLETED = { ...PRESIGNED.ref, title: "a.pdf" };
        const REQUEST = {
            title: "a.pdf",
            mime_type: "application/pdf",
            structure: "blob" as const,
        };
        let fetchMock: ReturnType<typeof installFetchMock>;

        beforeEach(() => {
            fetchMock = installFetchMock();
        });

        afterEach(() => {
            vi.unstubAllGlobals();
        });

        it("presignUpload POSTs the declaration to /upload/presign", async () => {
            http.post.mockResolvedValue(PRESIGNED);
            await expect(client.presignUpload(REQUEST)).resolves.toEqual(PRESIGNED);
            expect(http.post).toHaveBeenCalledWith("/upload/presign", REQUEST);
        });

        it("completeUpload POSTs only the id to /upload/complete", async () => {
            // /upload/complete is extra="forbid": anything beyond the id is a 422.
            http.post.mockResolvedValue(COMPLETED);
            await expect(client.completeUpload("upload-abc")).resolves.toEqual(COMPLETED);
            expect(http.post).toHaveBeenCalledWith("/upload/complete", {
                id: "upload-abc",
            });
        });

        it("uploadObject presigns, PUTs the bytes to storage, then completes", async () => {
            http.post
                .mockResolvedValueOnce(PRESIGNED)
                .mockResolvedValueOnce(COMPLETED);
            fetchMock.mockResolvedValue(mockResponse("", { status: 200 }));
            const body = new Blob(["%PDF"], { type: "application/pdf" });

            const ref = await client.uploadObject(body, REQUEST);

            expect(ref).toEqual(COMPLETED);
            expect(http.post).toHaveBeenNthCalledWith(1, "/upload/presign", REQUEST);
            // A bare fetch to the signed URL: the service client (and its auth
            // headers) must not carry the bytes.
            expect(fetchMock).toHaveBeenCalledWith(PRESIGNED.upload_url, {
                method: "PUT",
                headers: { "Content-Type": "application/pdf" },
                body,
            });
            expect(http.post).toHaveBeenNthCalledWith(2, "/upload/complete", {
                id: "upload-abc",
            });
        });

        it("uploadObject discards the pending object and throws when the PUT is refused", async () => {
            http.post.mockResolvedValueOnce(PRESIGNED);
            http.delete.mockResolvedValue({ status: "deleted" });
            fetchMock.mockResolvedValue(mockResponse("", { status: 403 }));

            await expect(
                client.uploadObject(new Blob(["x"]), REQUEST),
            ).rejects.toThrow("Upload to storage failed: 403");

            expect(http.delete).toHaveBeenCalledWith("/datasets/upload-abc");
            expect(http.post).toHaveBeenCalledTimes(1); // never completed
        });

        it("uploadObject discards the pending object when the PUT never reaches storage", async () => {
            http.post.mockResolvedValueOnce(PRESIGNED);
            http.delete.mockResolvedValue({ status: "deleted" });
            fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

            await expect(
                client.uploadObject(new Blob(["x"]), REQUEST),
            ).rejects.toThrow("Failed to fetch");
            expect(http.delete).toHaveBeenCalledWith("/datasets/upload-abc");
        });

        it("uploadObject surfaces the PUT failure even when the cleanup delete fails", async () => {
            http.post.mockResolvedValueOnce(PRESIGNED);
            http.delete.mockRejectedValue(new Error("500"));
            fetchMock.mockResolvedValue(mockResponse("", { status: 400 }));

            await expect(
                client.uploadObject(new Blob(["x"]), REQUEST),
            ).rejects.toThrow("Upload to storage failed: 400");
        });

        it("uploadObject never PUTs when presign fails", async () => {
            http.post.mockRejectedValue(new Error("Failed to generate upload URL"));

            await expect(
                client.uploadObject(new Blob(["x"]), REQUEST),
            ).rejects.toThrow("Failed to generate upload URL");
            expect(fetchMock).not.toHaveBeenCalled();
        });
    });

});
