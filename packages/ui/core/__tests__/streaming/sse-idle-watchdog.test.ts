import { describe, it, expect, vi } from "vitest";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * A stream whose chunks arrive on a controllable schedule. Each entry is
 * [delayMs, text]; the stream stays open after the last chunk unless
 * closeAfter is set.
 */
function timedSSEStream(
    chunks: Array<[number, string]>,
    closeAfter = false,
): ReadableStream<Uint8Array> {
    const encoder = new TextEncoder();
    return new ReadableStream({
        async start(controller) {
            for (const [delay, text] of chunks) {
                await new Promise((r) => setTimeout(r, delay));
                controller.enqueue(encoder.encode(text));
            }
            if (closeAfter) controller.close();
        },
    });
}

function streamResponse(body: ReadableStream<Uint8Array>): Response {
    return {
        ok: true,
        status: 200,
        statusText: "OK",
        body,
        text: vi.fn().mockResolvedValue(""),
    } as unknown as Response;
}

async function importSSE() {
    return import("../../src/streaming/sse.js");
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("streamSSEGet idle watchdog", () => {
    it("throws SSEIdleTimeoutError when the stream goes silent", async () => {
        const { streamSSEGet, SSEIdleTimeoutError } = await importSSE();
        const http = createMockServiceClient();
        // One frame quickly, then silence forever.
        http.fetch.mockResolvedValue(
            streamResponse(
                timedSSEStream([[0, 'event: content\ndata: {"n":1}\n\n']]),
            ),
        );

        const frames: unknown[] = [];
        await expect(async () => {
            for await (const frame of streamSSEGet(http, "/events", undefined, {
                idleTimeoutMs: 50,
            })) {
                frames.push(frame);
            }
        }).rejects.toThrow(SSEIdleTimeoutError);

        expect(frames).toHaveLength(1);
    });

    it("heartbeat comments count as activity and keep the stream alive", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        // Heartbeat comments arrive within the idle window; the data frame
        // lands only after several windows' worth of wall-clock time. The
        // watchdog must NOT fire — bytes are flowing even without frames.
        http.fetch.mockResolvedValue(
            streamResponse(
                timedSSEStream(
                    [
                        [0, ": heartbeat processing\n\n"],
                        [30, ": heartbeat processing\n\n"],
                        [30, ": heartbeat processing\n\n"],
                        [30, 'event: response_end\ndata: {"done":true}\n\n'],
                    ],
                    true,
                ),
            ),
        );

        const frames: Array<{ event: string; data: unknown }> = [];
        for await (const frame of streamSSEGet<{ done: boolean }>(
            http,
            "/events",
            undefined,
            { idleTimeoutMs: 60 },
        )) {
            frames.push(frame);
        }

        // Comments produce no frames but reset the watchdog; the terminal
        // frame arrives intact.
        expect(frames).toEqual([
            { event: "response_end", data: { done: true } },
        ]);
    });

    it("no watchdog when idleTimeoutMs is omitted", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        http.fetch.mockResolvedValue(
            streamResponse(
                timedSSEStream(
                    [[80, 'event: content\ndata: {"late":true}\n\n']],
                    true,
                ),
            ),
        );

        const frames: unknown[] = [];
        for await (const frame of streamSSEGet(http, "/events")) {
            frames.push(frame);
        }
        expect(frames).toHaveLength(1);
    });
});
