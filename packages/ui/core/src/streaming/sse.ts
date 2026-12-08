/**
 * SSE (Server-Sent Events) streaming client.
 *
 * Provides an async generator interface for consuming SSE streams.
 * Framework-agnostic — works in any JS runtime with fetch and ReadableStream.
 */

import type { StreamingEvent } from "../types/streaming";
import type { ServiceClient } from "../client/http";

/**
 * A parsed SSE frame containing event type and data.
 */
export interface StreamEvent {
    event: string;
    data: StreamingEvent;
}

/**
 * A generic parsed SSE frame — data typed by the caller.
 */
export interface SSEFrame<T = unknown> {
    event: string;
    data: T;
}

// ---------------------------------------------------------------------------
// Generic SSE streaming
// ---------------------------------------------------------------------------

/**
 * Thrown when an SSE connection delivers no bytes (not even heartbeat
 * comments) for longer than the configured idle window. The server emits a
 * keepalive comment every ~15s, so silence beyond the window means the
 * connection is dead even though the socket never errored — callers should
 * treat this as a reconnect signal, not a failure.
 */
export class SSEIdleTimeoutError extends Error {
    constructor(idleTimeoutMs: number) {
        super(
            `SSE stream idle for ${idleTimeoutMs}ms — no data or heartbeat; ` +
                "presuming the connection dead",
        );
        this.name = "SSEIdleTimeoutError";
    }
}

export interface StreamSSEOptions {
    /**
     * Watchdog: max silence (in ms) between received chunks before the
     * stream is presumed dead. Heartbeat comments count as activity.
     * Omit to wait indefinitely.
     */
    idleTimeoutMs?: number;
}

/**
 * Parse raw SSE text into individual frames.
 *
 * SSE format:
 *   event: <type>\n
 *   data: <json>\n
 *   \n
 */
function parseSSEFrames(
    text: string,
): Array<{ event: string; data: string }> {
    const frames: Array<{ event: string; data: string }> = [];
    const blocks = text.split("\n\n");

    for (const block of blocks) {
        if (!block.trim()) continue;

        let event = "message";
        const dataLines: string[] = [];

        const lines = block.split("\n");
        for (const line of lines) {
            if (line.startsWith("event:")) {
                event = line.slice(6).trim();
            } else if (line.startsWith("data:")) {
                dataLines.push(line.slice(5).trim());
            }
        }

        const data = dataLines.join("\n");

        if (data) {
            frames.push({ event, data });
        }
    }

    return frames;
}

async function* consumeSSEResponse<T>(
    response: Response,
    options?: StreamSSEOptions,
): AsyncGenerator<SSEFrame<T>, void, undefined> {
    if (!response.ok) {
        const errorText = await response
            .text()
            .catch(() => response.statusText);
        throw new Error(
            `Stream request failed: ${response.status} ${errorText}`,
        );
    }

    const reader = response.body?.getReader();
    if (!reader) {
        throw new Error("Response body is null — streaming not supported");
    }

    const decoder = new TextDecoder();
    let buffer = "";
    const idleTimeoutMs = options?.idleTimeoutMs;

    try {
        while (true) {
            const { done, value } = idleTimeoutMs
                ? await readWithIdleWatchdog(reader, idleTimeoutMs)
                : await reader.read();

            if (done) {
                if (buffer.trim()) {
                    yield* emitTypedFrames<T>(buffer);
                }
                break;
            }

            buffer += decoder.decode(value, { stream: true });

            const frameEnd = buffer.lastIndexOf("\n\n");
            if (frameEnd === -1) continue;

            const complete = buffer.slice(0, frameEnd + 2);
            buffer = buffer.slice(frameEnd + 2);

            yield* emitTypedFrames<T>(complete);
        }
    } finally {
        reader.releaseLock();
    }
}

/**
 * Race a chunk read against the idle watchdog. The read stays pending
 * across timer rejections only until it loses the race — cancelling the
 * reader on timeout tears the connection down so a retried read cannot
 * observe the stream twice.
 */
async function readWithIdleWatchdog(
    reader: ReadableStreamDefaultReader<Uint8Array>,
    idleTimeoutMs: number,
): Promise<ReadableStreamReadResult<Uint8Array>> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
        return await Promise.race([
            reader.read(),
            new Promise<never>((_, reject) => {
                timer = setTimeout(
                    () => reject(new SSEIdleTimeoutError(idleTimeoutMs)),
                    idleTimeoutMs,
                );
            }),
        ]);
    } catch (err) {
        if (err instanceof SSEIdleTimeoutError) {
            reader.cancel().catch(() => {});
        }
        throw err;
    } finally {
        if (timer !== undefined) clearTimeout(timer);
    }
}

/**
 * GET-based SSE stream consumer.
 */
export async function* streamSSEGet<T = unknown>(
    http: ServiceClient,
    url: string,
    signal?: AbortSignal,
    options?: StreamSSEOptions,
): AsyncGenerator<SSEFrame<T>, void, undefined> {
    const response = await http.fetch(url, {
        method: "GET",
        headers: { Accept: "text/event-stream" },
        signal,
    });
    yield* consumeSSEResponse<T>(response, options);
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function* emitTypedFrames<T>(
    text: string,
): Generator<SSEFrame<T>, void, undefined> {
    const frames = parseSSEFrames(text);
    for (const frame of frames) {
        try {
            const data = JSON.parse(frame.data) as T;
            yield { event: frame.event, data };
        } catch {
            console.warn("Failed to parse SSE frame data:", frame.data);
        }
    }
}
