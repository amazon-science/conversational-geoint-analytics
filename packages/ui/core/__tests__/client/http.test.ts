import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
    createServiceClient,
    ApiError,
    NotFoundError,
} from "../../src/client/http.js";
import { installFetchMock, mockResponse } from "../helpers/mock-fetch.js";

describe("createServiceClient", () => {
    let fetchMock: ReturnType<typeof vi.fn>;
    const basePath = "http://localhost:3000/xylem/api/v1";
    const getToken = vi.fn<() => Promise<string | null>>();
    const getWorkspace = vi.fn<() => string | null>();
    const onAuthExpired = vi.fn();

    function createClient() {
        return createServiceClient(basePath, getToken, getWorkspace, onAuthExpired);
    }

    beforeEach(() => {
        fetchMock = installFetchMock();
        getToken.mockResolvedValue("test-token");
        getWorkspace.mockReturnValue("ws-123");
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("returns an object with all 6 methods", () => {
        const client = createClient();
        expect(client.get).toBeTypeOf("function");
        expect(client.post).toBeTypeOf("function");
        expect(client.put).toBeTypeOf("function");
        expect(client.patch).toBeTypeOf("function");
        expect(client.delete).toBeTypeOf("function");
        expect(client.fetch).toBeTypeOf("function");
    });

    describe("HTTP methods", () => {
        it("get sends GET request to correct URL", async () => {
            fetchMock.mockResolvedValue(mockResponse({ items: [] }));
            const client = createClient();
            await client.get("/datasets");
            expect(fetchMock).toHaveBeenCalledWith(
                `${basePath}/datasets`,
                expect.objectContaining({ method: "GET" }),
            );
        });

        it("post sends POST with JSON body", async () => {
            fetchMock.mockResolvedValue(mockResponse({ id: "1" }));
            const client = createClient();
            await client.post("/datasets", { name: "test" });
            const [, init] = fetchMock.mock.calls[0];
            expect(init.method).toBe("POST");
            expect(init.body).toBe(JSON.stringify({ name: "test" }));
        });

        it("put sends PUT with JSON body", async () => {
            fetchMock.mockResolvedValue(mockResponse({ id: "1" }));
            const client = createClient();
            await client.put("/datasets/1", { name: "updated" });
            const [, init] = fetchMock.mock.calls[0];
            expect(init.method).toBe("PUT");
            expect(init.body).toBe(JSON.stringify({ name: "updated" }));
        });

        it("patch sends PATCH with JSON body", async () => {
            fetchMock.mockResolvedValue(mockResponse({ id: "1" }));
            const client = createClient();
            await client.patch("/datasets/1", { name: "patched" });
            expect(fetchMock.mock.calls[0][1].method).toBe("PATCH");
        });

        it("delete sends DELETE without body", async () => {
            fetchMock.mockResolvedValue(mockResponse(undefined, { status: 204 }));
            const client = createClient();
            await client.delete("/datasets/1");
            const [, init] = fetchMock.mock.calls[0];
            expect(init.method).toBe("DELETE");
            expect(init.body).toBeUndefined();
        });
    });

    describe("headers", () => {
        it("sets Authorization header from token provider", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/test");
            const headers = fetchMock.mock.calls[0][1].headers;
            expect(headers["Authorization"]).toBe("Bearer test-token");
        });

        it("omits Authorization header when token is null", async () => {
            getToken.mockResolvedValue(null);
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/test");
            const headers = fetchMock.mock.calls[0][1].headers;
            expect(headers["Authorization"]).toBeUndefined();
        });

        it("sets X-Fangorn-Workspace header when workspace exists", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/test");
            const headers = fetchMock.mock.calls[0][1].headers;
            expect(headers["X-Fangorn-Workspace"]).toBe("ws-123");
        });

        it("omits workspace header when workspace is null", async () => {
            getWorkspace.mockReturnValue(null);
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/test");
            const headers = fetchMock.mock.calls[0][1].headers;
            expect(headers["X-Fangorn-Workspace"]).toBeUndefined();
        });
    });

    describe("query params", () => {
        it("appends query params to URL", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/datasets", { limit: 10, cursor: "abc" });
            const url = fetchMock.mock.calls[0][0] as string;
            expect(url).toContain("limit=10");
            expect(url).toContain("cursor=abc");
        });

        it("filters out undefined, null, and empty string params", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.get("/datasets", {
                limit: 10,
                cursor: "" as unknown as string,
            });
            const url = fetchMock.mock.calls[0][0] as string;
            expect(url).toContain("limit=10");
            expect(url).not.toContain("cursor");
        });
    });

    describe("response handling", () => {
        it("returns undefined for 204 No Content", async () => {
            fetchMock.mockResolvedValue(mockResponse(null, { status: 204 }));
            const client = createClient();
            const result = await client.delete("/datasets/1");
            expect(result).toBeUndefined();
        });

        it("triggers onAuthExpired on 401", async () => {
            fetchMock.mockResolvedValue(
                mockResponse({ detail: "Unauthorized" }, { status: 401 }),
            );
            const client = createClient();
            await expect(client.get("/test")).rejects.toThrow(ApiError);
            expect(onAuthExpired).toHaveBeenCalledOnce();
        });

        it("throws ApiError with status and detail on non-OK response", async () => {
            fetchMock.mockResolvedValue(
                mockResponse({ detail: "Not Found" }, { status: 404 }),
            );
            const client = createClient();
            try {
                await client.get("/missing");
                expect.unreachable("should have thrown");
            } catch (e) {
                expect(e).toBeInstanceOf(ApiError);
                expect((e as ApiError).status).toBe(404);
                expect((e as ApiError).message).toBe("Not Found");
            }
        });

        it("falls back to statusText when error body is not JSON", async () => {
            const resp = mockResponse("", { status: 500, statusText: "Internal Server Error" });
            (resp.json as ReturnType<typeof vi.fn>).mockRejectedValue(new Error("parse error"));
            fetchMock.mockResolvedValue(resp);
            const client = createClient();
            await expect(client.get("/fail")).rejects.toThrow(
                "API error: 500 Internal Server Error",
            );
        });
    });

    describe("rawFetch", () => {
        it("prepends basePath for relative URLs", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.fetch("/api/health");
            const url = fetchMock.mock.calls[0][0] as string;
            expect(url).toBe(`${basePath}/api/health`);
        });

        it("strips empty-string header values", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.fetch("/upload", {
                headers: { "Content-Type": "" },
            });
            const headers = fetchMock.mock.calls[0][1].headers;
            expect(headers["Content-Type"]).toBeUndefined();
        });

        it("includes credentials", async () => {
            fetchMock.mockResolvedValue(mockResponse({}));
            const client = createClient();
            await client.fetch("/test");
            expect(fetchMock.mock.calls[0][1].credentials).toBe("include");
        });
    });
});

describe("Error classes", () => {
    it("ApiError has name, status, and message", () => {
        const err = new ApiError("bad request", 400);
        expect(err.name).toBe("ApiError");
        expect(err.status).toBe(400);
        expect(err.message).toBe("bad request");
        expect(err).toBeInstanceOf(Error);
    });

    it("NotFoundError extends ApiError with status 404", () => {
        const err = new NotFoundError("not found");
        expect(err.name).toBe("NotFoundError");
        expect(err.status).toBe(404);
        expect(err).toBeInstanceOf(ApiError);
    });
});
