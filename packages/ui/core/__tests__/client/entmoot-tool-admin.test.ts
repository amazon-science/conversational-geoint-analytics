import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";
import {
    MAX_CALLS_PER_MINUTE,
    isValidCallsPerMinute,
    qualifiedToolName,
} from "../../src/types/tool-admin.js";
import type {
    ToolControlSettings,
    ToolControlUpdateRequest,
} from "../../src/types/tool-admin.js";

/**
 * Platform tool-control administration methods on EntmootClient.
 *
 * Contract under test at the ServiceClient boundary: each method maps to one
 * verb and path under /admin/tools and forwards its body verbatim. The PUT carries
 * `expected_revision` in the body, so a 409 surfaces to the caller rather than
 * being retried here.
 */

describe("EntmootClient platform tool controls", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("settings", () => {
        it("getToolSettings GETs /admin/tools/settings and returns the revision", async () => {
            const settings: ToolControlSettings = {
                rate_limit: { calls_per_minute: 100000 },
                server_rate_limits: { "roots-geospatial-esri": 60 },
                tool_rate_limits: { "roots-geospatial-esri_QueryLayer": 10 },
                rate_limit_defaults: { tool: 400, server: 100000 },
                revision: 2,
                updated_at: null,
                updated_by: null,
            };
            http.get.mockResolvedValue(settings);

            const result = await client.getToolSettings();

            expect(http.get).toHaveBeenCalledWith("/admin/tools/settings");
            expect(result).toBe(settings);
            expect(result.rate_limit_defaults).toEqual({
                tool: 400,
                server: 100000,
            });
        });

        it("updateToolSettings PUTs the request body verbatim", async () => {
            const request: ToolControlUpdateRequest = {
                expected_revision: 2,
                calls_per_minute: 600,
            };
            const updated = { revision: 3 } as ToolControlSettings;
            http.put.mockResolvedValue(updated);

            const result = await client.updateToolSettings(request);

            expect(http.put).toHaveBeenCalledWith(
                "/admin/tools/settings",
                request,
            );
            expect(result).toBe(updated);
        });

        it("updateToolSettings forwards the rate-limit maps, and leaves an omitted map out of the body", async () => {
            http.put.mockResolvedValue({ revision: 4 } as ToolControlSettings);

            const full: ToolControlUpdateRequest = {
                expected_revision: 3,
                calls_per_minute: 100000,
                server_rate_limits: { "roots-geospatial-esri": 60 },
                tool_rate_limits: {},
            };
            await client.updateToolSettings(full);
            expect(http.put).toHaveBeenLastCalledWith(
                "/admin/tools/settings",
                full,
            );

            const toolOnly: ToolControlUpdateRequest = {
                expected_revision: 4,
                calls_per_minute: 100000,
                tool_rate_limits: { "roots-geospatial-esri_QueryLayer": 5 },
            };
            await client.updateToolSettings(toolOnly);
            const body = http.put.mock.calls.at(-1)?.[1] as Record<
                string,
                unknown
            >;
            expect(body).toEqual(toolOnly);
            expect("server_rate_limits" in body).toBe(false);
        });

        it("updateToolSettings propagates a 409 rather than retrying", async () => {
            const conflict = new Error("409 Conflict");
            http.put.mockRejectedValue(conflict);

            await expect(
                client.updateToolSettings({
                    expected_revision: 2,
                        calls_per_minute: 100000,
                }),
            ).rejects.toBe(conflict);
            expect(http.put).toHaveBeenCalledTimes(1);
            expect(http.get).not.toHaveBeenCalled();
        });
    });

    describe("qualifiedToolName", () => {
        it("joins server id and tool name with the gateway's underscore", () => {
            expect(qualifiedToolName("roots-geospatial-esri", "QueryLayer")).toBe(
                "roots-geospatial-esri_QueryLayer",
            );
            expect(qualifiedToolName("a-b", "query_features")).toBe(
                "a-b_query_features",
            );
        });
    });

    describe("isValidCallsPerMinute", () => {
        it.each([1, 600, MAX_CALLS_PER_MINUTE])("accepts %d", (value) => {
            expect(isValidCallsPerMinute(value)).toBe(true);
        });

        it.each([0, -5, 1.5, MAX_CALLS_PER_MINUTE + 1, Number.NaN])(
            "rejects %d",
            (value) => {
                expect(isValidCallsPerMinute(value)).toBe(false);
            },
        );
    });
});
