"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { ApiError } from "@fangorn/core";
import type {
  ToolControlSettings,
  ToolControlUpdateRequest,
} from "@fangorn/core";

type LimitMap = NonNullable<ToolControlUpdateRequest["tool_rate_limits"]>;

/**
 * Platform tool-control hooks — the data layer behind the rate-limit controls
 * in the MCP registry explorer.
 *
 * Every route here is platform-admin gated server-side, so the read hook takes
 * an `enabled` flag the caller derives from `can('platform:admin')`.
 *
 * The settings are revisioned like the LLM routing policy: a PUT that loses
 * the optimistic-concurrency race answers 409, and the mutation hook then
 * invalidates the settings cache ONLY — the re-fetch is how the caller learns
 * the revision moved — and never re-fires the request.
 */
export const TOOL_SETTINGS_KEY = ["tool-admin", "settings"];

/** The current tool controls at their stored revision. */
export function useToolSettings(enabled: boolean) {
  const client = useFangorn();
  return useQuery({
    queryKey: TOOL_SETTINGS_KEY,
    queryFn: () => client.entmoot.getToolSettings(),
    enabled,
    staleTime: 30_000,
  });
}

/**
 * Replace the tool controls.
 *
 * Success seeds the settings cache with the returned document. A 409
 * invalidates the settings cache only.
 */
export function useUpdateToolSettings() {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (request: ToolControlUpdateRequest) =>
      client.entmoot.updateToolSettings(request),
    onSuccess: (updated: ToolControlSettings) => {
      queryClient.setQueryData(TOOL_SETTINGS_KEY, updated);
    },
    onError: (error: unknown) => {
      if (error instanceof ApiError && error.status === 409) {
        queryClient.invalidateQueries({ queryKey: TOOL_SETTINGS_KEY });
      }
    },
  });
}

/** `map` with `key` set to `value`, or removed when `value` is null. */
function withLimit(
  map: LimitMap | undefined,
  key: string,
  value: number | null,
): LimitMap {
  const { [key]: _removed, ...rest } = map ?? {};
  return value === null ? rest : { ...rest, [key]: value };
}

/**
 * Single-purpose writes against the tool controls, for surfaces (the MCP
 * registry explorer) that edit ONE thing at a time rather than a whole draft.
 *
 * Each write is a PUT at the settings revision this hook last read, carrying
 * the unchanged `calls_per_minute` and ONLY the map it changes — an omitted map
 * is retained by the backend, so editing one tool's limit cannot overwrite a
 * server limit another admin just set. A stale
 * revision answers 409; `useUpdateToolSettings` re-fetches the settings and
 * the caller shows `conflict`.
 */
export function useToolLimitEdits(enabled: boolean) {
  const settingsQuery = useToolSettings(enabled);
  const update = useUpdateToolSettings();
  const settings = settingsQuery.data;

  const send = (changes: Partial<ToolControlUpdateRequest>) => {
    if (!settings) return;
    update.mutate({
      expected_revision: settings.revision,
      calls_per_minute: settings.rate_limit.calls_per_minute,
      ...changes,
    });
  };

  return {
    settings,
    isLoading: settingsQuery.isLoading,
    isPending: update.isPending,
    error: update.error,
    reset: update.reset,
    /** Set (or, with null, clear) one tool's per-user limit. */
    setToolLimit: (qualifiedName: string, value: number | null) =>
      send({
        tool_rate_limits: withLimit(
          settings?.tool_rate_limits,
          qualifiedName,
          value,
        ),
      }),
    /** Set (or, with null, clear) one server's per-user limit. */
    setServerLimit: (serverId: string, value: number | null) =>
      send({
        server_rate_limits: withLimit(
          settings?.server_rate_limits,
          serverId,
          value,
        ),
      }),
  };
}
