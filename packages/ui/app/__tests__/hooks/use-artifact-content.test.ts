/**
 * Contract for useArtifactContent({ artifact, client, updateArtifact }) ->
 * { loading, loadError, isBinary, handleRetry }:
 *
 * - Loading only happens for persisted artifacts with empty content. If the
 *   artifact is not persisted, or already has content, the hook never calls
 *   the client and reports { loading: false, loadError: false }.
 * - When a load is needed, the first fetch happens immediately (no delay):
 *   client.xylem.getDocumentContent(artifact.id). If it resolves with a
 *   non-empty content string, updateArtifact(artifact.id, { content }) is
 *   called and no retry occurs.
 * - If the fetch rejects, or resolves with null/missing/empty content, the
 *   hook retries with exponential backoff: 1s before attempt 2, 2s before
 *   attempt 3. After 3 failed attempts (MAX_RETRIES) it stops:
 *   { loading: false, loadError: true } and no further client calls.
 * - A 415 is exempt from the retry loop: it means the object holds opaque bytes,
 *   so the hook stops at once with { isBinary: true, loadError: false } and the
 *   caller offers a download instead of a retry. The verdict is per-artifact and
 *   clears when a different id is passed in.
 * - handleRetry() resets the retry counter, so fetching starts over
 *   (immediately) and loadError clears.
 * - While a load is pending/needed, loading === true.
 * - Unmounting (or deps changing) cancels in-flight handling: neither
 *   updateArtifact nor a retry-count bump happens for a stale promise.
 */

import { renderHook, act } from "@testing-library/react";
import { useArtifactContent } from "@/hooks/use-artifact-content";

type GetDoc = jest.Mock<Promise<{ content?: string | null } | null>, [string]>;

function makeClient(getDocumentContent: GetDoc) {
  return { xylem: { getDocumentContent } };
}

