/**
 * Contract for hooks/use-fetch-chats.ts (useFetchChats):
 *
 * - useFetchChats(client, userId, fetchChats) triggers a chat-list fetch as a
 *   side effect once the user profile is available.
 * - When userId is undefined, it must NOT invoke fetchChats at all.
 * - When userId is defined, it invokes fetchChats(client, userId) — passing
 *   through the exact client instance and user id.
 * - The effect is keyed on [client, fetchChats, userId]: re-rendering with the
 *   same inputs does not re-fetch; changing the userId (e.g. login completes,
 *   profile loads) triggers a new fetch with the new id.
 * - The hook returns nothing (void).
 */

import { renderHook } from "@testing-library/react";
import type { FangornClient } from "@fangorn/core";

import { useFetchChats } from "@/hooks/use-fetch-chats";

describe("useFetchChats", () => {
  const client = { tag: "fangorn-client" } as unknown as FangornClient;

  it("does not fetch while userId is undefined", () => {
    const fetchChats = jest.fn().mockResolvedValue(undefined);

    const { rerender } = renderHook(
      ({ userId }: { userId: string | undefined }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: undefined as string | undefined } },
    );
    rerender({ userId: undefined });

    expect(fetchChats).not.toHaveBeenCalled();
  });

  it("fetches once with the client and userId when the user is available", () => {
    const fetchChats = jest.fn().mockResolvedValue(undefined);

    const { rerender, result } = renderHook(
      ({ userId }: { userId: string | undefined }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: "user-123" as string | undefined } },
    );

    expect(fetchChats.mock.calls).toEqual([[client, "user-123"]]);
    expect(result.current).toBeUndefined();

    // Same deps → no additional fetch on re-render.
    rerender({ userId: "user-123" });
    expect(fetchChats).toHaveBeenCalledTimes(1);
  });

  it("fetches when userId transitions from undefined to defined", () => {
    const fetchChats = jest.fn().mockResolvedValue(undefined);

    const { rerender } = renderHook(
      ({ userId }: { userId: string | undefined }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: undefined as string | undefined } },
    );
    expect(fetchChats).not.toHaveBeenCalled();

    rerender({ userId: "late-user" });
    expect(fetchChats.mock.calls).toEqual([[client, "late-user"]]);
  });

  it("re-fetches with the new id when the userId changes", () => {
    const fetchChats = jest.fn().mockResolvedValue(undefined);

    const { rerender } = renderHook(
      ({ userId }: { userId: string | undefined }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: "user-a" as string | undefined } },
    );
    rerender({ userId: "user-b" });

    expect(fetchChats.mock.calls).toEqual([
      [client, "user-a"],
      [client, "user-b"],
    ]);
  });
});
