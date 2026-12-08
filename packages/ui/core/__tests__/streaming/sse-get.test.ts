import { describe, it, expect, vi } from "vitest";
import { createMockServiceClient } from "../helpers/mock-service-client.js";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function createSSEStream(text: string): ReadableStream<Uint8Array> {
    const encoder = new TextEncoder();
    return new ReadableStream({
        start(controller) {
            controller.enqueue(encoder.encode(text));
            controller.close();
        },
    });
}

function createChunkedSSEStream(chunks: string[]): ReadableStream<Uint8Array> {
    const encoder = new TextEncoder();
    return new ReadableStream({
        start(controller) {
            for (const chunk of chunks) {
                controller.enqueue(encoder.encode(chunk));
            }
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

async function importSSE() {
    return import("../../src/streaming/sse.js");
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("streamSSEGet", () => {
    it("yields a single parsed SSE frame", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        const sseText = 'event: status\ndata: {"state":"running"}\n\n';
        http.fetch.mockResolvedValue(streamResponse(createSSEStream(sseText)));

        const frames: Array<{ event: string; data: unknown }> = [];
        for await (const frame of streamSSEGet(http, "/executions/123/events")) {
            frames.push(frame);
        }

        expect(frames).toHaveLength(1);
        expect(frames[0]).toEqual({
            event: "status",
            data: { state: "running" },
        });
    });

    it("yields multiple frames from a single chunk", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        const sseText =
            'event: step\ndata: {"index":0}\n\n' +
            'event: step\ndata: {"index":1}\n\n' +
            'event: done\ndata: {"ok":true}\n\n';
        http.fetch.mockResolvedValue(streamResponse(createSSEStream(sseText)));

        const frames: Array<{ event: string; data: unknown }> = [];
        for await (const frame of streamSSEGet(http, "/events")) {
            frames.push(frame);
        }

        expect(frames).toHaveLength(3);
        expect(frames[0]).toEqual({ event: "step", data: { index: 0 } });
        expect(frames[1]).toEqual({ event: "step", data: { index: 1 } });
        expect(frames[2]).toEqual({ event: "done", data: { ok: true } });
    });

    it("handles frames split across chunks", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        const chunks = [
            'event: result\ndata: {"val',
            'ue":"hello"}\n\n',
        ];
        http.fetch.mockResolvedValue(
            streamResponse(createChunkedSSEStream(chunks)),
        );

        const frames: Array<{ event: string; data: unknown }> = [];
        for await (const frame of streamSSEGet(http, "/stream")) {
            frames.push(frame);
        }

        expect(frames).toHaveLength(1);
        expect(frames[0]).toEqual({
            event: "result",
            data: { value: "hello" },
        });
    });

    it("throws on non-ok response", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        const resp = {
            ok: false,
            status: 403,
            statusText: "Forbidden",
            text: vi.fn().mockResolvedValue("access denied"),
        } as unknown as Response;
        http.fetch.mockResolvedValue(resp);

        const gen = streamSSEGet(http, "/fail");
        await expect(gen.next()).rejects.toThrow(
            "Stream request failed: 403",
        );
    });

    it("throws when response body is null", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        http.fetch.mockResolvedValue({
            ok: true,
            status: 200,
            body: null,
        } as unknown as Response);

        const gen = streamSSEGet(http, "/nobody");
        await expect(gen.next()).rejects.toThrow("Response body is null");
    });

    it("forwards AbortSignal to fetch", async () => {
        const { streamSSEGet } = await importSSE();
        const http = createMockServiceClient();
        const sseText = 'event: ping\ndata: {"n":1}\n\n';
        http.fetch.mockResolvedValue(streamResponse(createSSEStream(sseText)));

        const controller = new AbortController();
        // Consume the generator
        for await (const _ of streamSSEGet(http, "/abortable", controller.signal)) {
            /* drain */
        }

        expect(http.fetch).toHaveBeenCalledWith("/abortable", {
            method: "GET",
            headers: { Accept: "text/event-stream" },
            signal: controller.signal,
        });
    });
});