// Flush pending microtasks (promise callbacks) inside act.
async function flushPromises() {
  await act(async () => {
    await Promise.resolve();
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe("useArtifactContent", () => {
  it("does not fetch for non-persisted artifacts", () => {
    const getDoc: GetDoc = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "a1", persisted: false, content: "" },
        client: makeClient(getDoc),
        updateArtifact: jest.fn(),
      }),
    );

    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(getDoc).not.toHaveBeenCalled();
    expect(result.current.loading).toBe(false);
    expect(result.current.loadError).toBe(false);
  });

  it("does not fetch when the artifact already has content", () => {
    const getDoc: GetDoc = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "a1", persisted: true, content: "already here" },
        client: makeClient(getDoc),
        updateArtifact: jest.fn(),
      }),
    );

    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(getDoc).not.toHaveBeenCalled();
    expect(result.current.loading).toBe(false);
    expect(result.current.loadError).toBe(false);
  });

  it("fetches immediately and stores content on success", async () => {
    const getDoc: GetDoc = jest.fn().mockResolvedValue({ content: "loaded body" });
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-1", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    expect(result.current.loading).toBe(true);

    // First attempt has zero delay
    act(() => {
      jest.advanceTimersByTime(0);
    });
    expect(getDoc).toHaveBeenCalledTimes(1);
    expect(getDoc).toHaveBeenCalledWith("doc-1");

    await flushPromises();
    expect(updateArtifact).toHaveBeenCalledTimes(1);
    expect(updateArtifact).toHaveBeenCalledWith("doc-1", { content: "loaded body" });
    expect(result.current.loadError).toBe(false);
  });

  it("retries with exponential backoff on rejection and reports loadError after 3 attempts", async () => {
    const getDoc: GetDoc = jest.fn().mockRejectedValue(new Error("boom"));
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-err", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    // Attempt 1 (delay 0)
    act(() => {
      jest.advanceTimersByTime(0);
    });
    expect(getDoc).toHaveBeenCalledTimes(1);
    await flushPromises();
    expect(result.current.loading).toBe(true);

    // Attempt 2 fires only after 1000ms
    act(() => {
      jest.advanceTimersByTime(999);
    });
    expect(getDoc).toHaveBeenCalledTimes(1);
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(getDoc).toHaveBeenCalledTimes(2);
    await flushPromises();

    // Attempt 3 fires only after a further 2000ms
    act(() => {
      jest.advanceTimersByTime(1999);
    });
    expect(getDoc).toHaveBeenCalledTimes(2);
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(getDoc).toHaveBeenCalledTimes(3);
    await flushPromises();

    // MAX_RETRIES reached: error surfaced, no more attempts ever
    expect(result.current.loadError).toBe(true);
    expect(result.current.loading).toBe(false);
    act(() => {
      jest.advanceTimersByTime(60_000);
    });
    expect(getDoc).toHaveBeenCalledTimes(3);
    expect(updateArtifact).not.toHaveBeenCalled();
  });

  it("treats null/empty content responses as failures and retries", async () => {
    const getDoc: GetDoc = jest
      .fn()
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce({ content: "" })
      .mockResolvedValueOnce({ content: "finally" });
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-2", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    // Attempt 1: null doc
    act(() => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();
    expect(updateArtifact).not.toHaveBeenCalled();

    // Attempt 2 after 1s backoff: empty content
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    await flushPromises();
    expect(updateArtifact).not.toHaveBeenCalled();

    // Attempt 3 after 2s backoff: succeeds
    act(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(getDoc).toHaveBeenCalledTimes(3);
    await flushPromises();
    expect(updateArtifact).toHaveBeenCalledWith("doc-2", { content: "finally" });
    expect(result.current.loadError).toBe(false);
  });

  it("handleRetry resets the counter and restarts fetching after exhaustion", async () => {
    const getDoc: GetDoc = jest.fn().mockRejectedValue(new Error("down"));
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-3", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    // Exhaust all three attempts
    for (const delay of [0, 1000, 2000]) {
      act(() => {
        jest.advanceTimersByTime(delay);
      });
      await flushPromises();
    }
    expect(result.current.loadError).toBe(true);
    expect(getDoc).toHaveBeenCalledTimes(3);

    // Retry: server is back up now
    getDoc.mockResolvedValue({ content: "recovered" });
    act(() => {
      result.current.handleRetry();
    });
    expect(result.current.loadError).toBe(false);
    expect(result.current.loading).toBe(true);

    act(() => {
      jest.advanceTimersByTime(0);
    });
    expect(getDoc).toHaveBeenCalledTimes(4);
    await flushPromises();
    expect(updateArtifact).toHaveBeenCalledWith("doc-3", { content: "recovered" });
  });

  it("ignores in-flight results after unmount (no updateArtifact call)", async () => {
    let resolveDoc!: (v: { content: string }) => void;
    const getDoc: GetDoc = jest.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveDoc = resolve;
        }),
    );
    const updateArtifact = jest.fn();
    const { unmount } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-4", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    act(() => {
      jest.advanceTimersByTime(0);
    });
    expect(getDoc).toHaveBeenCalledTimes(1);

    unmount();
    resolveDoc({ content: "too late" });
    await flushPromises();
    expect(updateArtifact).not.toHaveBeenCalled();
  });

  it("does not retry a 415: the artifact is binary, not failing", async () => {
    // Xylem answers 415 for a BLOB — there is no text to decode, and that will
    // not change on a second ask. Retrying spent three requests and then
    // reported "failed to load" for an artifact that was merely binary.
    const refusal = Object.assign(new Error("Unsupported"), { status: 415 });
    const getDoc: GetDoc = jest.fn().mockRejectedValue(refusal);
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "cog-1", persisted: true, content: "" },
        client: makeClient(getDoc),
        updateArtifact,
      }),
    );

    act(() => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();

    expect(result.current.isBinary).toBe(true);
    expect(result.current.loading).toBe(false);
    // Not an error: the caller offers a download instead of a Retry button.
    expect(result.current.loadError).toBe(false);

    act(() => {
      jest.advanceTimersByTime(60_000);
    });
    expect(getDoc).toHaveBeenCalledTimes(1);
    expect(updateArtifact).not.toHaveBeenCalled();
  });

  it("clears the binary verdict when a different artifact is opened", async () => {
    // The detail view is reused rather than remounted, so a verdict about one
    // artifact must not decide how the next one renders.
    const refusal = Object.assign(new Error("Unsupported"), { status: 415 });
    const getDoc: GetDoc = jest
      .fn()
      .mockRejectedValueOnce(refusal)
      .mockResolvedValue({ content: "readable" });
    const updateArtifact = jest.fn();
    const { result, rerender } = renderHook(
      ({ id }) =>
        useArtifactContent({
          artifact: { id, persisted: true, content: "" },
          client: makeClient(getDoc),
          updateArtifact,
        }),
      { initialProps: { id: "blob-1" } },
    );

    act(() => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();
    expect(result.current.isBinary).toBe(true);

    rerender({ id: "text-1" });
    expect(result.current.isBinary).toBe(false);

    act(() => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();
    expect(updateArtifact).toHaveBeenCalledWith("text-1", { content: "readable" });
  });

  it("stops loading once content arrives via props", () => {
    const getDoc: GetDoc = jest.fn().mockResolvedValue({ content: "x" });
    const { result, rerender } = renderHook(
      ({ content }) =>
        useArtifactContent({
          artifact: { id: "doc-5", persisted: true, content },
          client: makeClient(getDoc),
          updateArtifact: jest.fn(),
        }),
      { initialProps: { content: "" } },
    );

    expect(result.current.loading).toBe(true);
    rerender({ content: "now filled" });
    expect(result.current.loading).toBe(false);
  });
});
