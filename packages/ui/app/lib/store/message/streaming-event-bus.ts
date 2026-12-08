/**
 * StreamingEventBus — lightweight pub/sub for streaming events.
 *
 * Every deduplicated event that passes through handleStreamingEvent()
 * is broadcast here. Subscribers (e.g. plugins via PluginContext.on.event())
 * can listen by event type or receive all events.
 *
 * This is intentionally minimal — no buffering, no replay, no persistence.
 * Events are fire-and-forget; if nobody is listening, nothing happens.
 */

import type { StreamingEvent } from "@/lib/services/streaming-types";

type EventHandler = (event: StreamingEvent) => void;

/** Listeners keyed by event type. The special key "*" receives all events. */
const listeners = new Map<string, Set<EventHandler>>();

/**
 * Subscribe to streaming events of a specific type.
 * Use type "*" to subscribe to all events.
 *
 * Returns an unsubscribe function.
 */
export function onStreamingEvent(
    type: string,
    handler: EventHandler,
): () => void {
    let handlers = listeners.get(type);
    if (!handlers) {
        handlers = new Set();
        listeners.set(type, handlers);
    }
    handlers.add(handler);

    return () => {
        handlers!.delete(handler);
        if (handlers!.size === 0) {
            listeners.delete(type);
        }
    };
}

/**
 * Emit a streaming event to all matching subscribers.
 *
 * Called from handleStreamingEvent() after deduplication and sequence checks,
 * so subscribers receive the same filtered event stream as the message store.
 */
export function emitStreamingEvent(event: StreamingEvent): void {
    const typed = listeners.get(event.type);
    if (typed) {
        for (const handler of typed) {
            try {
                handler(event);
            } catch (err) {
                console.error(
                    `[StreamingEventBus] Error in ${event.type} handler:`,
                    err,
                );
            }
        }
    }

    const wildcard = listeners.get("*");
    if (wildcard) {
        for (const handler of wildcard) {
            try {
                handler(event);
            } catch (err) {
                console.error(
                    "[StreamingEventBus] Error in wildcard handler:",
                    err,
                );
            }
        }
    }
}
