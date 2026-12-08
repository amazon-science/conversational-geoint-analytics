import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

describe("EntmootClient", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("chat CRUD", () => {
        it("createChat sends POST to /chat", async () => {
            const chat = { chat_id: "c1", title: "Test" };
            http.post.mockResolvedValue(chat);
            const result = await client.createChat({ title: "Test" });
            expect(http.post).toHaveBeenCalledWith("/chat", { title: "Test" });
            expect(result).toEqual(chat);
        });

        it("createChat needs no user or workspace id (the server uses the request's)", async () => {
            http.post.mockResolvedValue({ chat_id: "c1" });
            await expect(client.createChat({})).resolves.toEqual({
                chat_id: "c1",
            });
        });

        it("getChats sends GET with the server's query params", async () => {
            const response = { chats: [], total: 0 };
            http.get.mockResolvedValue(response);
            const result = await client.getChats(20, {
                status: "archived",
                offset: 40,
            });
            expect(http.get).toHaveBeenCalledWith("/chat", {
                limit: 20,
                status: "archived",
                offset: 40,
            });
            expect(result).toEqual({ chats: [], total: 0 });
        });

        it("getChats needs no user id", async () => {
            http.get.mockResolvedValue({ chats: [], total: 0 });
            await client.getChats();
            expect(http.get).toHaveBeenCalledWith("/chat", { limit: 10 });
        });

        it("getChat sends GET to /chat/{chatId}", async () => {
            http.get.mockResolvedValue({ chat_id: "c1" });
            await client.getChat("c1");
            expect(http.get).toHaveBeenCalledWith("/chat/c1");
        });

        it("getChat throws when chatId is empty", async () => {
            await expect(client.getChat("")).rejects.toThrow("No chat ID provided");
        });

        it("updateChat sends PUT", async () => {
            http.put.mockResolvedValue({ chat_id: "c1" });
            await client.updateChat("c1", { title: "Updated" } as any);
            expect(http.put).toHaveBeenCalledWith("/chat/c1", { title: "Updated" });
        });

        it("deleteChat sends DELETE and resolves to void (204)", async () => {
            http.delete.mockResolvedValue(undefined);
            await expect(client.deleteChat("c1")).resolves.toBeUndefined();
            expect(http.delete).toHaveBeenCalledWith("/chat/c1");
        });
    });

    describe("agents", () => {
        it("listAgents builds query params", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });
            await client.listAgents({ include_system: true, limit: 5 });
            expect(http.get).toHaveBeenCalledWith("/agents", {
                include_system: true,
                limit: 5,
            });
        });

        it("getAgent sends GET to /agents/{id}", async () => {
            http.get.mockResolvedValue({ agent_id: "a1" });
            await client.getAgent("a1");
            expect(http.get).toHaveBeenCalledWith("/agents/a1");
        });
    });
});
