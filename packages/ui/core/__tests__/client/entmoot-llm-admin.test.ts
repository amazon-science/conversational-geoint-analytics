import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";
import type {
    LLMSettings,
    LLMSettingsUpdateRequest,
    ModelRef,
} from "../../src/types/llm-admin.js";

/**
 * Platform LLM administration methods on EntmootClient.
 *
 * Contract under test at the ServiceClient boundary: each method maps to one
 * verb and path under /admin/llm, forwards its body verbatim, and sends a
 * query parameter only where the route defines one. The policy PUT carries
 * `expected_revision` as part of the body, so a 409 surfaces to the caller
 * rather than being retried here.
 */

function ref(overrides: Partial<ModelRef> = {}): ModelRef {
    return {
        provider: "bedrock_runtime",
        model_id: "anthropic.claude-sonnet",
        region: "us-east-1",
        project_id: null,
        routing_scope: "regional",
        geography: null,
        ...overrides,
    } as ModelRef;
}

describe("EntmootClient platform LLM administration", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("routing policy", () => {
        it("getLlmSettings GETs /admin/llm/settings and returns the revision", async () => {
            const settings = { revision: 7, primary: ref() } as LLMSettings;
            http.get.mockResolvedValue(settings);

            const result = await client.getLlmSettings();

            expect(http.get).toHaveBeenCalledWith("/admin/llm/settings");
            expect(result).toBe(settings);
        });

        it("updateLlmSettings PUTs the request body verbatim", async () => {
            const request = {
                expected_revision: 7,
                primary: ref(),
                fallbacks: [],
                model_policy: null,
            } as LLMSettingsUpdateRequest;
            const updated = { revision: 8 } as LLMSettings;
            http.put.mockResolvedValue(updated);

            const result = await client.updateLlmSettings(request);

            expect(http.put).toHaveBeenCalledWith(
                "/admin/llm/settings",
                request,
            );
            expect(result).toBe(updated);
        });

        it("updateLlmSettings forwards confirm_clear when clearing the chain", async () => {
            http.put.mockResolvedValue({ revision: 9 } as LLMSettings);

            await client.updateLlmSettings({
                expected_revision: 8,
                confirm_clear: true,
            } as LLMSettingsUpdateRequest);

            expect(http.put).toHaveBeenCalledWith("/admin/llm/settings", {
                expected_revision: 8,
                confirm_clear: true,
            });
        });

        it("updateLlmSettings propagates a 409 rather than retrying", async () => {
            const conflict = new Error("409 Conflict");
            http.put.mockRejectedValue(conflict);

            await expect(
                client.updateLlmSettings({
                    expected_revision: 3,
                } as LLMSettingsUpdateRequest),
            ).rejects.toBe(conflict);
            expect(http.put).toHaveBeenCalledTimes(1);
            expect(http.get).not.toHaveBeenCalled();
        });
    });

    describe("policy audit history", () => {
        it("defaults to limit=50 with no cursor", async () => {
            http.get.mockResolvedValue({ items: [], next_cursor: null });

            await client.listLlmSettingsHistory();

            expect(http.get).toHaveBeenCalledWith(
                "/admin/llm/settings/history",
                { limit: 50 },
            );
        });

        it("forwards an explicit cursor and limit", async () => {
            const page = { items: [{ revision: 4 }], next_cursor: "c2" };
            http.get.mockResolvedValue(page);

            const result = await client.listLlmSettingsHistory("c1", 10);

            expect(http.get).toHaveBeenCalledWith(
                "/admin/llm/settings/history",
                { cursor: "c1", limit: 10 },
            );
            expect(result).toBe(page);
        });
    });

    describe("discovery snapshot", () => {
        it("listLlmModels requests selectable-only by default", async () => {
            http.get.mockResolvedValue([]);

            await client.listLlmModels();

            expect(http.get).toHaveBeenCalledWith("/admin/llm/models", {
                selectable: true,
            });
        });

        it("listLlmModels requests the full catalog with selectable=false", async () => {
            const models = [{ model_id: "m1" }, { model_id: "m2" }];
            http.get.mockResolvedValue(models);

            const result = await client.listLlmModels(false);

            expect(http.get).toHaveBeenCalledWith("/admin/llm/models", {
                selectable: false,
            });
            expect(result).toBe(models);
        });
    });

    describe("discovery refresh", () => {
        it("triggerModelDiscovery POSTs with no params when no scope is given", async () => {
            http.post.mockResolvedValue({ running: true, refreshed_at: null });

            await client.triggerModelDiscovery();

            expect(http.post).toHaveBeenCalledWith(
                "/admin/llm/models/refresh",
                undefined,
                undefined,
            );
        });

        it("triggerModelDiscovery passes region_scope as a query param", async () => {
            const status = { running: true, refreshed_at: null };
            http.post.mockResolvedValue(status);

            const result = await client.triggerModelDiscovery("all-regions");

            expect(http.post).toHaveBeenCalledWith(
                "/admin/llm/models/refresh",
                undefined,
                { region_scope: "all-regions" },
            );
            expect(result).toBe(status);
        });

        it("getModelDiscoveryStatus GETs the same refresh path", async () => {
            const status = {
                running: false,
                refreshed_at: "2026-09-22T00:00:00Z",
            };
            http.get.mockResolvedValue(status);

            const result = await client.getModelDiscoveryStatus();

            expect(http.get).toHaveBeenCalledWith("/admin/llm/models/refresh");
            expect(result).toBe(status);
        });
    });

    describe("tool-use probe", () => {
        it("testLlmModel POSTs the full ref as the body", async () => {
            http.post.mockResolvedValue({ success: true });
            const target = ref({ region: "eu-west-1" });

            await client.testLlmModel(target);

            expect(http.post).toHaveBeenCalledWith(
                "/admin/llm/models/test",
                target,
            );
        });

        it("returns a rejected tool-use contract as a verdict, not an error", async () => {
            const verdict = {
                success: false,
                error_code: "tool_use_unsupported",
            };
            http.post.mockResolvedValue(verdict);

            const result = await client.testLlmModel(ref());

            expect(result).toBe(verdict);
        });
    });
});
