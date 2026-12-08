import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { SSEIdleTimeoutError } from "../../src/streaming/sse.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function sseStream(text: string): ReadableStream<Uint8Array> {
    return new ReadableStream({
        start(controller) {
            controller.enqueue(new TextEncoder().encode(text));
            controller.close();
        },
    });
}

function streamResponse(
    body: ReadableStream<Uint8Array>,
    status = 200,
): Response {
    return {
        ok: status >= 200 && status < 300,
        status,
        statusText: status === 200 ? "OK" : "Error",
        body,
        text: vi.fn().mockResolvedValue(""),
    } as unknown as Response;
}

/**
 * Extended EntmootClient coverage — complements entmoot.test.ts and
 * entmoot-execution.test.ts.
 *
 * Contract under test (observable behavior at the ServiceClient boundary):
 *  - resumeExecutionEvents GETs /executions/{id}/events?format=json and
 *    appends &after=N only when an offset is given; the ID is URL-encoded.
 *  - Agent CRUD maps to POST/PUT/DELETE on /agents[...] with encoded IDs
 *    and pass-through bodies.
 *  - listExecutions forwards only supplied filters (limit=0 included).
 *  - streamWorkspaceEvents GETs /workspace/{id}/events with after/types
 *    query params when given, forwards the AbortSignal, and yields parsed
 *    SSE frames (event name + JSON-decoded data) from the response body;
 *    an idleTimeoutMs arms the SSE watchdog, so a stalled stream throws
 *    SSEIdleTimeoutError instead of hanging.
 */
