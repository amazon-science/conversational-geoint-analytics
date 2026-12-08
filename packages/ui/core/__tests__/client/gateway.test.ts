import { describe, it, expect, vi, beforeEach } from "vitest";
import { GatewayClient } from "../../src/client/gateway.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

describe("GatewayClient", () => {
    const http = createMockServiceClient();
    let client: GatewayClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new GatewayClient(http);
    });

    describe("servers", () => {
        it("listServers sends GET to /gateway/servers", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });
            await client.listServers(10, "c1");
            expect(http.get).toHaveBeenCalledWith("/gateway/servers", {
                limit: 10,
                cursor: "c1",
            });
        });

        it("listServers omits limit and cursor when not given", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });
            await client.listServers();
            expect(http.get).toHaveBeenCalledWith("/gateway/servers", {});
        });

        it("getServer sends GET to the server's own path", async () => {
            http.get.mockResolvedValue({ id: "roots-geospatial-esri-1" });
            await client.getServer("roots-geospatial-esri-1");
            expect(http.get).toHaveBeenCalledWith(
                "/gateway/servers/roots-geospatial-esri-1",
            );
        });

        it("registerServer POSTs the registration to /gateway/servers", async () => {
            http.post.mockResolvedValue({ id: "s1" });
            const request = {
                id: "s1",
                name: "S1",
                endpoint: "http://s1:8000/mcp",
                transport: "streamable-http" as const,
            };
            await client.registerServer(request);
            expect(http.post).toHaveBeenCalledWith(
                "/gateway/servers",
                request,
            );
        });

        it("unregisterServer sends DELETE to the server's own path", async () => {
            http.delete.mockResolvedValue({
                status: "unregistered",
                server_id: "s1",
            });
            await client.unregisterServer("s1");
            expect(http.delete).toHaveBeenCalledWith("/gateway/servers/s1");
        });

        it("refreshServer POSTs to the server's refresh path", async () => {
            http.post.mockResolvedValue({ server_id: "s1", tool_count: 0 });
            await client.refreshServer("s1");
            expect(http.post).toHaveBeenCalledWith(
                "/gateway/servers/s1/refresh",
            );
        });

        it("getServerHealth sends GET to the server's health path", async () => {
            http.get.mockResolvedValue({ server_id: "s1", status: "healthy" });
            await client.getServerHealth("s1");
            expect(http.get).toHaveBeenCalledWith("/gateway/servers/s1/health");
        });

        it("getAllServerHealth sends GET to /gateway/health", async () => {
            http.get.mockResolvedValue({ servers: {}, total_count: 0 });
            await client.getAllServerHealth();
            expect(http.get).toHaveBeenCalledWith("/gateway/health");
        });

        it("URL-encodes server ids in every per-server path", async () => {
            const id = "weird/id";
            const encoded = encodeURIComponent(id);
            http.get.mockResolvedValue({});
            http.post.mockResolvedValue({});
            http.delete.mockResolvedValue({});

            await client.getServer(id);
            await client.unregisterServer(id);
            await client.refreshServer(id);
            await client.getServerHealth(id);

            expect(http.get).toHaveBeenCalledWith(`/gateway/servers/${encoded}`);
            expect(http.delete).toHaveBeenCalledWith(
                `/gateway/servers/${encoded}`,
            );
            expect(http.post).toHaveBeenCalledWith(
                `/gateway/servers/${encoded}/refresh`,
            );
            expect(http.get).toHaveBeenCalledWith(
                `/gateway/servers/${encoded}/health`,
            );
        });
    });

    describe("tools", () => {
        it("listTools sends GET to /gateway/tools with no filters by default", async () => {
            http.get.mockResolvedValue({ results: [], count: 0 });
            await client.listTools();
            expect(http.get).toHaveBeenCalledWith("/gateway/tools", {});
        });

        it("listTools forwards serverId and toolGroup as snake_case params", async () => {
            http.get.mockResolvedValue({ results: [], count: 0 });
            await client.listTools({
                serverId: "roots-geospatial-esri-1",
                toolGroup: "data-layers",
            });
            expect(http.get).toHaveBeenCalledWith("/gateway/tools", {
                server_id: "roots-geospatial-esri-1",
                tool_group: "data-layers",
            });
        });

        it("getUnscopedToolsAudit sends GET to the unscoped audit path", async () => {
            http.get.mockResolvedValue({
                total_tools: 0,
                unscoped_count: 0,
                by_server: {},
            });
            await client.getUnscopedToolsAudit();
            expect(http.get).toHaveBeenCalledWith(
                "/gateway/tools/audit/unscoped",
            );
        });

        it("invokeTool sends POST with nested URL and body", async () => {
            http.post.mockResolvedValue({ content: [] });
            await client.invokeTool("esri-server", "buffer-tool", { radius: 100 });
            expect(http.post).toHaveBeenCalledWith(
                "/gateway/tools/esri-server/buffer-tool/invoke",
                { arguments: { radius: 100 } },
            );
        });

        it("invokeTool includes persist flag when provided", async () => {
            http.post.mockResolvedValue({ content: [] });
            await client.invokeTool("s1", "t1", {}, { persist: true });
            expect(http.post).toHaveBeenCalledWith(
                "/gateway/tools/s1/t1/invoke",
                { arguments: {}, persist: true },
            );
        });

        it("invokeTool URL-encodes server and tool names", async () => {
            http.post.mockResolvedValue({ content: [] });
            await client.invokeTool("server/1", "tool/2", {});
            expect(http.post).toHaveBeenCalledWith(
                `/gateway/tools/${encodeURIComponent("server/1")}/${encodeURIComponent("tool/2")}/invoke`,
                expect.any(Object),
            );
        });
    });

    describe("per-server tools and curation", () => {
        // These five were the only new server methods in this MR without client
        // tests, and they are the ones that most need them: three build a
        // TWO-segment path across two encodeURIComponent calls, and the app-tier
        // hook tests mock `client.gateway.*` wholesale, so nothing else asserts
        // the real path, verb or body.
        it("getServerOperations GETs the server's operations path", async () => {
            http.get.mockResolvedValue({ endpoint: "http://s1" });
            await client.getServerOperations("s1");
            expect(http.get).toHaveBeenCalledWith(
                "/gateway/servers/s1/operations",
            );
        });

        it("listServerTools GETs the server's tools path", async () => {
            http.get.mockResolvedValue({ tools: [], tool_count: 0 });
            await client.listServerTools("s1");
            expect(http.get).toHaveBeenCalledWith("/gateway/servers/s1/tools");
        });

        it("getServerTool GETs one tool under the server", async () => {
            http.get.mockResolvedValue({ definition: { name: "t1" } });
            await client.getServerTool("s1", "t1");
            expect(http.get).toHaveBeenCalledWith(
                "/gateway/servers/s1/tools/t1",
            );
        });

        it("putToolOverride PUTs the override to the tool's override path", async () => {
            http.put.mockResolvedValue({ definition: { name: "t1" } });
            const override = { description: "Curated wording", hidden: false };
            await client.putToolOverride("s1", "t1", override);
            expect(http.put).toHaveBeenCalledWith(
                "/gateway/servers/s1/tools/t1/override",
                override,
            );
        });

        it("deleteToolOverride DELETEs the same path it PUTs to", async () => {
            http.put.mockResolvedValue({ definition: { name: "t1" } });
            http.delete.mockResolvedValue({ definition: { name: "t1" } });
            await client.putToolOverride("s1", "t1", { hidden: true });
            await client.deleteToolOverride("s1", "t1");

            const putPath = http.put.mock.calls[0][0];
            const deletePath = http.delete.mock.calls[0][0];
            // A revert that targeted a different path than the write would
            // silently never revert anything.
            expect(deletePath).toBe(putPath);
            expect(deletePath).toBe("/gateway/servers/s1/tools/t1/override");
        });

        it("URL-encodes BOTH the server id and the tool name", async () => {
            const serverId = "weird/server";
            const toolName = "weird/tool";
            const s = encodeURIComponent(serverId);
            const t = encodeURIComponent(toolName);
            http.get.mockResolvedValue({});
            http.put.mockResolvedValue({});
            http.delete.mockResolvedValue({});

            await client.getServerTool(serverId, toolName);
            await client.putToolOverride(serverId, toolName, { hidden: true });
            await client.deleteToolOverride(serverId, toolName);

            // The tool name is the second segment, appended by a separate
            // concatenation — an unencoded one would escape the path.
            expect(http.get).toHaveBeenCalledWith(
                `/gateway/servers/${s}/tools/${t}`,
            );
            expect(http.put).toHaveBeenCalledWith(
                `/gateway/servers/${s}/tools/${t}/override`,
                { hidden: true },
            );
            expect(http.delete).toHaveBeenCalledWith(
                `/gateway/servers/${s}/tools/${t}/override`,
            );
        });
    });
});
