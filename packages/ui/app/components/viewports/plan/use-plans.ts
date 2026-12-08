"use client";

import {
  useQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { useInvalidateOnRefresh } from "@/hooks/use-invalidate-on-refresh";
import { pollUnlessGone } from "@/lib/react-query";
import type { Script, ScriptSummary, ExecutionRecord } from "@fangorn/core";
import { localTimezone } from "./cron-model";

/** How often a launched run's status is re-read while it is still going. */
const followRun = pollUnlessGone(2000);

// Script writes are plain REST on entmoot, which owns the script row.

export const planKeys = {
  all: ["plans"] as const,
  workspace: (workspaceId: string) => [...planKeys.all, workspaceId] as const,
  lists: (workspaceId: string) =>
    [...planKeys.workspace(workspaceId), "list"] as const,
  details: (workspaceId: string) =>
    [...planKeys.workspace(workspaceId), "detail"] as const,
  detail: (workspaceId: string, id: string) =>
    [...planKeys.details(workspaceId), id] as const,
  runs: (workspaceId: string, id: string) =>
    [...planKeys.workspace(workspaceId), "runs", id] as const,
  run: (workspaceId: string, executionId: string) =>
    [...planKeys.workspace(workspaceId), "run", executionId] as const,
  runDetail: (workspaceId: string, executionId: string) =>
    [...planKeys.workspace(workspaceId), "run-detail", executionId] as const,
  preview: (workspaceId: string, datasetId: string) =>
    [...planKeys.workspace(workspaceId), "preview", datasetId] as const,
};

/** Terminal execution statuses — polling stops once a run reaches one. */
const TERMINAL_STATUSES = new Set([
  "completed",
  "failed",
  "cancelled",
  "timed_out",
]);

/**
 * List every script (plans-as-code) in the current workspace.
 */
export function usePlanList() {
  const client = useFangorn();
  const workspaceId = client.workspace;
  useInvalidateOnRefresh(planKeys.all);

  return useQuery({
    queryKey: planKeys.lists(workspaceId ?? ""),
    queryFn: async (): Promise<ScriptSummary[]> => {
      // Normalize at the boundary so every consumer can rely on an array. A
      // `(scripts || [])` guard downstream catches null but NOT a non-array
      // payload, which then throws `.filter is not a function` mid-render.
      const rows = await client.entmoot.listScripts();
      return Array.isArray(rows) ? rows : [];
    },
    enabled: !!workspaceId,
    staleTime: 1000 * 15,
    refetchInterval: 1000 * 15,
  });
}

export function usePlanDetail(scriptId: string | null) {
  const client = useFangorn();
  const workspaceId = client.workspace;
  useInvalidateOnRefresh(planKeys.all);

  return useQuery({
    queryKey: planKeys.detail(workspaceId ?? "", scriptId ?? ""),
    queryFn: async (): Promise<Script> => {
      return client.entmoot.getScript(scriptId!);
    },
    enabled: !!workspaceId && !!scriptId,
    // Poll like the list does: the agent can change a script from CHAT (e.g.
    // "reschedule it to weekdays"), which the viewport cannot know about, and
    // this is where users verify a schedule.
    staleTime: 1000 * 15,
    refetchInterval: pollUnlessGone(1000 * 15),
  });
}

/**
 * The recent run history for a single script (newest first).
 *
 * Backed by entmoot's execution history filtered server-side by script_id (the
 * run-history feed) — the UI just renders time/status/duration/outputs.
 */
export function useScriptRuns(scriptId: string | null, limit = 10) {
  const client = useFangorn();
  const workspaceId = client.workspace;

  return useQuery({
    queryKey: planKeys.runs(workspaceId ?? "", scriptId ?? ""),
    queryFn: async (): Promise<ExecutionRecord[]> => {
      const resp = await client.entmoot.listExecutions({
        scriptId: scriptId!,
        limit,
      });
      return resp.items ?? [];
    },
    enabled: !!workspaceId && !!scriptId,
    staleTime: 1000 * 10,
    refetchInterval: pollUnlessGone(1000 * 10),
  });
}

/**
 * Live status for a single run, polled until it reaches a terminal state.
 *
 * The backend owns the status; this just follows it so the viewport can show
 * "Running…" → "Completed"/"Failed" instead of a stuck "Run started". Polling
 * stops on its own once terminal (no interval left running).
 */
export function useRunStatus(executionId: string | null) {
  const client = useFangorn();
  const workspaceId = client.workspace;

  return useQuery({
    queryKey: planKeys.run(workspaceId ?? "", executionId ?? ""),
    queryFn: async () => client.entmoot.getExecutionStatus(executionId!),
    enabled: !!workspaceId && !!executionId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (status && TERMINAL_STATUSES.has(status)) return false;
      // A gone execution never reports a terminal status — there is no status at
      // all — so keying only on `status` left the fastest poll in the app
      // re-asking every 2s forever. Back it off like every other by-id poll.
      return followRun(query);
    },
  });
}

/** Durable execution detail for a historical run. */
export function useRunDetail(executionId: string | null) {
  const client = useFangorn();
  const workspaceId = client.workspace;

  return useQuery({
    queryKey: planKeys.runDetail(workspaceId ?? "", executionId ?? ""),
    queryFn: async () => client.entmoot.getExecution(executionId!),
    enabled: !!workspaceId && !!executionId,
    staleTime: Number.POSITIVE_INFINITY,
  });
}

