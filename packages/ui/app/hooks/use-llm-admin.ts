"use client";

import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { useFangorn } from "@fangorn/react";
import { ApiError } from "@fangorn/core";
import type {
    LLMSettings,
    LLMSettingsUpdateRequest,
    ModelDiscoveryRegionScope,
    ModelDiscoveryStatus,
    ModelRef,
    ModelTestResult,
} from "@fangorn/core";

/**
 * Platform LLM administration hooks — the data layer behind the LLM Control
 * viewport.
 *
 * Every route here is platform-admin gated server-side, so every read hook
 * takes an `enabled` flag the caller derives from `can('platform:admin')`: a
 * surface that should not ask must not ask, or a 403 renders as an error on a
 * panel that had no business existing.
 *
 * The routing policy is revisioned. A PUT that loses the optimistic-concurrency
 * race answers 409; the mutation hook then invalidates the settings cache ONLY
 * — the re-fetch is how the component learns what changed — and never re-fires
 * the request. Blind retry would be exactly the clobber the revision guards.
 */
export const LLM_SETTINGS_KEY = ["llm-admin", "settings"];
export const LLM_MODELS_KEY = ["llm-admin", "models"];
export const LLM_HISTORY_KEY = ["llm-admin", "history"];
export const LLM_DISCOVERY_KEY = ["llm-admin", "discovery"];

/**
 * Discovery completion poll cadence. `running` is per-replica, so the only
 * cross-replica completion signal is `refreshed_at` advancing past the
 * baseline captured at trigger time.
 */
export const DISCOVERY_POLL_MS = 3_000;

/**
 * True once the persisted snapshot has advanced past the poll baseline.
 *
 * Deliberately independent of `running`: a refresh completed on another
 * replica advances `refreshed_at` without this replica's `running` ever being
 * true, and a wholly failed refresh never persists a snapshot at all.
 */
export function hasDiscoveryAdvanced(
    status: ModelDiscoveryStatus | undefined,
    baseline: string | null,
): boolean {
    return Boolean(status?.refreshed_at) && status?.refreshed_at !== baseline;
}

/** The current routing policy at its stored revision. */
export function useLlmSettings(enabled: boolean) {
    const client = useFangorn();
    return useQuery({
        queryKey: LLM_SETTINGS_KEY,
        queryFn: () => client.entmoot.getLlmSettings(),
        enabled,
        staleTime: 30_000,
    });
}

/**
 * Replace the routing policy.
 *
 * Success seeds the settings cache with the returned policy and invalidates
 * history (a new entry exists) and the model catalog (governance changes move
 * `selectable`/`policy_action`). A 409 invalidates the settings cache only.
 */
export function useUpdateLlmSettings() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: (request: LLMSettingsUpdateRequest) =>
            client.entmoot.updateLlmSettings(request),
        onSuccess: (updated: LLMSettings) => {
            queryClient.setQueryData(LLM_SETTINGS_KEY, updated);
            queryClient.invalidateQueries({ queryKey: LLM_HISTORY_KEY });
            queryClient.invalidateQueries({ queryKey: LLM_MODELS_KEY });
        },
        onError: (error: unknown) => {
            if (error instanceof ApiError && error.status === 409) {
                queryClient.invalidateQueries({ queryKey: LLM_SETTINGS_KEY });
            }
        },
    });
}

/**
 * The cached discovery catalog — selectable-only (`true`, the routing pick
 * list) or the full snapshot (`false`, the discovery table). Keyed per flag so
 * the two tables coexist.
 */
export function useLlmModels(selectable: boolean, enabled: boolean) {
    const client = useFangorn();
    return useQuery({
        queryKey: [...LLM_MODELS_KEY, selectable],
        queryFn: () => client.entmoot.listLlmModels(selectable),
        enabled,
        staleTime: 30_000,
    });
}

/**
 * Probe one model's live tool-use support.
 *
 * A pass promotes the model to selectable in the cached snapshot, so success
 * invalidates BOTH catalog tables — the routing picker (selectable-only) and
 * the discovery table both reflect the promotion. A failure (`success: false`)
 * is not an error and changes no catalog state, so it invalidates nothing; the
 * caller reads the verdict off the returned result. A pass can also come back
 * with `verification_persisted: false` — the server deferred the mark because a
 * discovery refresh held the catalog lock — in which case the model is still
 * unselectable and the caller must offer a re-probe (no refresh restores it).
 */
