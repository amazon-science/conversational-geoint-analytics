/**
 * Browser side of the map-state report (flow: Entmoot's
 * `domain/models/map_state.py`).
 *
 * Counts each processed `ui_action` of an execution and, while it runs, sends
 * the current map snapshot to `PUT /executions/{id}/ui-state` after every
 * change settles (debounced), one report in flight at a time. Stops when the
 * execution ends (`stopUiStateReporting`).
 */

import type { FangornClient } from "@fangorn/core";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useMapRuntimeStore } from "@/lib/map/map-runtime-store";
import { buildMapStateSnapshot } from "@/lib/map/map-state-snapshot";

/** Coalesces a burst of store changes (a fit animation) into one report. */
export const UI_STATE_REPORT_DEBOUNCE_MS = 300;

interface Tracked {
  applied: number;
  client: FangornClient;
  timer: ReturnType<typeof setTimeout> | null;
  /** The last report sent, so an unchanged state is not re-sent. */
  lastSent: string;
  /** A report is in flight; the next waits so reports land in order. */
  inFlight: boolean;
  /** The maps changed while a report was in flight: send the latest after. */
  dirty: boolean;
}

const tracked = new Map<string, Tracked>();
let unsubscribe: (() => void) | null = null;

function send(executionId: string): void {
  const entry = tracked.get(executionId);
  if (!entry) return;
  entry.timer = null;
  if (entry.inFlight) {
    // One report at a time per execution, so an older one can never land
    // after a newer one and overwrite it.
    entry.dirty = true;
    return;
  }
  const report = {
    applied_ui_actions: entry.applied,
    state: buildMapStateSnapshot(),
  };
  const body = JSON.stringify(report);
  if (body === entry.lastSent) return;
  entry.lastSent = body;
  entry.inFlight = true;
  entry.client.entmoot
    .reportUiState(executionId, report)
    .catch((err: unknown) => {
      // Best-effort: the agent falls back to the state sent with the turn and
      // is told it may be out of date.
      console.warn(`[ui-state] Report for ${executionId} failed:`, err);
    })
    .finally(() => {
      entry.inFlight = false;
      if (entry.dirty && tracked.get(executionId) === entry) {
        entry.dirty = false;
        send(executionId);
      }
    });
}

function schedule(executionId: string): void {
  const entry = tracked.get(executionId);
  if (!entry) return;
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = setTimeout(() => send(executionId), UI_STATE_REPORT_DEBOUNCE_MS);
}

function onMapsChanged(): void {
  for (const id of tracked.keys()) schedule(id);
}

function ensureSubscribed(): void {
  if (unsubscribe) return;
  const offLayout = useViewportStore.subscribe(onMapsChanged);
  const offRuntime = useMapRuntimeStore.subscribe(onMapsChanged);
  unsubscribe = () => {
    offLayout();
    offRuntime();
  };
}

/**
 * Count one processed UI action of `executionId` and report the resulting map.
 *
 * @param executionId - The execution whose action the browser just applied.
 * @param client - The stream's client, used to send the report.
 */
export function noteUiActionApplied(
  executionId: string,
  client: FangornClient | null,
): void {
  if (!client) return;
  let entry = tracked.get(executionId);
  if (!entry) {
    entry = {
      applied: 0,
      client,
      timer: null,
      lastSent: "",
      inFlight: false,
      dirty: false,
    };
    tracked.set(executionId, entry);
    ensureSubscribed();
  }
  entry.applied += 1;
  schedule(executionId);
}

/** Stop reporting for an execution that ended. */
export function stopUiStateReporting(executionId: string): void {
  const entry = tracked.get(executionId);
  if (!entry) return;
  if (entry.timer) clearTimeout(entry.timer);
  tracked.delete(executionId);
  if (tracked.size === 0 && unsubscribe) {
    unsubscribe();
    unsubscribe = null;
  }
}

/** Applied-action count for an execution (test hook). */
export function appliedUiActionCount(executionId: string): number {
  return tracked.get(executionId)?.applied ?? 0;
}
