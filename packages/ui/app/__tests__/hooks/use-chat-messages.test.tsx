import { renderHook, act } from "@testing-library/react";
import { useChatMessages } from "@/hooks/use-chat-messages";

const mockClient = {} as any;

describe("useChatMessages retry on failed initial fetch", () => {
  // On a fresh page load the first fetch races auth/workspace readiness and
  // can fail; without a retry the chat stays empty until the user navigates
  // away and back (which remounts and refetches).
  beforeEach(() => {
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("retries with backoff when the fetch reports failure", async () => {
    const mockFetchMessages = jest
      .fn()
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(false)
      .mockResolvedValue(true);
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-retry",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).toHaveBeenCalledTimes(1);
    // First retry
    await act(async () => {
      await jest.advanceTimersByTimeAsync(1000);
    });
    expect(mockFetchMessages).toHaveBeenCalledTimes(2);
    // Second retry succeeds
    await act(async () => {
      await jest.advanceTimersByTimeAsync(2000);
    });
    expect(mockFetchMessages).toHaveBeenCalledTimes(3);
    // No further retries after success
    await act(async () => {
      await jest.advanceTimersByTimeAsync(10000);
    });
    expect(mockFetchMessages).toHaveBeenCalledTimes(3);
    expect(mockCheckAndResume).toHaveBeenCalledTimes(1);
  });

  it("does not retry when the fetch succeeds", async () => {
    const mockFetchMessages = jest.fn().mockResolvedValue(true);
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-ok",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    await act(async () => {
      await jest.advanceTimersByTimeAsync(10000);
    });
    expect(mockFetchMessages).toHaveBeenCalledTimes(1);
  });

  it("stops retrying after unmount", async () => {
    const mockFetchMessages = jest.fn().mockResolvedValue(false);
    const mockCheckAndResume = jest.fn();

    const { unmount } = renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-gone",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).toHaveBeenCalledTimes(1);
    await act(async () => {
      await Promise.resolve();
    });
    unmount();
    await act(async () => {
      await jest.advanceTimersByTimeAsync(20000);
    });
    expect(mockFetchMessages).toHaveBeenCalledTimes(1);
    expect(mockCheckAndResume).not.toHaveBeenCalled();
  });

  it("gives up after the retry budget", async () => {
    const mockFetchMessages = jest.fn().mockResolvedValue(false);
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-dead",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    await act(async () => {
      await jest.advanceTimersByTimeAsync(60000);
    });
    // Initial + 3 retries, then stop.
    expect(mockFetchMessages).toHaveBeenCalledTimes(4);
  });
});

describe("useChatMessages", () => {
  it("does not call fetchMessages when chatId is undefined", () => {
    const mockFetchMessages = jest.fn();
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        undefined,
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).not.toHaveBeenCalled();
    expect(mockCheckAndResume).not.toHaveBeenCalled();
  });

  it("does not call fetchMessages when chatId is 'new'", () => {
    const mockFetchMessages = jest.fn();
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        "new",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).not.toHaveBeenCalled();
    expect(mockCheckAndResume).not.toHaveBeenCalled();
  });

  it("calls fetchMessages and checkAndResumeActiveGenerations for valid chatId", async () => {
    const mockFetchMessages = jest.fn().mockResolvedValue(undefined);
    const mockCheckAndResume = jest.fn();

    renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-123",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).toHaveBeenCalledWith(mockClient, "chat-123");

    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockCheckAndResume).toHaveBeenCalledWith(mockClient, "chat-123");
  });

  it("does not call checkAndResumeActiveGenerations after unmount", async () => {
    let resolveFetch: () => void;
    const fetchPromise = new Promise<void>((resolve) => {
      resolveFetch = resolve;
    });

    const mockFetchMessages = jest.fn().mockReturnValue(fetchPromise);
    const mockCheckAndResume = jest.fn();

    const { unmount } = renderHook(() =>
      useChatMessages(
        mockClient,
        "chat-123",
        mockFetchMessages,
        mockCheckAndResume,
      ),
    );

    expect(mockFetchMessages).toHaveBeenCalledWith(mockClient, "chat-123");

    unmount();

    resolveFetch!();
    await fetchPromise;

    expect(mockCheckAndResume).not.toHaveBeenCalled();
  });

  it("does not call checkAndResumeActiveGenerations when chatId changes", async () => {
    let resolveFetchA: () => void;
    const fetchPromiseA = new Promise<void>((resolve) => {
      resolveFetchA = resolve;
    });

    const mockFetchMessages = jest
      .fn()
      .mockReturnValueOnce(fetchPromiseA)
      .mockResolvedValue(undefined);
    const mockCheckAndResume = jest.fn();

    const { rerender } = renderHook(
      ({ chatId }) =>
        useChatMessages(
          mockClient,
          chatId,
          mockFetchMessages,
          mockCheckAndResume,
        ),
      { initialProps: { chatId: "chat-a" } },
    );

    expect(mockFetchMessages).toHaveBeenCalledWith(mockClient, "chat-a");

    rerender({ chatId: "chat-b" });

    expect(mockFetchMessages).toHaveBeenCalledWith(mockClient, "chat-b");

    resolveFetchA!();
    await fetchPromiseA;
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockCheckAndResume).toHaveBeenCalledTimes(1);
    expect(mockCheckAndResume).toHaveBeenCalledWith(mockClient, "chat-b");
    expect(mockCheckAndResume).not.toHaveBeenCalledWith(mockClient, "chat-a");
  });
});