/**
 * The rows a produced dataset holds. Enabled only when a dataset is selected, so
 * opening a run never pulls row data the user didn't ask for.
 */
export function useDatasetPreview(datasetId: string | null) {
  const client = useFangorn();
  const workspaceId = client.workspace;

  return useQuery({
    queryKey: planKeys.preview(workspaceId ?? "", datasetId ?? ""),
    queryFn: async () => client.xylem.getDatasetData(datasetId!),
    enabled: !!workspaceId && !!datasetId,
    staleTime: 1000 * 60,
  });
}

/**
 * Run a saved script now (ExecuteScript, submit-and-follow).
 *
 * Submits fire-and-forget (so the UI never blocks on a long run) but returns the
 * `execution_id`, which the caller feeds to {@link useRunStatus} to display the
 * run's real terminal status.
 */
export function useRunScript() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";

  return useMutation({
    mutationFn: async (args: {
      scriptId: string;
      parameterOverrides?: Record<string, unknown>;
    }): Promise<string | null> => {
      const result = await client.entmoot.executeScript(
        args.scriptId,
        args.parameterOverrides,
      );
      return result.execution_id ?? null;
    },
    onSuccess: (_executionId, args) => {
      queryClient.invalidateQueries({
        queryKey: planKeys.runs(workspaceId, args.scriptId),
      });
      queryClient.invalidateQueries({ queryKey: planKeys.lists(workspaceId) });
    },
  });
}

/** Delete a saved script (DeleteScript — takes any schedule with it). */
export function useDeleteScript() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";

  return useMutation({
    mutationFn: async (scriptId: string) => {
      return client.entmoot.deleteScript(scriptId);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: planKeys.workspace(workspaceId),
      });
    },
  });
}

/**
 * Turn a script's schedule OFF (UnscheduleScript) — keeps the script. Nothing
 * is revoked server-side: scheduled authority is derived at run time.
 */
export function useUnscheduleScript() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";

  return useMutation({
    mutationFn: async (scriptId: string) => {
      // A null cron turns the schedule off (no grant to revoke — scheduled
      // authority is derived from the owner's live membership at run time).
      return client.entmoot.setScriptSchedule(scriptId, null);
    },
    onSuccess: (_data, scriptId) => {
      queryClient.invalidateQueries({
        queryKey: planKeys.detail(workspaceId, scriptId),
      });
      queryClient.invalidateQueries({ queryKey: planKeys.lists(workspaceId) });
    },
  });
}

/**
 * Enable or change a script's schedule (ScheduleScript). Passing a cron sets
 * it; the backend stores the owner-derived schedule context and computes
 * next_run_at. Authority is derived live at run time, not a stored grant.
 */
export function useScheduleScript() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";

  return useMutation({
    mutationFn: async (args: {
      scriptId: string;
      cron: string;
      timezone?: string;
    }) => {
      return client.entmoot.setScriptSchedule(
        args.scriptId,
        args.cron,
        // The scheduler evaluates the cron in this zone (entmoot/scheduler.py).
        args.timezone ?? localTimezone(),
      );
    },
    onSuccess: (_data, args) => {
      queryClient.invalidateQueries({
        queryKey: planKeys.detail(workspaceId, args.scriptId),
      });
      queryClient.invalidateQueries({ queryKey: planKeys.lists(workspaceId) });
    },
  });
}

/**
 * Apply the user's parameter edits onto the freshly-read params.
 *
 * `submitted` covers every param the pane RENDERED, edited or not, so sending it
 * as-is is the same wholesale clobber the fresh read exists to prevent: a key
 * the agent added inside the poll window would be dropped, and one it removed
 * resurrected. Only the keys that differ from the rendered copy are the user's
 * intent; the rest of the row belongs to whoever wrote it last.
 */
function mergeParams(
  rendered: Record<string, unknown> | null | undefined,
  submitted: Record<string, unknown>,
  fresh: Record<string, unknown> | null | undefined,
): Record<string, unknown> {
  const merged: Record<string, unknown> = { ...(fresh ?? {}) };
  const before = rendered ?? {};
  for (const [key, value] of Object.entries(submitted)) {
    if (JSON.stringify(value) !== JSON.stringify(before[key])) {
      merged[key] = value;
    }
  }
  return merged;
}

/**
 * Persist a script's parameter defaults.
 *
 * A per-run override reaches only the run it launched; a SCHEDULED run reads the
 * stored params, so changing what a cron will use means writing the row. The
 * schedule is owned by a different endpoint and is untouched.
 */
export function useSaveScriptParams() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";

  return useMutation({
    mutationFn: async (args: {
      script: Script;
      params: Record<string, unknown>;
    }) => {
      // Re-read before writing: the endpoint replaces the whole content, and the
      // agent can edit the code from chat inside the poll window — echoing back
      // the rendered copy would silently revert that edit.
      const fresh = await client.entmoot.getScript(args.script.id);
      const base = fresh ?? args.script;
      return client.entmoot.saveScript({
        id: base.id,
        name: base.name,
        code: base.code,
        description: base.description,
        params: mergeParams(args.script.params, args.params, base.params),
        version: base.version,
        provenance: base.provenance,
      });
    },
    onSuccess: (_data, args) => {
      queryClient.invalidateQueries({
        queryKey: planKeys.detail(workspaceId, args.script.id),
      });
      queryClient.invalidateQueries({ queryKey: planKeys.lists(workspaceId) });
    },
  });
}
