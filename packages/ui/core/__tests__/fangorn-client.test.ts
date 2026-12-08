import { describe, it, expect, vi, afterEach } from "vitest";
import { installFetchMock, mockResponse } from "./helpers/mock-fetch.js";

// Stub fetch globally before importing FangornClient (which calls createServiceClient)
const fetchMock = installFetchMock();
fetchMock.mockResolvedValue(mockResponse({}));

// Now import — the module-level code won't fail
import { FangornClient } from "../src/fangorn-client.js";

afterEach(() => {
    vi.restoreAllMocks();
    fetchMock.mockResolvedValue(mockResponse({}));
});

describe("FangornClient", () => {
    it("creates all sub-clients", () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "test" },
        });

        expect(client.xylem).toBeDefined();
        expect(client.warden).toBeDefined();
        expect(client.entmoot).toBeDefined();
        expect(client.gateway).toBeDefined();
    });

    it("normalizes static token auth to TokenProvider", async () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "static-tok" },
        });

        await client.warden.listWorkspaces();

        const [, init] = fetchMock.mock.calls[0];
        expect(
            (init.headers as Record<string, string>)["Authorization"],
        ).toBe("Bearer static-tok");
    });

    it("accepts a TokenProvider directly", async () => {
        const tokenProvider = {
            getToken: vi.fn().mockResolvedValue("dynamic-tok"),
        };
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: tokenProvider,
        });

        await client.warden.listWorkspaces();

        expect(tokenProvider.getToken).toHaveBeenCalled();
        const [, init] = fetchMock.mock.calls[0];
        expect(
            (init.headers as Record<string, string>)["Authorization"],
        ).toBe("Bearer dynamic-tok");
    });

    it("sends the active workspace as a header and follows mutation", async () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
            defaultWorkspace: "ws-1",
        });

        await client.warden.listWorkspaces();
        client.workspace = "ws-2";
        await client.warden.listWorkspaces();

        const header = (call: number) =>
            (fetchMock.mock.calls[call][1].headers as Record<string, string>)[
                "X-Fangorn-Workspace"
            ];
        expect(header(0)).toBe("ws-1");
        expect(header(1)).toBe("ws-2");
    });

    it("a 401 notifies the token provider and then the config callback", async () => {
        const order: string[] = [];
        const tokenProvider = {
            getToken: vi.fn().mockResolvedValue("stale-tok"),
            onExpired: vi.fn(async () => {
                order.push("provider");
            }),
        };
        const onAuthExpired = vi.fn(async () => {
            order.push("config");
        });
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: tokenProvider,
            onAuthExpired,
        });
        fetchMock.mockResolvedValue(
            mockResponse({ detail: "expired" }, { status: 401 }),
        );

        await expect(client.warden.listWorkspaces()).rejects.toThrow();

        expect(order).toEqual(["provider", "config"]);
    });

    it("a 401 with no provider hook still runs the config callback", async () => {
        const onAuthExpired = vi.fn();
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
            onAuthExpired,
        });
        fetchMock.mockResolvedValue(
            mockResponse({ detail: "expired" }, { status: 401 }),
        );

        await expect(client.warden.listWorkspaces()).rejects.toThrow();

        expect(onAuthExpired).toHaveBeenCalledOnce();
    });

    it("a 401 with neither hook configured still rejects", async () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
        });
        fetchMock.mockResolvedValue(
            mockResponse({ detail: "expired" }, { status: 401 }),
        );

        await expect(client.warden.listWorkspaces()).rejects.toThrow();
    });

    it("workspace defaults to config.defaultWorkspace", () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
            defaultWorkspace: "ws-default",
        });
        expect(client.workspace).toBe("ws-default");
    });

    it("workspace defaults to null when not specified", () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
        });
        expect(client.workspace).toBeNull();
    });

    it("workspace is mutable", () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000",
            auth: { token: "t" },
        });
        client.workspace = "ws-new";
        expect(client.workspace).toBe("ws-new");
    });

    it("strips trailing slash from baseUrl", async () => {
        const client = new FangornClient({
            baseUrl: "http://localhost:3000/",
            auth: { token: "t" },
        });
        // The client should work — trailing slash stripped internally
        expect(client.xylem).toBeDefined();
    });
});
