/**
 * Ordered application of agent-emitted UI actions.
 *
 * **Xylem owns validation.** `UIAction` checks dataset existence and spatial
 * capability against hydrated Iceberg metadata, and the sandbox SDK emits a
 * `UIActionEvent` only for the actions Xylem accepted (`sdk/ui.py`). The
 * browser therefore does not re-decide whether an action is legal: doing so
 * duplicated server logic against a stale client cache and vetoed correct
 * actions on just-created datasets while the agent was told they succeeded.
 *
 * One emission path is still unvalidated: the chat executor's auto-surface
 * safety net (`_auto_surface_dataset`) publishes `set_active_dataset` for a
 * dataset the agent created but forgot to plot, without going through
 * `UIAction`. `assumeValidated: false` marks those so they get a metadata
 * lookup here. That check is deliberately **permissive-on-unknown** — it
 * skips only objects positively known to be non-spatial, never on a cache
 * miss or a failed lookup — mirroring `isKnownNonSpatial` in
 * `viewport-slice.ts`.
 *
 * Ordering: SSE delivers actions in order, but metadata lookups are async.
 * A small per-execution promise queue chains each action after the previous
 * one, preserving order without converting the whole event pipeline to
 * async. Queue entries are removed when their execution terminates.
 */

import type { QueryClient } from "@tanstack/react-query";
import type { FangornClient, WorkspaceObject } from "@fangorn/core";
import { isSpatial } from "@fangorn/core";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import { answerMapSnapshotRequest, SNAPSHOT_ACTION } from "@/lib/store/map-snapshot-reply";
import {
  noteUiActionApplied,
  stopUiStateReporting,
} from "@/lib/map/ui-state-reporter";
import { toast } from "@/components/ui/use-toast";
import { queryClient as globalQueryClient } from "@/lib/react-query";

/**
 * Map actions whose params reference a dataset that will be mutated into
 * map state (focus/layers/styles). Mirrors Xylem's `_DATASET_MAP_ACTIONS`.
 */
const DATASET_MAP_ACTIONS = new Set([
  "set_active_dataset",
  "filter_dataset",
  "set_layer_style",
]);

export interface UIActionDeps {
  /** The stream's Fangorn client (used for on-demand metadata lookup). */
  client: FangornClient | null;
  /** Shared React Query client; defaults to the app-global instance. */
  queryClient?: QueryClient;
  /**
   * Whether Xylem already validated this action (true for every action the
   * SDK's `ui` namespace emits). Defaults to true; pass false only for
   * actions synthesized outside the `UIAction` tool — currently just the chat
   * executor's auto-surface net — to opt into the permissive spatial check.
   */
  assumeValidated?: boolean;
  /**
   * The execution that emitted the action. Needed by `capture_map_snapshot`,
   * whose reply is posted back to that execution; `enqueueUIAction` sets it.
   */
  executionId?: string;
}

// Per-execution promise chains. Keyed by execution/response id so batches
// from one execution apply strictly in SSE order.
const actionQueues = new Map<string, Promise<void>>();

/** Whether an execution currently has a UI-action queue entry (test hook). */
export function hasUIActionQueue(executionId: string): boolean {
  return actionQueues.has(executionId);
}

/**
 * Enqueue one UI action for sequential validated application.
 * Returns the promise for this action's completion (useful in tests).
 */
export function enqueueUIAction(
  executionId: string,
  action: string,
  params: Record<string, unknown>,
  deps: UIActionDeps,
): Promise<void> {
  const prev = actionQueues.get(executionId) ?? Promise.resolve();
  const next = prev
    .then(() => applyValidatedUIAction(action, params, { ...deps, executionId }))
    .catch((err) => {
      // One failed action must not wedge the rest of the queue.
      // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
      console.error(`[ui-action] Failed to apply "${action}":`, err);
    })
    // Counted once processed — applied, skipped or failed — so the agent's
    // ui.state() never waits on an action that will not draw; the reported
    // snapshot says what was actually drawn. An action still chained when its
    // execution ended is not reported: the turn is over and nothing reads it.
    .then(() => {
      if (actionQueues.has(executionId)) {
        noteUiActionApplied(executionId, deps.client);
      }
    });
  actionQueues.set(executionId, next);
  return next;
}

/**
 * Drop the queue entry for a terminated execution and stop reporting its map
 * state. Already-chained actions still run to completion; this only releases
 * the map entry.
 */
export function clearUIActionQueue(executionId: string): void {
  actionQueues.delete(executionId);
  stopUiStateReporting(executionId);
}

function warnRejected(description: string): void {
  try {
    toast({
      title: "Map action skipped",
      description,
      duration: 5000,
    });
  } catch (err) {
    console.error("[ui-action] Failed to show warning toast", err);
  }
}

/**
 * Apply a single UI action, ordered behind any earlier action.
 *
 * Nested `batch` actions are processed sequentially through this same
 * function. Actions Xylem already validated (the default) pass straight to
 * `handleUIAction`. Only an action explicitly marked `assumeValidated: false`
 * gets a metadata lookup, and that check is permissive: the map is left
 * unchanged only when the object resolves and is definitively non-spatial. A
 * cache miss or a failed lookup applies the action — the server-side guard
 * remains the authority, and a lagging cache must never veto a legal action.
 */
export async function applyValidatedUIAction(
  action: string,
  params: Record<string, unknown>,
  deps: UIActionDeps,
): Promise<void> {
  if (!action) return;

  // The agent's ui.snapshot(): queued like any action, so the capture shows
  // the map after the show/fit/style actions emitted before it.
  if (action === SNAPSHOT_ACTION) {
    if (deps.executionId) {
      await answerMapSnapshotRequest(deps.executionId, params, deps.client);
    }
    return;
  }

  if (action === "batch") {
    const actions = (params.actions ?? []) as Array<Record<string, unknown>>;
    for (const a of actions) {
      if (!a || typeof a !== "object") continue;
      const subAction = String(a.action ?? "");
      const subParams: Record<string, unknown> = { ...a };
      delete subParams.action;
      if (subAction) {
        await applyValidatedUIAction(subAction, subParams, deps);
      }
    }
    return;
  }

  if (deps.assumeValidated === false && DATASET_MAP_ACTIONS.has(action)) {
    const datasetId = String(params.dataset_id ?? "");
    if (!datasetId) return;

    const queryClient = deps.queryClient ?? globalQueryClient;
    let object: WorkspaceObject | null = null;
    try {
      // Same query key + fetcher as useWorkspaceObject(): resolves from the
      // shared cache when fresh, otherwise fetches and populates it — so a
      // newly-created spatial object can be resolved on demand.
      object = await queryClient.fetchQuery({
        // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
        queryKey: ["workspace-object", datasetId],
        queryFn: () => {
          if (!deps.client) {
            throw new Error("No Fangorn client available for metadata lookup");
          }
          return deps.client.xylem.getWorkspaceObject(datasetId);
        },
        staleTime: 60_000,
        retry: false,
      });
    } catch (err) {
      // Unknown, not invalid: apply the action and let the server stay
      // authoritative rather than dropping a possibly-legal effect.
      console.warn(
        // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
        `[ui-action] Metadata lookup failed for dataset ${datasetId}:`,
        err,
      );
      object = null;
    }

    if (object && !isSpatial(object)) {
      warnRejected(
        `"${object.title || datasetId}" has no spatial data, so the map was not changed.`,
      );
      return;
    }
  }

  handleUIAction({ action, params });
}