export function useTestLlmModel() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: (ref: ModelRef): Promise<ModelTestResult> =>
            client.entmoot.testLlmModel(ref),
        onSuccess: (result: ModelTestResult) => {
            if (result.success) {
                queryClient.invalidateQueries({ queryKey: LLM_MODELS_KEY });
            }
        },
    });
}

/** One page of the policy audit history, newest-first, keyed per cursor. */
export function useLlmSettingsHistory(
    cursor: string | undefined,
    enabled: boolean,
) {
    const client = useFangorn();
    return useQuery({
        queryKey: [...LLM_HISTORY_KEY, cursor ?? null],
        queryFn: () => client.entmoot.listLlmSettingsHistory(cursor, 50),
        enabled,
        staleTime: 30_000,
    });
}

/**
 * Discovery status, with completion polling.
 *
 * `pollBaseline === undefined` means "not polling" — a single fetch. While a
 * baseline is armed the query refetches every DISCOVERY_POLL_MS until the
 * snapshot's `refreshed_at` advances past it (never keyed off `running`,
 * which is per-replica).
 */
export function useModelDiscoveryStatus(
    enabled: boolean,
    pollBaseline: string | null | undefined,
) {
    const client = useFangorn();
    return useQuery({
        queryKey: LLM_DISCOVERY_KEY,
        queryFn: () => client.entmoot.getModelDiscoveryStatus(),
        enabled,
        refetchInterval:
            pollBaseline === undefined
                ? false
                : (query) =>
                      hasDiscoveryAdvanced(query.state.data, pollBaseline)
                          ? false
                          : DISCOVERY_POLL_MS,
    });
}

/**
 * Trigger a discovery refresh (202). The response body is the status at
 * trigger time and seeds the status cache; the caller arms polling with the
 * `refreshed_at` it observed BEFORE triggering.
 */
export function useTriggerModelDiscovery() {
    const client = useFangorn();
    const queryClient = useQueryClient();

    return useMutation({
        mutationFn: (regionScope?: ModelDiscoveryRegionScope) =>
            client.entmoot.triggerModelDiscovery(regionScope),
        onSuccess: (status: ModelDiscoveryStatus) => {
            queryClient.setQueryData(LLM_DISCOVERY_KEY, status);
        },
    });
}

/**
 * Invalidate both catalog tables. The discovery poller calls this when a poll
 * observes `refreshed_at` advance, so the tables reflect the new snapshot.
 */
export function invalidateLlmCatalog(queryClient: QueryClient): void {
    queryClient.invalidateQueries({ queryKey: LLM_MODELS_KEY });
}

/**
 * How long to keep polling for a triggered refresh before giving up. An
 * all-regions refresh takes minutes, and a wholly failed refresh never
 * advances `refreshed_at` — so a bounded poll needs a safety valve.
 */
export const DISCOVERY_POLL_TIMEOUT_MS = 10 * 60_000;

/**
 * The discovery status with completion polling as one leaf hook.
 *
 * The caller arms polling with `armPolling(baselineBeforeTrigger)` after a
 * 202. Polling stops when `refreshed_at` advances past that baseline (never
 * on `running`, which is per-replica) — at which point both catalog tables
 * are invalidated — or when the safety-valve timeout fires, reported as
 * `pollTimedOut` because the caller cannot distinguish "still running on
 * another replica" from "failed and will never advance".
 */
export function useDiscoveryPolling(enabled: boolean) {
    const queryClient = useQueryClient();
    // undefined = not polling; string|null = the refreshed_at observed before
    // the trigger, whose advancement is the completion signal.
    const [pollBaseline, setPollBaseline] = useState<
        string | null | undefined
    >(undefined);
    const [pollTimedOut, setPollTimedOut] = useState(false);
    const statusQuery = useModelDiscoveryStatus(enabled, pollBaseline);

    const advanced =
        pollBaseline !== undefined &&
        hasDiscoveryAdvanced(statusQuery.data, pollBaseline);

    useEffect(() => {
        if (!advanced) return;
        setPollBaseline(undefined);
        invalidateLlmCatalog(queryClient);
    }, [advanced, queryClient]);

    useEffect(() => {
        if (pollBaseline === undefined) return;
        const timer = setTimeout(() => {
            setPollBaseline(undefined);
            setPollTimedOut(true);
        }, DISCOVERY_POLL_TIMEOUT_MS);
        return () => clearTimeout(timer);
    }, [pollBaseline]);

    const armPolling = useCallback((baseline: string | null) => {
        setPollTimedOut(false);
        setPollBaseline(baseline);
    }, []);

    return {
        statusQuery,
        polling: pollBaseline !== undefined,
        pollTimedOut,
        armPolling,
    };
}
