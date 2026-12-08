import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";
import type {
    ContextBlock,
    Skill,
    SystemPrompt,
} from "../../src/types/agent-context.js";

/**
 * Platform agent-context administration methods on EntmootClient.
 *
 * Contract under test at the ServiceClient boundary: each method maps to one
 * verb and path under /admin, URL-encodes the identifier, and forwards its
 * body verbatim. Writes carry `expected_revision` in the body, so a 409
 * surfaces to the caller rather than being retried here.
 */
describe("EntmootClient platform agent context", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("skills", () => {
        const skill = { name: "geo-basics", revision: 2 } as Skill;

        it("listSkills GETs /admin/skills", async () => {
            http.get.mockResolvedValue([skill]);

            expect(await client.listSkills()).toEqual([skill]);
            expect(http.get).toHaveBeenCalledWith("/admin/skills");
        });

        it("createSkill POSTs the body verbatim", async () => {
            const body = {
                name: "my-skill",
                description: "When asked",
                instructions: "# Steps",
            };
            http.post.mockResolvedValue(skill);

            expect(await client.createSkill(body)).toBe(skill);
            expect(http.post).toHaveBeenCalledWith("/admin/skills", body);
        });

        it("updateSkill PATCHes with the expected revision in the body", async () => {
            const patch = { expected_revision: 2, enabled: false };
            http.patch.mockResolvedValue({ ...skill, revision: 3 });

            const result = await client.updateSkill("a b", patch);

            expect(http.patch).toHaveBeenCalledWith(
                "/admin/skills/a%20b",
                patch,
            );
            expect(result.revision).toBe(3);
        });

        it("updateSkill surfaces a 409 without retrying", async () => {
            http.patch.mockRejectedValue(new Error("conflict"));

            await expect(
                client.updateSkill("geo-basics", { expected_revision: 1 }),
            ).rejects.toThrow("conflict");
            expect(http.patch).toHaveBeenCalledTimes(1);
        });

        it("resetSkill POSTs the expected revision to the reset route", async () => {
            http.post.mockResolvedValue(skill);

            const result = await client.resetSkill("geo-basics", {
                expected_revision: 2,
            });

            expect(result).toBe(skill);
            expect(http.post).toHaveBeenCalledWith(
                "/admin/skills/geo-basics/reset",
                { expected_revision: 2 },
            );
        });

        it("deleteSkill DELETEs and resolves to nothing", async () => {
            http.delete.mockResolvedValue(undefined);

            await expect(client.deleteSkill("my-skill")).resolves.toBeUndefined();
            expect(http.delete).toHaveBeenCalledWith("/admin/skills/my-skill");
        });
    });

    describe("context blocks", () => {
        const block = { id: "b/1", revision: 1 } as ContextBlock;

        it("listContextBlocks GETs /admin/context-blocks", async () => {
            http.get.mockResolvedValue([block]);

            expect(await client.listContextBlocks()).toEqual([block]);
            expect(http.get).toHaveBeenCalledWith("/admin/context-blocks");
        });

        it("createContextBlock POSTs the body verbatim", async () => {
            const body = { title: "Tone", body: "Be brief.", position: 2 };
            http.post.mockResolvedValue(block);

            expect(await client.createContextBlock(body)).toBe(block);
            expect(http.post).toHaveBeenCalledWith("/admin/context-blocks", body);
        });

        it("updateContextBlock PATCHes with the expected revision", async () => {
            const patch = { expected_revision: 1, position: 5 };
            http.patch.mockResolvedValue({ ...block, revision: 2 });

            const result = await client.updateContextBlock("b/1", patch);

            expect(http.patch).toHaveBeenCalledWith(
                "/admin/context-blocks/b%2F1",
                patch,
            );
            expect(result.revision).toBe(2);
        });

        it("deleteContextBlock DELETEs and resolves to nothing", async () => {
            http.delete.mockResolvedValue(undefined);

            await expect(
                client.deleteContextBlock("b/1"),
            ).resolves.toBeUndefined();
            expect(http.delete).toHaveBeenCalledWith(
                "/admin/context-blocks/b%2F1",
            );
        });
    });

    describe("system prompt", () => {
        const prompt = {
            agent_id: "chat",
            template: "Today is {{ current_date }}.",
            is_modified: true,
            revision: 1,
        } as SystemPrompt;

        it("getSystemPrompt GETs /admin/system-prompt", async () => {
            http.get.mockResolvedValue(prompt);

            expect(await client.getSystemPrompt()).toBe(prompt);
            expect(http.get).toHaveBeenCalledWith("/admin/system-prompt");
        });

        it("updateSystemPrompt PUTs the template with the expected revision", async () => {
            const update = { expected_revision: 0, template: "Be brief." };
            http.put.mockResolvedValue(prompt);

            expect(await client.updateSystemPrompt(update)).toBe(prompt);
            expect(http.put).toHaveBeenCalledWith(
                "/admin/system-prompt",
                update,
            );
        });

        it("resetSystemPrompt POSTs the expected revision to the reset route", async () => {
            http.post.mockResolvedValue({ ...prompt, revision: 0 });

            const result = await client.resetSystemPrompt({
                expected_revision: 1,
            });

            expect(result.revision).toBe(0);
            expect(http.post).toHaveBeenCalledWith(
                "/admin/system-prompt/reset",
                { expected_revision: 1 },
            );
        });
    });
});
