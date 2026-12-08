import type { FangornClient } from "@fangorn/core";

// Idle watchdog window for execution SSE streams: 3x the server heartbeat
// interval (15s, HEARTBEAT_INTERVAL in entmoot's SSE routes), tolerating two
// lost/late heartbeats before declaring the connection dead. A healthy stream
// always carries heartbeat bytes within this window.
export const STREAM_IDLE_TIMEOUT_MS = 45_000;

/**
 * Lifecycle phase of a chat's stream control.
 *
 * - submitting: submitExecution is in flight; no execution id exists yet.
 * - streaming:  the execution id is known and the SSE stream is consumed.
 * - cancelling: a cancel request was sent; SSE stays open until the
 *   authoritative response_end(status="cancelled") arrives.
 * - terminal:   a terminal event/status was observed for this execution.
 */
export type StreamPhase = "submitting" | "streaming" | "cancelling" | "terminal";

export interface StreamControl {
  client: FangornClient;
  abortController: AbortController;
  /** null until submitExecution returns the real execution id. */
  executionId: string | null;
  phase: StreamPhase;
  /**
   * Stop was pressed before the execution id existed. The submission-return
   * path consumes this flag and cancels the real execution immediately.
   */
  cancelRequested: boolean;
}

/** Registration shape — phase/cancelRequested default for existing callers. */
export interface StreamControlInit {
  client: FangornClient;
  abortController: AbortController;
  executionId: string | null;
  phase?: StreamPhase;
  cancelRequested?: boolean;
}

const activeStreams = new Map<string, StreamControl>();

export function getStreamControl(chatId: string): StreamControl | null {
  return activeStreams.get(chatId) ?? null;
}

export function setStreamControl(
  chatId: string,
  control: StreamControlInit,
): void {
  activeStreams.set(chatId, {
    phase: "streaming",
    cancelRequested: false,
    ...control,
  });
}

/**
 * Merge a patch into the chat's EXISTING control (same object identity), so
 * references captured earlier (e.g. by a Stop click during submission) see
 * the update. Returns the updated control, or null when none is registered.
 */
export function updateStreamControl(
  chatId: string,
  patch: Partial<Omit<StreamControl, "client">>,
): StreamControl | null {
  const existing = activeStreams.get(chatId);
  if (!existing) return null;
  Object.assign(existing, patch);
  return existing;
}

/**
 * Remove the chat's stream control.
 *
 * When `expected` is given this is a compare-and-clear: the entry is removed
 * only if it still belongs to the finishing stream (same AbortController or
 * same execution id). An old stream's finalizer can therefore never delete a
 * replacement stream's control.
 */
export function clearStreamControl(
  chatId: string,
  expected?: { abortController?: AbortController; executionId?: string },
): void {
  if (expected) {
    const existing = activeStreams.get(chatId);
    if (!existing) return;
    const matchesController =
      expected.abortController !== undefined &&
      existing.abortController === expected.abortController;
    const matchesExecution =
      expected.executionId !== undefined &&
      existing.executionId === expected.executionId;
    if (!matchesController && !matchesExecution) return;
  }
  activeStreams.delete(chatId);
}

export function getAllActiveStreams(): Map<string, StreamControl> {
  return activeStreams;
}

export function setCurrentAbortController(
  controller: AbortController | null,
): void {
  if (controller) {
    const client = getCurrentClient();
    if (!client) return;
    activeStreams.set("__legacy__", {
      abortController: controller,
      executionId: getCurrentExecutionId(),
      phase: "streaming",
      cancelRequested: false,
      client,
    });
  } else {
    activeStreams.delete("__legacy__");
  }
}

export function getCurrentExecutionId(): string | null {
  const first = activeStreams.values().next().value;
  return first?.executionId ?? null;
}

export function setCurrentExecutionId(id: string | null): void {
  const legacy = activeStreams.get("__legacy__");
  if (legacy && id) {
    legacy.executionId = id;
  }
}

export function getCurrentClient(): FangornClient | null {
  const first = activeStreams.values().next().value;
  return first?.client ?? null;
}

export function setCurrentClient(client: FangornClient | null): void {
  const legacy = activeStreams.get("__legacy__");
  if (legacy && client) {
    legacy.client = client;
  }
}

export function clearStreamState(): void {
  activeStreams.clear();
}
