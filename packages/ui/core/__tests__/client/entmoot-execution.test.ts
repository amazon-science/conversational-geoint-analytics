import { describe, it, expect, vi, beforeEach } from "vitest";
import { EntmootClient } from "../../src/client/entmoot.js";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function emptyStream(): ReadableStream<Uint8Array> {
    return new ReadableStream({
        start(controller) {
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

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("EntmootClient unified execution API", () => {
    const http = createMockServiceClient();
    let client: EntmootClient;

    beforeEach(() => {
        vi.clearAllMocks();
        client = new EntmootClient(http);
    });

    describe("submitExecution", () => {
        it("posts to /executions with the submission body", async () => {
            const submission = {
                type: "agent",
                chat_id: "chat-1",
                messages: [{ role: "user", content: "hello" }],
            };
            const mockResponse = { execution_id: "exec-abc", status: "accepted" };
            http.post.mockResolvedValue(mockResponse);

            const result = await client.submitExecution(submission as any);

            expect(http.post).toHaveBeenCalledWith("/executions", submission);
            expect(result).toEqual(mockResponse);
        });
    });

    describe("streamExecutionEvents", () => {
        it("constructs correct URL without after param", async () => {
            http.fetch.mockResolvedValue(streamResponse(emptyStream()));

            for await (const _ of client.streamExecutionEvents("exec-123")) {
                /* drain */
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/executions/exec-123/events",
                expect.objectContaining({
                    method: "GET",
                    headers: { Accept: "text/event-stream" },
                }),
            );
        });

        it("appends format and after query params when after is provided", async () => {
            http.fetch.mockResolvedValue(streamResponse(emptyStream()));

            for await (const _ of client.streamExecutionEvents(
                "exec-123",
                undefined,
                42,
            )) {
                /* drain */
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/executions/exec-123/events?format=sse&after=42",
                expect.objectContaining({ method: "GET" }),
            );
        });

        it("encodes special characters in execution ID", async () => {
            http.fetch.mockResolvedValue(streamResponse(emptyStream()));

            for await (const _ of client.streamExecutionEvents("exec/with spaces")) {
                /* drain */
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/executions/exec%2Fwith%20spaces/events",
                expect.anything(),
            );
        });

        it("forwards AbortSignal", async () => {
            http.fetch.mockResolvedValue(streamResponse(emptyStream()));
            const controller = new AbortController();

            for await (const _ of client.streamExecutionEvents(
                "exec-1",
                controller.signal,
            )) {
                /* drain */
            }

            expect(http.fetch).toHaveBeenCalledWith(
                "/executions/exec-1/events",
                expect.objectContaining({ signal: controller.signal }),
            );
        });
    });

    describe("getExecutionStatus", () => {
        it("gets /executions/{id}/status", async () => {
            const mockResponse = {
                execution_id: "exec-9",
                status: "running",
                events_url: "/api/v1/executions/exec-9/events",
            };
            http.get.mockResolvedValue(mockResponse);

            const result = await client.getExecutionStatus("exec-9");

            expect(http.get).toHaveBeenCalledWith("/executions/exec-9/status");
            expect(result).toEqual(mockResponse);
        });

        it("encodes special characters in execution ID", async () => {
            http.get.mockResolvedValue({ status: "completed" });

            await client.getExecutionStatus("id/special chars");

            expect(http.get).toHaveBeenCalledWith(
                "/executions/id%2Fspecial%20chars/status",
            );
        });
    });

    describe("reportUiState", () => {
        it("puts the browser's map state to /executions/{id}/ui-state", async () => {
            http.put.mockResolvedValue(undefined);
            const report = {
                applied_ui_actions: 2,
                state: { maps: [{ viewport_id: "vp-1", layers: [] }] },
            };

            await client.reportUiState("exec/1", report);

            expect(http.put).toHaveBeenCalledWith(
                "/executions/exec%2F1/ui-state",
                report,
            );
        });
    });

    describe("cancelExecution", () => {
        it("posts to /executions/{id}/cancel", async () => {
            const mockResponse = { status: "cancelled" };
            http.post.mockResolvedValue(mockResponse);

            const result = await client.cancelExecution("exec-456");

            expect(http.post).toHaveBeenCalledWith(
                "/executions/exec-456/cancel",
            );
            expect(result).toEqual(mockResponse);
        });

        it("encodes special characters in execution ID", async () => {
            http.post.mockResolvedValue({ status: "cancelled" });

            await client.cancelExecution("id/special chars");

            expect(http.post).toHaveBeenCalledWith(
                "/executions/id%2Fspecial%20chars/cancel",
            );
        });
    });

    describe("submitMapSnapshot", () => {
        it("posts the reply to /executions/{id}/map-snapshots/{requestId}", async () => {
            const accepted = { execution_id: "exec-1", request_id: "r1", delivered: true };
            http.post.mockResolvedValue(accepted);
            const reply = { image_base64: "/9j/AA==", media_type: "image/jpeg" as const, width: 800, height: 500 };

            const result = await client.submitMapSnapshot("exec-1", "r1", reply);

            expect(http.post).toHaveBeenCalledWith(
                "/executions/exec-1/map-snapshots/r1",
                reply,
            );
            expect(result).toEqual(accepted);
        });
    });

});
