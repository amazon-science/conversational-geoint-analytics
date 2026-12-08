import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";
import type {
    WorkspaceSkill,
    WorkspaceSkillList,
} from "../../src/types/workspace-skill.js";

/**
 * Workspace skill methods on EntmootClient.
 *
 * Contract under test at the ServiceClient boundary: each method maps to one
 * verb and path under `/skills` — the workspace comes from the request context
 * (the X-Fangorn-Workspace header), never the path — URL-encodes the name, and
 * forwards its body verbatim. A 409 surfaces to the caller rather than being
 * retried here, and the admin `/admin/skills` methods are untouched.
 */
describe("EntmootClient workspace skills", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    const skill = {
        name: "harbour-watch",
        source: "workspace",
        revision: 2,
    } as WorkspaceSkill;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    it("listWorkspaceSkills GETs /skills and returns the list envelope", async () => {
        const list: WorkspaceSkillList = { items: [skill], can_manage: true };
        http.get.mockResolvedValue(list);

        expect(await client.listWorkspaceSkills()).toEqual(list);
        expect(http.get).toHaveBeenCalledWith("/skills");
    });

    it("getWorkspaceSkill GETs one skill by encoded name", async () => {
        http.get.mockResolvedValue(skill);

        expect(await client.getWorkspaceSkill("a b")).toBe(skill);
        expect(http.get).toHaveBeenCalledWith("/skills/a%20b");
    });

    it("createWorkspaceSkill POSTs the body verbatim", async () => {
        const body = {
            name: "harbour-watch",
            description: "When asked about the harbour",
            instructions: "# Steps",
            sdk_scopes: ["spatial"],
        };
        http.post.mockResolvedValue(skill);

        expect(await client.createWorkspaceSkill(body)).toBe(skill);
        expect(http.post).toHaveBeenCalledWith("/skills", body);
    });

    it("updateWorkspaceSkill PATCHes with the expected revision in the body", async () => {
        const patch = { expected_revision: 2, enabled: false };
        http.patch.mockResolvedValue({ ...skill, revision: 3 });

        const result = await client.updateWorkspaceSkill("a/b", patch);

        expect(http.patch).toHaveBeenCalledWith("/skills/a%2Fb", patch);
        expect(result.revision).toBe(3);
    });

    it("updateWorkspaceSkill surfaces a 409 without retrying", async () => {
        http.patch.mockRejectedValue(new Error("conflict"));

        await expect(
            client.updateWorkspaceSkill("harbour-watch", {
                expected_revision: 1,
            }),
        ).rejects.toThrow("conflict");
        expect(http.patch).toHaveBeenCalledTimes(1);
    });

    it("deleteWorkspaceSkill DELETEs by encoded name", async () => {
        http.delete.mockResolvedValue(undefined);

        await expect(
            client.deleteWorkspaceSkill("harbour watch"),
        ).resolves.toBeUndefined();
        expect(http.delete).toHaveBeenCalledWith("/skills/harbour%20watch");
    });

    it("never touches the platform admin routes", async () => {
        http.get.mockResolvedValue({ items: [], can_manage: false });

        await client.listWorkspaceSkills();

        expect(http.get).not.toHaveBeenCalledWith("/admin/skills");
    });
});
