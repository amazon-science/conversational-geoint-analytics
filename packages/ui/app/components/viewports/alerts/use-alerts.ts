"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { useInvalidateOnRefresh } from "@/hooks/use-invalidate-on-refresh";
import { pollUnlessGone } from "@/lib/react-query";
import type { Alert, AlertSummary } from "@fangorn/core";

// The alerts surface is read-mostly: a script declares state (never the UI), so
// the only mutations here are the per-user dismiss and an outright delete. All
// data comes from plain entmoot REST — the same access pattern as the scripts
// viewport — not MCP tool calls.

export const alertKeys = {
  all: ["alerts"] as const,
  lists: () => [...alertKeys.all, "list"] as const,
  list: (workspaceId: string) => [...alertKeys.lists(), workspaceId] as const,
  feed: (workspaceId: string) => [...alertKeys.all, "feed", workspaceId] as const,
  detail: (alertId: string) => [...alertKeys.all, "detail", alertId] as const,
};

/** The alert wall — every alert in the workspace, alarming first. */
export function useAlertList() {
  const client = useFangorn();
  const workspaceId = client.workspace;
  useInvalidateOnRefresh(alertKeys.all);

  return useQuery({
    queryKey: alertKeys.list(workspaceId ?? ""),
    queryFn: async (): Promise<AlertSummary[]> => {
      const rows = await client.entmoot.listAlerts();
      return Array.isArray(rows) ? rows : [];
    },
    enabled: !!workspaceId,
    staleTime: 1000 * 15,
    refetchInterval: 1000 * 15,
  });
}

/** The caller's notification feed — undismissed alarming alerts. */
export function useAlertFeed() {
  const client = useFangorn();
  const workspaceId = client.workspace;
  useInvalidateOnRefresh(alertKeys.all);

  return useQuery({
    queryKey: alertKeys.feed(workspaceId ?? ""),
    queryFn: async (): Promise<AlertSummary[]> => {
      const rows = await client.entmoot.getAlertFeed();
      return Array.isArray(rows) ? rows : [];
    },
    enabled: !!workspaceId,
    staleTime: 1000 * 15,
    refetchInterval: 1000 * 15,
  });
}

/** One alert with its evidence — the card's "why is this alarming?" view. */
export function useAlertDetail(alertId: string | null) {
  const client = useFangorn();
  useInvalidateOnRefresh(alertKeys.all);

  return useQuery({
    queryKey: alertKeys.detail(alertId ?? ""),
    queryFn: async (): Promise<Alert> => {
      return client.entmoot.getAlert(alertId as string);
    },
    enabled: !!alertId,
    // Poll like the list does: state is declared by runs the viewport cannot
    // see, so an open pane has no other way to follow a state change.
    staleTime: 1000 * 15,
    refetchInterval: pollUnlessGone(1000 * 15),
  });
}

/**
 * Dismiss an alert from the caller's feed. Optimistic: the feed drops it on
 * click, so the bell count updates immediately; a failure re-fetches it back.
 */
export function useAcknowledgeAlert() {
  const client = useFangorn();
  const queryClient = useQueryClient();
  const workspaceId = client.workspace ?? "";
  const feedKey = alertKeys.feed(workspaceId);

  return useMutation({
    mutationFn: async (alertId: string) => {
      await client.entmoot.acknowledgeAlert(alertId);
    },
    onMutate: async (alertId) => {
      await queryClient.cancelQueries({ queryKey: feedKey });
      const previous = queryClient.getQueryData<AlertSummary[]>(feedKey);
      queryClient.setQueryData<AlertSummary[]>(feedKey, (old) =>
        (old ?? []).filter((a) => a.id !== alertId),
      );
      return { previous };
    },
    onError: (_err, _alertId, context) => {
      if (context?.previous) {
        queryClient.setQueryData(feedKey, context.previous);
      }
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: alertKeys.feed(workspaceId) });
    },
  });
}

/** Delete an alert outright (reappears if its script still declares it). */
export function useDeleteAlert() {
  const client = useFangorn();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (alertId: string) => {
      await client.entmoot.deleteAlert(alertId);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: alertKeys.all });
    },
  });
}
