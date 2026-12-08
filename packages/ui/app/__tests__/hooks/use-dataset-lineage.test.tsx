/**
 * Contract for useDatasetLineage(datasetId, options?):
 *
 * - Wraps react-query's useQuery around client.xylem.getDatasetLineage.
 * - When datasetId is a non-empty string, the query fetches
 *   getDatasetLineage(datasetId, options) and exposes the response as `data`
 *   once resolved.
 * - When datasetId is null (or empty), the query is DISABLED: no fetch occurs
 *   and the query stays pending without data.
 * - The query key incorporates datasetId, options.direction and options.depth,
 *   so distinct option combinations are cached independently (changing
 *   direction/depth triggers a new fetch rather than serving another combo's
 *   cached data).
 * - Fetch failures surface via isError/error.
 */
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import { useDatasetLineage } from "@/hooks/use-dataset-lineage";

const mockGetDatasetLineage = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    xylem: {
      getDatasetLineage: (...args: unknown[]) =>
        mockGetDatasetLineage(...args),
    },
  }),
}));

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        {children}
      </QueryClientProvider>
    );
  };
}

const lineageFor = (id: string, tag = "") => ({
  nodes: [{ id: `${id}${tag}` }],
  edges: [],
});

describe("useDatasetLineage", () => {
  beforeEach(() => {
    mockGetDatasetLineage.mockReset();
  });

  it("fetches lineage for the dataset and exposes the response as data", async () => {
    mockGetDatasetLineage.mockResolvedValue(lineageFor("ds-1"));

    const { result } = renderHook(
      () => useDatasetLineage("ds-1", { direction: "ancestors", depth: 3 }),
      { wrapper: createWrapper() },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual({ nodes: [{ id: "ds-1" }], edges: [] });
    expect(mockGetDatasetLineage).toHaveBeenCalledWith("ds-1", {
      direction: "ancestors",
      depth: 3,
    });
    expect(mockGetDatasetLineage).toHaveBeenCalledTimes(1);
  });

  it("passes undefined options through when none are given", async () => {
    mockGetDatasetLineage.mockResolvedValue(lineageFor("ds-2"));

    const { result } = renderHook(() => useDatasetLineage("ds-2"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGetDatasetLineage).toHaveBeenCalledWith("ds-2", undefined);
  });

  it("is disabled when datasetId is null: never fetches and stays pending", async () => {
    const { result } = renderHook(() => useDatasetLineage(null), {
      wrapper: createWrapper(),
    });

    // Give any (incorrect) fetch a chance to fire.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mockGetDatasetLineage).not.toHaveBeenCalled();
    expect(result.current.data).toBeUndefined();
    expect(result.current.isSuccess).toBe(false);
    expect(result.current.fetchStatus).toBe("idle");
  });

  it("keys the cache by direction/depth: changing options refetches instead of reusing another combo's data", async () => {
    mockGetDatasetLineage.mockImplementation(
      (id: string, opts?: { direction?: string; depth?: number }) =>
        Promise.resolve(lineageFor(id, `:${opts?.direction}:${opts?.depth}`)),
    );

    const wrapper = createWrapper();
    const { result, rerender } = renderHook(
      ({ direction, depth }: { direction: "ancestors" | "descendants"; depth: number }) =>
        useDatasetLineage("ds-3", { direction, depth }),
      { wrapper, initialProps: { direction: "ancestors" as const, depth: 1 } },
    );

    await waitFor(() =>
      expect(result.current.data).toEqual(lineageFor("ds-3", ":ancestors:1")),
    );

    rerender({ direction: "descendants", depth: 2 });
    await waitFor(() =>
      expect(result.current.data).toEqual(
        lineageFor("ds-3", ":descendants:2"),
      ),
    );
    expect(mockGetDatasetLineage).toHaveBeenCalledTimes(2);

    // Flipping back to a previously-fetched combo serves the cached value —
    // and never the other combo's payload.
    rerender({ direction: "ancestors", depth: 1 });
    await waitFor(() =>
      expect(result.current.data).toEqual(lineageFor("ds-3", ":ancestors:1")),
    );

    // The hook sets staleTime to 30s, so data fetched moments ago is still
    // fresh: flipping back must NOT kick off a background refetch. (With
    // staleTime 0 the remounted observer would refetch and this count would
    // become 3.)
    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(mockGetDatasetLineage).toHaveBeenCalledTimes(2);
  });

  it("keys the cache by datasetId: a different dataset triggers its own fetch", async () => {
    mockGetDatasetLineage.mockImplementation((id: string) =>
      Promise.resolve(lineageFor(id)),
    );

    const wrapper = createWrapper();
    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useDatasetLineage(id),
      { wrapper, initialProps: { id: "ds-a" } },
    );

    await waitFor(() =>
      expect(result.current.data).toEqual(lineageFor("ds-a")),
    );

    rerender({ id: "ds-b" });
    await waitFor(() =>
      expect(result.current.data).toEqual(lineageFor("ds-b")),
    );
    expect(mockGetDatasetLineage).toHaveBeenCalledTimes(2);
  });

  it("surfaces fetch failures via isError/error", async () => {
    mockGetDatasetLineage.mockRejectedValue(new Error("lineage unavailable"));

    const { result } = renderHook(() => useDatasetLineage("ds-err"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe(
      "lineage unavailable",
    );
    expect(result.current.data).toBeUndefined();
  });
});
