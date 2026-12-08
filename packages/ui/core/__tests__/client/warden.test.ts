import { describe, it, expect, vi, beforeEach } from "vitest";
import { WardenClient } from "../../src/client/warden.js";
import { NotFoundError, ApiError } from "../../src/client/http.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

describe("WardenClient", () => {
    const http = createMockServiceClient();
    let client: WardenClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new WardenClient(http);
    });

    describe("workspaces", () => {
        it("listWorkspaces sends GET with params", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });
            await client.listWorkspaces("personal", 10, "abc");
            expect(http.get).toHaveBeenCalledWith("/workspaces", {
                workspace_type: "personal",
                limit: 10,
                cursor: "abc",
            });
        });

        it("createWorkspace sends POST", async () => {
            http.post.mockResolvedValue({ workspace_id: "ws1" });
            await client.createWorkspace({ name: "Test" } as any);
            expect(http.post).toHaveBeenCalledWith("/workspaces", { name: "Test" });
        });

        it("getWorkspace wraps 404 in NotFoundError", async () => {
            const error = Object.assign(new Error("not found"), { status: 404 });
            http.get.mockRejectedValue(error);

            await expect(client.getWorkspace("ws-missing")).rejects.toThrow(NotFoundError);
            await expect(client.getWorkspace("ws-missing")).rejects.toThrow(
                "Workspace not found: ws-missing",
            );
        });

        it("getWorkspace re-throws non-404 errors", async () => {
            const error = Object.assign(new Error("server error"), { status: 500 });
            http.get.mockRejectedValue(error);

            await expect(client.getWorkspace("ws1")).rejects.toThrow("server error");
        });

        it("updateWorkspace sends PATCH", async () => {
            http.patch.mockResolvedValue({ workspace_id: "ws1" });
            await client.updateWorkspace("ws1", { name: "Updated" });
            expect(http.patch).toHaveBeenCalledWith("/workspaces/ws1", { name: "Updated" });
        });

        it("deleteWorkspace sends DELETE", async () => {
            http.delete.mockResolvedValue(undefined);
            await client.deleteWorkspace("ws1");
            expect(http.delete).toHaveBeenCalledWith("/workspaces/ws1");
        });
    });

    describe("members", () => {
        it("addMember sends POST to nested URL", async () => {
            http.post.mockResolvedValue({ user_id: "u1" });
            await client.addMember("ws1", { user_id: "u1", role: "editor" } as any);
            expect(http.post).toHaveBeenCalledWith(
                "/workspaces/ws1/members",
                { user_id: "u1", role: "editor" },
            );
        });

        it("removeMember sends DELETE with double-encoded URL", async () => {
            http.delete.mockResolvedValue(undefined);
            await client.removeMember("ws/1", "user/2");
            expect(http.delete).toHaveBeenCalledWith(
                `/workspaces/${encodeURIComponent("ws/1")}/members/${encodeURIComponent("user/2")}`,
            );
        });
    });

});
