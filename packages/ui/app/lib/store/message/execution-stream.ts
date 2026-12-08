import type { FangornClient, StreamingEvent } from "@fangorn/core";

import { STREAM_IDLE_TIMEOUT_MS } from "./sse-abort";

const MAX_RECONNECTS = 5;
const TERMINAL_STATUSES = ["completed", "failed", "cancelled", "timed_out"];

export interface ConsumeExecutionStreamOptions {
  client: FangornClient;
  executionId: string;
  signal: AbortSignal;
  /** Highest sequence already handled; the stream resumes after it. */
  fromSequence?: number;
  /** Called for every event. A throw is logged and the stream continues. */
  onEvent: (event: StreamingEvent) => void;
}

/**
 * True for the LEAD execution's terminal event.
 *
 * A worker sub-stream (#609) publishes its error/response_end carrying the
 * lead's response_id but its own source_id; a worker failure must not end
 * the lead's stream before the lead's real response_end. Lead terminals
 * have no source_id.
 */
export function isLeadTerminalEvent(event: StreamingEvent | undefined): boolean {
  return (
    !!event &&
    !event.source_id &&
    (event.type === "response_end" || event.type === "error")
  );
}

/** Run an event handler; a throw is logged and swallowed, never propagated. */
export function handleGuarded(
  onEvent: (event: StreamingEvent) => void,
  event: StreamingEvent,
): void {
  try {
    onEvent(event);
  } catch (handlerError) {
    // One malformed event must not kill the stream — the agent is still
    // producing. Log and keep consuming.
    console.error("Streaming event handler failed:", handlerError, event);
  }
}

/**
 * Consume an execution's SSE stream until its terminal event, reconnecting
 * on drops.
 *
 * A dropped SSE connection (proxy timeout, worker restart, network blip)
 * surfaces as a CLEAN generator end — indistinguishable from completion —
 * while the agent keeps working server-side. So: only stop on a terminal
 * event, an abort, or exhausted reconnects; otherwise re-attach from the last
 * seen sequence (the server replays the Valkey buffer from there).
 *
 * Two defenses make the loop self-healing against any stream-killer:
 * 1. Idle watchdog: the server heartbeats every ~15s, so a stream silent
 *    beyond STREAM_IDLE_TIMEOUT_MS is dead even if the socket never errors —
 *    abort the read and reconnect proactively.
 * 2. Liveness check: on every drop, ask /executions/{id}/status. While the
 *    execution is verifiably alive the reconnect budget never exhausts; once
 *    it's terminal, replay the buffer instead of reconnecting so the final
 *    events aren't lost.
 *
 * Args:
 *   options: The client, execution, abort signal, starting sequence and the
 *     per-event handler.
 *
 * Returns:
 *   Whether a terminal event (or the terminal buffer replay) was reached.
 *
 * Raises:
 *   DOMException: An AbortError when `signal` aborts mid-stream.
 */
export async function consumeExecutionStream({
  client,
  executionId,
  signal,
  fromSequence = -1,
  onEvent,
}: ConsumeExecutionStreamOptions): Promise<{ sawTerminal: boolean }> {
  let lastSeq = fromSequence;
  let sawTerminal = false;
  let reconnects = 0;

  while (!sawTerminal && !signal.aborted) {
    try {
      const stream = client.entmoot.streamExecutionEvents(
        executionId,
        signal,
        lastSeq >= 0 ? lastSeq : undefined,
        { idleTimeoutMs: STREAM_IDLE_TIMEOUT_MS },
      );

      for await (const frame of stream) {
        handleGuarded(onEvent, frame.data);
        if (typeof frame.data?.sequence === "number") {
          lastSeq = Math.max(lastSeq, frame.data.sequence);
          // Progress resets the reconnect budget — only give up on a
          // connection that dies repeatedly WITHOUT delivering anything.
          reconnects = 0;
        }
        if (isLeadTerminalEvent(frame.data)) {
          sawTerminal = true;
        }
      }
    } catch (streamError) {
      // A mid-stream network/proxy failure is a reconnect case, not a
      // generation failure — the agent is still working server-side.
      if (
        streamError instanceof DOMException &&
        streamError.name === "AbortError"
      ) {
        throw streamError;
      }
      console.warn(
        `SSE stream for ${executionId} errored mid-stream (last seq ${lastSeq}):`,
        streamError,
      );
    }

    if (sawTerminal || signal.aborted) break;

    // Health check before burning reconnect budget: a drop during a long
    // silent tool call delivers zero new events per attempt, so progress
    // alone can't distinguish "agent still working" from "execution dead".
    // The status endpoint can.
    let executionAlive: boolean | null = null;
    try {
      const status = await client.entmoot.getExecutionStatus(executionId);
      executionAlive = !TERMINAL_STATUSES.includes(status.status);
    } catch {
      // Status unreachable — fall back to the plain reconnect budget.
    }

    if (executionAlive === false) {
      // Execution finished while we were disconnected. Replay the tail of
      // the buffer once so the terminal event reaches the handlers, then
      // stop — reconnecting to a terminal stream is pointless.
      try {
        const events = await client.entmoot.resumeExecutionEvents(
          executionId,
          lastSeq >= 0 ? lastSeq : undefined,
        );
        for (const event of events) {
          handleGuarded(onEvent, event);
        }
      } catch (replayError) {
        console.error(
          `Final buffer replay for ${executionId} failed:`,
          replayError,
        );
      }
      sawTerminal = true;
      break;
    }

    if (executionAlive === true) {
      // Verifiably still running — never give up on a live execution.
      reconnects = 0;
    } else {
      reconnects += 1;
      if (reconnects > MAX_RECONNECTS) {
        console.error(
          `SSE stream for ${executionId} dropped ${MAX_RECONNECTS} times without progress — giving up (resume on next chat load)`,
        );
        break;
      }
    }
    console.warn(
      `SSE stream for ${executionId} ended without a terminal event ` +
        `(last seq ${lastSeq}) — reconnecting (attempt ${reconnects})`,
    );
    await new Promise((r) =>
      setTimeout(r, Math.min(1000 * (reconnects + 1), 5000)),
    );
  }

  return { sawTerminal };
}
