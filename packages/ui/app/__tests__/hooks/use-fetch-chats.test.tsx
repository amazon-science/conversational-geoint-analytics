/**
 * Contract for useFetchChats(client, userId, fetchChats):
 *
 * - When userId is truthy on mount, invokes fetchChats exactly once with
 *   (client, userId).
 * - When userId is undefined (or empty), fetchChats is never invoked.
 * - When userId transitions from undefined -> defined across rerenders,
 *   fetchChats fires once with the new id.
 * - When userId changes to a different id, fetchChats fires again with the
 *   new id.
 * - Rerendering with identical (client, userId, fetchChats) references does
 *   NOT trigger an additional fetch (effect is dependency-gated).
 * - Changing the client reference while userId stays set re-triggers the
 *   fetch with the new client.
 */
import { renderHook } from '@testing-library/react';
import { useFetchChats } from '@/hooks/use-fetch-chats';
import type { FangornClient } from '@fangorn/core';

const makeClient = () => ({ tag: Math.random() }) as unknown as FangornClient;

describe('useFetchChats', () => {
  it('fetches once with (client, userId) when userId is set on mount', () => {
    const client = makeClient();
    const calls: Array<[FangornClient, string | undefined]> = [];
    const fetchChats = (c: FangornClient, u?: string) => {
      calls.push([c, u]);
      return Promise.resolve();
    };

    renderHook(() => useFetchChats(client, 'user-1', fetchChats));

    expect(calls).toEqual([[client, 'user-1']]);
  });

  it('does not fetch when userId is undefined', () => {
    const calls: unknown[] = [];
    const fetchChats = (...args: unknown[]) => {
      calls.push(args);
      return Promise.resolve();
    };

    renderHook(() => useFetchChats(makeClient(), undefined, fetchChats));

    expect(calls).toHaveLength(0);
  });

  it('does not fetch when userId is an empty string', () => {
    const calls: unknown[] = [];
    const fetchChats = (...args: unknown[]) => {
      calls.push(args);
      return Promise.resolve();
    };

    renderHook(() => useFetchChats(makeClient(), '', fetchChats));

    expect(calls).toHaveLength(0);
  });

  it('fetches when userId becomes available after mount', () => {
    const client = makeClient();
    const calls: Array<[FangornClient, string | undefined]> = [];
    const fetchChats = (c: FangornClient, u?: string) => {
      calls.push([c, u]);
      return Promise.resolve();
    };

    const { rerender } = renderHook(
      ({ userId }: { userId?: string }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: undefined as string | undefined } },
    );
    expect(calls).toHaveLength(0);

    rerender({ userId: 'user-2' });

    expect(calls).toEqual([[client, 'user-2']]);
  });

  it('does not re-fetch on rerender with identical dependencies', () => {
    const client = makeClient();
    const calls: unknown[] = [];
    const fetchChats = (c: FangornClient, u?: string) => {
      calls.push([c, u]);
      return Promise.resolve();
    };

    const { rerender } = renderHook(() =>
      useFetchChats(client, 'stable-user', fetchChats),
    );
    rerender();
    rerender();

    expect(calls).toHaveLength(1);
  });

  it('re-fetches with the new id when userId changes', () => {
    const client = makeClient();
    const calls: Array<[FangornClient, string | undefined]> = [];
    const fetchChats = (c: FangornClient, u?: string) => {
      calls.push([c, u]);
      return Promise.resolve();
    };

    const { rerender } = renderHook(
      ({ userId }: { userId: string }) =>
        useFetchChats(client, userId, fetchChats),
      { initialProps: { userId: 'user-a' } },
    );
    rerender({ userId: 'user-b' });

    expect(calls).toEqual([
      [client, 'user-a'],
      [client, 'user-b'],
    ]);
  });

  it('re-fetches when the client reference changes', () => {
    const clientA = makeClient();
    const clientB = makeClient();
    const calls: Array<[FangornClient, string | undefined]> = [];
    const fetchChats = (c: FangornClient, u?: string) => {
      calls.push([c, u]);
      return Promise.resolve();
    };

    const { rerender } = renderHook(
      ({ client }: { client: FangornClient }) =>
        useFetchChats(client, 'user-x', fetchChats),
      { initialProps: { client: clientA } },
    );
    rerender({ client: clientB });

    expect(calls).toEqual([
      [clientA, 'user-x'],
      [clientB, 'user-x'],
    ]);
  });
});
