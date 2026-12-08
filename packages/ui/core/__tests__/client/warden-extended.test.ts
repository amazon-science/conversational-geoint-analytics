import { describe, it, expect, vi, beforeEach } from "vitest";
import { WardenClient } from "../../src/client/warden.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

/**
 * Extended WardenClient coverage — complements warden.test.ts.
 *
 * Contract under test (observable behavior at the ServiceClient boundary):
 *  - listWorkspaces omits every filter param that is not supplied.
 *  - getWorkspace resolves with the workspace payload on success.
 *  - searchUsers GETs the directory search /users/search with q.
 *  - Member operations target /workspaces/{id}/members[...] with encoded
 *    path segments; listMembers forwards cursor/limit including limit=0.
 */
describe("WardenClient (extended)", () => {
    const http = createMockServiceClient();
    let client: WardenClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new WardenClient(http);
    });

    describe("workspaces", () => {
        it("listWorkspaces sends empty params when no filters given", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listWorkspaces();

            expect(http.get).toHaveBeenCalledWith("/workspaces", {});
        });

        it("getWorkspace resolves with the workspace on success", async () => {
            const ws = { workspace_id: "ws-1", name: "Team" };
            http.get.mockResolvedValue(ws);

            const result = await client.getWorkspace("ws 1");

            expect(http.get).toHaveBeenCalledWith(
                `/workspaces/${encodeURIComponent("ws 1")}`,
            );
            expect(result).toEqual(ws);
        });
    });

    describe("users", () => {
        it("searchUsers sends GET /users/search with q param", async () => {
            const payload = { users: [{ user_id: "u1" }], count: 1 };
            http.get.mockResolvedValue(payload);

            const result = await client.searchUsers("ali");

            expect(http.get).toHaveBeenCalledWith("/users/search", { q: "ali" });
            expect(result).toEqual(payload);
        });
    });

    describe("members", () => {
        it("listMembers forwards cursor and limit (including limit=0)", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listMembers("ws-1", { cursor: "c1", limit: 0 });

            expect(http.get).toHaveBeenCalledWith("/workspaces/ws-1/members", {
                cursor: "c1",
                limit: 0,
            });
        });

        it("listMembers sends empty params when no options given", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listMembers("ws-1");

            expect(http.get).toHaveBeenCalledWith(
                "/workspaces/ws-1/members",
                {},
            );
        });

        it("updateMemberRole PATCHes the encoded member path with the request body", async () => {
            const member = { user_id: "u/1", role: "admin" };
            http.patch.mockResolvedValue(member);

            const result = await client.updateMemberRole("ws/1", "u/1", {
                role: "admin",
            } as never);

            expect(http.patch).toHaveBeenCalledWith(
                `/workspaces/${encodeURIComponent("ws/1")}/members/${encodeURIComponent("u/1")}`,
                { role: "admin" },
            );
            expect(result).toEqual(member);
        });
    });
});
