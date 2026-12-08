/**
 * Contract for useArtifactContent({ artifact, client, updateArtifact }):
 *
 * - If artifact is persisted and has no content, the hook fetches content via
 *   client.xylem.getDocumentContent(artifact.id) and, on success (non-empty
 *   content), calls updateArtifact(artifact.id, { content }).
 * - While a load is pending (persisted, no content, retries not exhausted),
 *   `loading` is true; otherwise false.
 * - If the fetch rejects OR resolves without content, the hook retries with
 *   exponential backoff (1s, 2s, ... doubling), up to 3 attempts total; after
 *   3 failures `loadError` becomes true and `loading` becomes false, and no
 *   further fetches happen.
 * - `handleRetry()` resets the retry counter, so loading restarts from scratch.
 * - Non-persisted artifacts, or artifacts that already have content, trigger
 *   no fetch at all: loading=false, loadError=false.
 * - Unmounting cancels in-flight work: updateArtifact is not called after
 *   unmount.
 */
import { renderHook, act, waitFor } from "@testing-library/react";
import { useArtifactContent } from "@/hooks/use-artifact-content";

function makeClient(getDocumentContent: jest.Mock) {
  return { xylem: { getDocumentContent } };
}

// Flush pending microtasks (promise callbacks) inside act()
async function flushPromises() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("useArtifactContent", () => {
  beforeEach(() => {
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("does not fetch and reports idle state for non-persisted artifacts", async () => {
    const getDocumentContent = jest.fn();
    const updateArtifact = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "a1", persisted: false, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact,
      }),
    );

    await act(async () => {
      jest.runAllTimers();
    });

    expect(result.current.loading).toBe(false);
    expect(result.current.loadError).toBe(false);
    expect(getDocumentContent).not.toHaveBeenCalled();
    expect(updateArtifact).not.toHaveBeenCalled();
  });

  it("never fetches text content for a persisted source document", async () => {
    const getDocumentContent = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-1", persisted: true, content: "", type: "document" },
        client: makeClient(getDocumentContent),
        updateArtifact: jest.fn(),
      }),
    );

    await act(async () => {
      jest.runAllTimers();
    });

    expect(getDocumentContent).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ loading: false, loadError: false, isBinary: false });
  });

  it("does not fetch when the artifact already has content", async () => {
    const getDocumentContent = jest.fn();
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "a1", persisted: true, content: "already here" },
        client: makeClient(getDocumentContent),
        updateArtifact: jest.fn(),
      }),
    );

    await act(async () => {
      jest.runAllTimers();
    });

    expect(result.current.loading).toBe(false);
    expect(getDocumentContent).not.toHaveBeenCalled();
  });

  it("loads content immediately (no delay) on first attempt and updates the artifact", async () => {
    const getDocumentContent = jest
      .fn()
      .mockResolvedValue({ content: "fetched body" });
    const updateArtifact = jest.fn();

    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-7", persisted: true, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact,
      }),
    );

    expect(result.current.loading).toBe(true);

    // First attempt has zero delay
    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();

    expect(getDocumentContent).toHaveBeenCalledWith("doc-7");
    expect(updateArtifact).toHaveBeenCalledWith("doc-7", {
      content: "fetched body",
    });
    expect(result.current.loadError).toBe(false);
  });

  it("retries with exponential backoff when fetch rejects, then sets loadError after 3 attempts", async () => {
    const getDocumentContent = jest.fn().mockRejectedValue(new Error("boom"));
    const updateArtifact = jest.fn();

    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-1", persisted: true, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact,
      }),
    );

    // Attempt 1 fires immediately
    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(1);
    expect(result.current.loading).toBe(true);

    // Attempt 2 scheduled at 1000ms; not before
    await act(async () => {
      jest.advanceTimersByTime(999);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(1);

    await act(async () => {
      jest.advanceTimersByTime(1);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(2);

    // Attempt 3 scheduled at 2000ms after attempt 2's failure
    await act(async () => {
      jest.advanceTimersByTime(1999);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(2);

    await act(async () => {
      jest.advanceTimersByTime(1);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(3);

    // Retries exhausted: loadError, no more loading, no more fetches ever
    await waitFor(() => expect(result.current.loadError).toBe(true));
    expect(result.current.loading).toBe(false);

    await act(async () => {
      jest.advanceTimersByTime(60_000);
    });
    await flushPromises();
    expect(getDocumentContent).toHaveBeenCalledTimes(3);
    expect(updateArtifact).not.toHaveBeenCalled();
  });

  it("treats empty content in a successful response as a failure and retries", async () => {
    const getDocumentContent = jest
      .fn()
      .mockResolvedValueOnce({ content: null })
      .mockResolvedValueOnce({ content: "second time lucky" });
    const updateArtifact = jest.fn();

    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-2", persisted: true, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact,
      }),
    );

    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();
    expect(updateArtifact).not.toHaveBeenCalled();

    await act(async () => {
      jest.advanceTimersByTime(1000);
    });
    await flushPromises();

    expect(getDocumentContent).toHaveBeenCalledTimes(2);
    expect(updateArtifact).toHaveBeenCalledWith("doc-2", {
      content: "second time lucky",
    });
    expect(result.current.loadError).toBe(false);
  });

  it("handleRetry resets the counter so loading restarts after exhaustion", async () => {
    const getDocumentContent = jest.fn().mockRejectedValue(new Error("down"));
    const { result } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-3", persisted: true, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact: jest.fn(),
      }),
    );

    // Exhaust all 3 attempts (0ms, +1000ms, +2000ms)
    for (const delay of [0, 1000, 2000]) {
      await act(async () => {
        jest.advanceTimersByTime(delay);
      });
      await flushPromises();
    }
    await waitFor(() => expect(result.current.loadError).toBe(true));
    expect(getDocumentContent).toHaveBeenCalledTimes(3);

    getDocumentContent.mockResolvedValue({ content: "recovered" });
    const updateAfterRetry = jest.fn();

    act(() => {
      result.current.handleRetry();
    });

    expect(result.current.loadError).toBe(false);
    expect(result.current.loading).toBe(true);

    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    await flushPromises();

    // A fourth call happened after the reset
    expect(getDocumentContent).toHaveBeenCalledTimes(4);
  });

  it("does not call updateArtifact when unmounted before the fetch resolves", async () => {
    let resolveFetch: (v: { content: string }) => void = () => {};
    const getDocumentContent = jest.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const updateArtifact = jest.fn();

    const { unmount } = renderHook(() =>
      useArtifactContent({
        artifact: { id: "doc-4", persisted: true, content: "" },
        client: makeClient(getDocumentContent),
        updateArtifact,
      }),
    );

    await act(async () => {
      jest.advanceTimersByTime(0);
    });
    expect(getDocumentContent).toHaveBeenCalledTimes(1);

    unmount();

    await act(async () => {
      resolveFetch({ content: "too late" });
      await Promise.resolve();
    });

    expect(updateArtifact).not.toHaveBeenCalled();
  });
});
