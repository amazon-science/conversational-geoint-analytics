/**
 * Contract for useInvalidateOnRefresh (hooks/use-invalidate-on-refresh.ts):
 *
 * - Takes a react-query queryKey and subscribes to the window custom event
 *   "fangorn:refresh-datasets".
 * - When that event fires, queries matching the given key are invalidated
 *   (marked stale and refetched by the ambient QueryClient) — queries under
 *   other keys are untouched.
 * - No invalidation happens before the event fires.
 * - The listener is removed on unmount: firing the event after unmount does
 *   NOT invalidate the query.
 */

import React from "react";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { useInvalidateOnRefresh } from "@/hooks/use-invalidate-on-refresh";

function makeWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  };
}

const fireRefresh = () => {
  act(() => {
    window.dispatchEvent(new Event("fangorn:refresh-datasets"));
  });
};

describe("useInvalidateOnRefresh", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(() => {
    queryClient.clear();
  });

  it("invalidates matching queries when fangorn:refresh-datasets fires", async () => {
    const key = ["datasets", "ws-1"] as const;
    await queryClient.prefetchQuery({
      queryKey: key,
      queryFn: async () => "v1",
    });
    expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);

    renderHook(() => useInvalidateOnRefresh(key), {
      wrapper: makeWrapper(queryClient),
    });

    // No invalidation happens just from mounting.
    expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);

    fireRefresh();

    await waitFor(() => {
      // invalidateQueries marks the query stale; with no active observers it
      // stays flagged as invalidated.
      expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
    });
  });

  it("does not invalidate queries under other keys", async () => {
    const watchedKey = ["datasets", "ws-1"] as const;
    const otherKey = ["plans", "ws-1"] as const;
    await queryClient.prefetchQuery({
      queryKey: watchedKey,
      queryFn: async () => "d",
    });
    await queryClient.prefetchQuery({
      queryKey: otherKey,
      queryFn: async () => "p",
    });

    renderHook(() => useInvalidateOnRefresh(watchedKey), {
      wrapper: makeWrapper(queryClient),
    });

    fireRefresh();

    await waitFor(() => {
      expect(queryClient.getQueryState(watchedKey)?.isInvalidated).toBe(true);
    });
    expect(queryClient.getQueryState(otherKey)?.isInvalidated).toBe(false);
  });

  it("stops listening after unmount", async () => {
    const key = ["datasets", "ws-2"] as const;
    await queryClient.prefetchQuery({
      queryKey: key,
      queryFn: async () => "v1",
    });

    const { unmount } = renderHook(() => useInvalidateOnRefresh(key), {
      wrapper: makeWrapper(queryClient),
    });

    unmount();
    fireRefresh();

    // Give any (incorrect) invalidation a chance to land.
    await act(async () => {
      await Promise.resolve();
    });
    expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);
  });
});
