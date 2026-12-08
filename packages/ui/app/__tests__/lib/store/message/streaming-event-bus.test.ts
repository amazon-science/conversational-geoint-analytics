/**
 * Behavioral contract of lib/store/message/streaming-event-bus.ts
 *
 * CONTRACT (derived from exports and call sites — handleStreamingEvent in
 * message-handlers.ts calls emitStreamingEvent; plugins subscribe via
 * onStreamingEvent through PluginContext.on.event()):
 *
 * - onStreamingEvent(type, handler) registers a handler for events whose
 *   `type` matches exactly; the special type "*" receives every event.
 * - onStreamingEvent returns an unsubscribe function; after calling it the
 *   handler receives no further events.
 * - The same handler registered once is invoked once per matching emit
 *   (Set semantics — double-registering the identical function does not
 *   double-deliver).
 * - emitStreamingEvent(event) delivers the event object itself (same
 *   reference) to all type-matched handlers AND all wildcard handlers;
 *   handlers for other types are not invoked.
 * - A throwing handler must not prevent delivery to the remaining handlers
 *   (type-specific or wildcard), and must not propagate to the emitter.
 * - Emitting with no listeners at all is a silent no-op (fire-and-forget).
 * - Unsubscribing one handler must not affect other handlers of the same
 *   type; unsubscribing twice is safe.
 */

import {
  onStreamingEvent,
  emitStreamingEvent,
} from "@/lib/store/message/streaming-event-bus";
import type { StreamingEvent } from "@/lib/services/streaming-types";

const makeEvent = (type: string, extra: Record<string, unknown> = {}) =>
  ({ type, response_id: "resp-1", ...extra }) as unknown as StreamingEvent;

describe("streaming-event-bus", () => {
  // Track unsubscribers so a failing test can't leak listeners into the next
  const subscriptions: Array<() => void> = [];
  const subscribe = (type: string, handler: (e: StreamingEvent) => void) => {
    const unsub = onStreamingEvent(type, handler);
    subscriptions.push(unsub);
    return unsub;
  };

  afterEach(() => {
    while (subscriptions.length) subscriptions.pop()!();
    jest.restoreAllMocks();
  });

  it("delivers events to handlers registered for that exact type", () => {
    const received: StreamingEvent[] = [];
    subscribe("content", (e) => received.push(e));

    const event = makeEvent("content", { content: "hello" });
    emitStreamingEvent(event);

    expect(received).toHaveLength(1);
    // Same object reference — the bus must not clone or transform events
    expect(received[0]).toBe(event);
  });

  it("does not deliver events to handlers of a different type", () => {
    const received: StreamingEvent[] = [];
    subscribe("tool_call", (e) => received.push(e));

    emitStreamingEvent(makeEvent("content"));

    expect(received).toHaveLength(0);
  });

  it('delivers every event to "*" wildcard handlers', () => {
    const received: string[] = [];
    subscribe("*", (e) => received.push(e.type));

    emitStreamingEvent(makeEvent("content"));
    emitStreamingEvent(makeEvent("response_end"));

    expect(received).toEqual(["content", "response_end"]);
  });

  it("delivers to both the typed handler and the wildcard handler for one emit", () => {
    const calls: string[] = [];
    subscribe("content", () => calls.push("typed"));
    subscribe("*", () => calls.push("wildcard"));

    emitStreamingEvent(makeEvent("content"));

    expect(calls).toEqual(["typed", "wildcard"]);
  });

  it("stops delivering after unsubscribe", () => {
    const received: StreamingEvent[] = [];
    const unsub = subscribe("content", (e) => received.push(e));

    emitStreamingEvent(makeEvent("content"));
    unsub();
    emitStreamingEvent(makeEvent("content"));

    expect(received).toHaveLength(1);
  });

  it("unsubscribing one handler leaves other handlers of the same type active", () => {
    const a: StreamingEvent[] = [];
    const b: StreamingEvent[] = [];
    const unsubA = subscribe("content", (e) => a.push(e));
    subscribe("content", (e) => b.push(e));

    unsubA();
    emitStreamingEvent(makeEvent("content"));

    expect(a).toHaveLength(0);
    expect(b).toHaveLength(1);
  });

  it("unsubscribing twice is a safe no-op", () => {
    const received: StreamingEvent[] = [];
    const unsubA = subscribe("content", (e) => received.push(e));
    const keep: StreamingEvent[] = [];
    subscribe("content", (e) => keep.push(e));

    unsubA();
    expect(() => unsubA()).not.toThrow();

    emitStreamingEvent(makeEvent("content"));
    expect(received).toHaveLength(0);
    expect(keep).toHaveLength(1);
  });

  it("registering the identical handler twice delivers once per emit (Set semantics)", () => {
    let count = 0;
    const handler = () => {
      count += 1;
    };
    subscribe("content", handler);
    subscribe("content", handler);

    emitStreamingEvent(makeEvent("content"));

    expect(count).toBe(1);
  });

  it("a throwing typed handler does not block later typed handlers or wildcard handlers", () => {
    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
    const delivered: string[] = [];
    subscribe("content", () => {
      throw new Error("boom");
    });
    subscribe("content", () => delivered.push("typed-2"));
    subscribe("*", () => delivered.push("wildcard"));

    expect(() => emitStreamingEvent(makeEvent("content"))).not.toThrow();
    expect(delivered).toEqual(["typed-2", "wildcard"]);
    expect(errorSpy).toHaveBeenCalled();
  });

  it("a throwing wildcard handler does not block other wildcard handlers and does not propagate", () => {
    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
    const delivered: string[] = [];
    subscribe("*", () => {
      throw new Error("wildcard boom");
    });
    subscribe("*", () => delivered.push("wildcard-2"));

    expect(() => emitStreamingEvent(makeEvent("status"))).not.toThrow();
    expect(delivered).toEqual(["wildcard-2"]);
    expect(errorSpy).toHaveBeenCalled();
  });

  it("emitting with no listeners is a silent no-op", () => {
    expect(() => emitStreamingEvent(makeEvent("nobody-listens"))).not.toThrow();
  });

  it("after full unsubscribe, re-subscribing the same type works again (listener map cleanup)", () => {
    const first: StreamingEvent[] = [];
    const unsub = subscribe("content", (e) => first.push(e));
    unsub();

    const second: StreamingEvent[] = [];
    subscribe("content", (e) => second.push(e));
    emitStreamingEvent(makeEvent("content"));

    expect(first).toHaveLength(0);
    expect(second).toHaveLength(1);
  });
});