describe("EntmootClient (extended)", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("resumeExecutionEvents", () => {
        it("GETs /executions/{id}/events?format=json without after by default", async () => {
            const events = [{ type: "content", data: "hi" }];
            http.get.mockResolvedValue(events);

            const result = await client.resumeExecutionEvents("exec-1");

            expect(http.get).toHaveBeenCalledWith(
                "/executions/exec-1/events?format=json",
            );
            expect(result).toEqual(events);
        });

        it("appends &after=N (including 0) and encodes the execution ID", async () => {
            http.get.mockResolvedValue([]);

            await client.resumeExecutionEvents("exec/2", 0);

            expect(http.get).toHaveBeenCalledWith(
                `/executions/${encodeURIComponent("exec/2")}/events?format=json&after=0`,
            );
        });
    });

    describe("agent CRUD", () => {
        it("createAgent POSTs the request body to /agents", async () => {
            const agent = { agent_id: "a1" };
            http.post.mockResolvedValue(agent);

            const request = { name: "Analyst", instructions: "..." };
            const result = await client.createAgent(request as never);

            expect(http.post).toHaveBeenCalledWith("/agents", request);
            expect(result).toEqual(agent);
        });

        it("updateAgent PUTs the request body to /agents/{id} with the ID encoded", async () => {
            const agent = { agent_id: "a/2" };
            http.put.mockResolvedValue(agent);

            const result = await client.updateAgent("a/2", {
                name: "Renamed",
            } as never);

            expect(http.put).toHaveBeenCalledWith(
                `/agents/${encodeURIComponent("a/2")}`,
                { name: "Renamed" },
            );
            expect(result).toEqual(agent);
        });

        it("deleteAgent DELETEs /agents/{id}", async () => {
            http.delete.mockResolvedValue(undefined);

            await client.deleteAgent("a 3");

            expect(http.delete).toHaveBeenCalledWith(
                `/agents/${encodeURIComponent("a 3")}`,
            );
        });

        it("listAgents sends empty params when no options given", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listAgents();

            expect(http.get).toHaveBeenCalledWith("/agents", {});
        });
    });

    describe("listExecutions", () => {
        it("forwards all provided filters", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listExecutions({
                status: "completed",
                start_time: "2026-01-01",
                end_time: "2026-01-31",
                cursor: "c1",
                limit: 0,
            } as never);

            expect(http.get).toHaveBeenCalledWith("/executions", {
                status: "completed",
                start_time: "2026-01-01",
                end_time: "2026-01-31",
                cursor: "c1",
                limit: 0,
            });
        });

        it("sends empty params when no options given", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listExecutions();

            expect(http.get).toHaveBeenCalledWith("/executions", {});
        });

        it("maps scriptId to the script_id query param (run-history feed)", async () => {
            http.get.mockResolvedValue({ items: [], cursor: null });

            await client.listExecutions({ scriptId: "script-abc", limit: 10 });

            expect(http.get).toHaveBeenCalledWith("/executions", {
                script_id: "script-abc",
                limit: 10,
            });
        });
    });

    describe("getExecution", () => {
        it("loads durable execution detail with an encoded id", async () => {
            const execution = { id: "exec/1", status: "completed" };
            http.get.mockResolvedValue(execution);

            const result = await client.getExecution("exec/1");

            expect(http.get).toHaveBeenCalledWith(
                `/executions/${encodeURIComponent("exec/1")}`,
            );
            expect(result).toEqual(execution);
        });
    });

    describe("streamWorkspaceEvents", () => {
        it("GETs /workspace/{id}/events without a query string by default and yields parsed frames", async () => {
            const body = sseStream(
                'event: dataset_created\ndata: {"type":"dataset_created","id":"d1"}\n\n',
            );
            http.fetch.mockResolvedValue(streamResponse(body));

            const frames = [];
            for await (const frame of client.streamWorkspaceEvents("ws-1")) {
                frames.push(frame);
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/workspace/ws-1/events",
                expect.objectContaining({
                    method: "GET",
                    headers: { Accept: "text/event-stream" },
                }),
            );
            expect(frames).toEqual([
                {
                    event: "dataset_created",
                    data: { type: "dataset_created", id: "d1" },
                },
            ]);
        });

        it("appends after and types query params and encodes the workspace ID", async () => {
            http.fetch.mockResolvedValue(
                streamResponse(sseStream("")),
            );

            for await (const _ of client.streamWorkspaceEvents(
                "ws/2",
                undefined,
                { after: 7, types: "alert,dataset" },
            )) {
                void _;
            }

            expect(http.fetch).toHaveBeenCalledWith(
                `/workspace/${encodeURIComponent("ws/2")}/events?after=7&types=${encodeURIComponent("alert,dataset")}`,
                expect.objectContaining({ method: "GET" }),
            );
        });

        it("forwards the AbortSignal to the underlying fetch", async () => {
            http.fetch.mockResolvedValue(
                streamResponse(sseStream("")),
            );
            const controller = new AbortController();

            for await (const _ of client.streamWorkspaceEvents(
                "ws-3",
                controller.signal,
            )) {
                void _;
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/workspace/ws-3/events",
                expect.objectContaining({ signal: controller.signal }),
            );
        });
    });

    describe("streamWorkspaceEvents idle watchdog", () => {
        it("throws SSEIdleTimeoutError when a stream with idleTimeoutMs stalls", async () => {
            // Opens and never delivers a byte — a silently dead connection.
            const stalled = new ReadableStream<Uint8Array>({ start() {} });
            http.fetch.mockResolvedValue(streamResponse(stalled));

            await expect(async () => {
                for await (const _ of client.streamWorkspaceEvents(
                    "ws-1",
                    undefined,
                    { idleTimeoutMs: 30 },
                )) {
                    void _;
                }
            }).rejects.toThrow(SSEIdleTimeoutError);
        });
    });

    describe("streamExecutionEvents (frame content)", () => {
        it("yields parsed SSE frames with JSON-decoded data", async () => {
            const body = sseStream(
                'event: content\ndata: {"type":"content","text":"hello"}\n\n' +
                    'event: response_end\ndata: {"type":"response_end"}\n\n',
            );
            http.fetch.mockResolvedValue(streamResponse(body));

            const frames = [];
            for await (const frame of client.streamExecutionEvents("e-1")) {
                frames.push(frame);
            }

            expect(frames).toEqual([
                { event: "content", data: { type: "content", text: "hello" } },
                { event: "response_end", data: { type: "response_end" } },
            ]);
        });
    });

    describe("scripts", () => {
        it("listScripts follows paginated responses and returns all summaries", async () => {
            http.get
                .mockResolvedValueOnce({
                    items: [{ id: "script-1" }],
                    has_more: true,
                    next_cursor: "page-2",
                })
                .mockResolvedValueOnce({
                    items: [{ id: "script-2" }],
                    has_more: false,
                    next_cursor: null,
                });

            const result = await client.listScripts();

            expect(http.get).toHaveBeenNthCalledWith(1, "/scripts", {
                limit: 100,
            });
            expect(http.get).toHaveBeenNthCalledWith(2, "/scripts", {
                limit: 100,
                cursor: "page-2",
            });
            expect(result).toEqual([
                { id: "script-1" },
                { id: "script-2" },
            ]);
        });

        it("listScripts rejects a repeated cursor instead of returning partial data", async () => {
            http.get.mockResolvedValue({
                items: [{ id: "script-1" }],
                has_more: true,
                next_cursor: "same-cursor",
            });

            await expect(client.listScripts()).rejects.toThrow(
                "repeated a script cursor",
            );
            expect(http.get).toHaveBeenCalledTimes(2);
        });

        it("listScripts rejects has_more without a cursor", async () => {
            http.get.mockResolvedValue({
                items: [],
                has_more: true,
                next_cursor: null,
            });

            await expect(client.listScripts()).rejects.toThrow(
                "without a cursor",
            );
        });

        it("getScript sends GET to /scripts/{id} and encodes the id", async () => {
            const script = { id: "a/b", code: "data.fetch('x')" };
            http.get.mockResolvedValue(script);

            const result = await client.getScript("a/b");

            expect(http.get).toHaveBeenCalledWith(
                `/scripts/${encodeURIComponent("a/b")}`,
            );
            expect(result).toEqual(script);
        });

        // The three write verbs below reach plain REST. They used to be
        // gateway.invokeTool calls against roots-aspen MCP tools, so the viewport
        // depended on an agent-facing tool surface to run, schedule, or delete a
        // script — and read execution ids back out of tool-result *text*.

        it("executeScript submits a script execution and returns the id", async () => {
            http.post.mockResolvedValue({ execution_id: "exec-1" });

            const result = await client.executeScript("script-1");

            expect(http.post).toHaveBeenCalledWith("/executions", {
                params: { type: "script", script_id: "script-1" },
            });
            expect(result).toEqual({ execution_id: "exec-1" });
        });

        it("executeScript omits parameter_overrides when there are none", async () => {
            // The key must be ABSENT, not an empty object: the executor treats a
            // present overrides map as an intent to override.
            http.post.mockResolvedValue({ execution_id: "exec-1" });

            await client.executeScript("script-1", {});

            const body = http.post.mock.calls[0][1] as {
                params: Record<string, unknown>;
            };
            expect(body.params).not.toHaveProperty("parameter_overrides");
        });

        it("executeScript passes parameter_overrides when supplied", async () => {
            http.post.mockResolvedValue({ execution_id: "exec-1" });

            await client.executeScript("script-1", { region: "us-west-2" });

            expect(http.post).toHaveBeenCalledWith("/executions", {
                params: {
                    type: "script",
                    script_id: "script-1",
                    parameter_overrides: { region: "us-west-2" },
                },
            });
        });

        it("setScriptSchedule PATCHes cron + timezone and encodes the id", async () => {
            http.patch.mockResolvedValue({ id: "a/b" });

            await client.setScriptSchedule("a/b", "0 8 * * *", "Europe/Berlin");

            expect(http.patch).toHaveBeenCalledWith(
                `/scripts/${encodeURIComponent("a/b")}/schedule`,
                { cron_schedule: "0 8 * * *", schedule_timezone: "Europe/Berlin" },
            );
        });

        it("setScriptSchedule sends ONLY cron and timezone", async () => {
            // The write carries ONLY cron + timezone now. The old xylem endpoint
            // took a schedule_context and expected_grant_id from the caller,
            // driving a delegation lifecycle from outside the service owning the
            // row; authority is now derived live from the owner's membership.
            http.patch.mockResolvedValue({ id: "script-1" });

            await client.setScriptSchedule("script-1", "0 8 * * *", "UTC");

            const body = http.patch.mock.calls[0][1] as Record<string, unknown>;
            expect(Object.keys(body).sort()).toEqual([
                "cron_schedule",
                "schedule_timezone",
            ]);
        });

        it("setScriptSchedule defaults the timezone to the viewer's", async () => {
            http.patch.mockResolvedValue({ id: "script-1" });

            await client.setScriptSchedule("script-1", "0 8 * * *");

            const body = http.patch.mock.calls[0][1] as {
                schedule_timezone: string;
            };
            expect(body.schedule_timezone).toBe(
                Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC",
            );
        });

        it("setScriptSchedule with a null cron unschedules", async () => {
            // Null cron is the unschedule path — it clears the cron, rather than
            // needing a separate verb. No grant is revoked (authority is derived).
            http.patch.mockResolvedValue({ id: "script-1" });

            await client.setScriptSchedule("script-1", null, "UTC");

            expect(http.patch).toHaveBeenCalledWith(
                "/scripts/script-1/schedule",
                { cron_schedule: null, schedule_timezone: "UTC" },
            );
        });

        it("saveScript POSTs the content to /scripts", async () => {
            // The write is content-only, so it carries no schedule fields: the
            // cron stays with setScriptSchedule (there is no grant to carry).
            http.post.mockResolvedValue({ id: "script-1" });
            const content = {
                id: "script-1",
                name: "Vessel Plan",
                code: "data.sources.ais()",
                description: "Tracks dark vessels",
                params: { alert_threshold: 5 },
                version: "0.2.0",
                provenance: null,
            };

            await client.saveScript(content);

            expect(http.post).toHaveBeenCalledWith("/scripts", content);
        });

        it("deleteScript sends DELETE to /scripts/{id} and encodes the id", async () => {
            http.delete.mockResolvedValue(undefined);

            await client.deleteScript("a/b");

            expect(http.delete).toHaveBeenCalledWith(
                `/scripts/${encodeURIComponent("a/b")}`,
            );
        });
    });

    describe("alerts", () => {
        // listAlerts is the one alert method with real logic — a cursor loop
        // with two throw branches. The sibling methods (getAlertFeed / getAlert
        // / acknowledgeAlert / deleteAlert) are single-call delegations covered
        // by the boundary assertions below.

        it("listAlerts follows paginated responses and returns all summaries", async () => {
            http.get
                .mockResolvedValueOnce({
                    items: [{ id: "alert-1", state: "alarm" }],
                    has_more: true,
                    next_cursor: "page-2",
                })
                .mockResolvedValueOnce({
                    items: [{ id: "alert-2", state: "ok" }],
                    has_more: false,
                    next_cursor: null,
                });

            const result = await client.listAlerts();

            expect(http.get).toHaveBeenNthCalledWith(1, "/alerts", {
                limit: 100,
            });
            expect(http.get).toHaveBeenNthCalledWith(2, "/alerts", {
                limit: 100,
                cursor: "page-2",
            });
            // Items concatenate across pages, in order.
            expect(result).toEqual([
                { id: "alert-1", state: "alarm" },
                { id: "alert-2", state: "ok" },
            ]);
        });

        it("listAlerts tolerates a page with a missing items array", async () => {
            // A malformed/empty page (items absent) must coerce to [] via the
            // `?? []` fallback rather than throwing on the spread.
            http.get.mockResolvedValueOnce({
                has_more: false,
                next_cursor: null,
            });

            const result = await client.listAlerts();

            expect(result).toEqual([]);
        });

        it("listAlerts rejects a repeated cursor instead of returning partial data", async () => {
            http.get.mockResolvedValue({
                items: [{ id: "alert-1", state: "alarm" }],
                has_more: true,
                next_cursor: "same-cursor",
            });

            await expect(client.listAlerts()).rejects.toThrow(
                "repeated an alert cursor",
            );
            expect(http.get).toHaveBeenCalledTimes(2);
        });

        it("listAlerts rejects has_more without a cursor", async () => {
            http.get.mockResolvedValue({
                items: [],
                has_more: true,
                next_cursor: null,
            });

            await expect(client.listAlerts()).rejects.toThrow(
                "without a cursor",
            );
        });

        it("getAlertFeed sends GET to /alerts/feed", async () => {
            const feed = [{ id: "alert-1", state: "alarm" }];
            http.get.mockResolvedValue(feed);

            const result = await client.getAlertFeed();

            expect(http.get).toHaveBeenCalledWith("/alerts/feed");
            expect(result).toEqual(feed);
        });

        it("getAlert sends GET to /alerts/{id} and encodes the id", async () => {
            const alert = { id: "a/b", state: "alarm" };
            http.get.mockResolvedValue(alert);

            const result = await client.getAlert("a/b");

            expect(http.get).toHaveBeenCalledWith(
                `/alerts/${encodeURIComponent("a/b")}`,
            );
            expect(result).toEqual(alert);
        });

        it("acknowledgeAlert POSTs to /alerts/{id}/acknowledge and encodes the id", async () => {
            http.post.mockResolvedValue(undefined);

            await client.acknowledgeAlert("a/b");

            expect(http.post).toHaveBeenCalledWith(
                `/alerts/${encodeURIComponent("a/b")}/acknowledge`,
            );
        });

        it("deleteAlert sends DELETE to /alerts/{id} and encodes the id", async () => {
            http.delete.mockResolvedValue(undefined);

            await client.deleteAlert("a/b");

            expect(http.delete).toHaveBeenCalledWith(
                `/alerts/${encodeURIComponent("a/b")}`,
            );
        });
    });
});
