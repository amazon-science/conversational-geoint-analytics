import { useEffect } from 'react';
import type { FangornClient } from '@fangorn/core';

/**
 * Triggers a chat-list fetch when the user profile becomes available.
 *
 * Wraps a bare useEffect so that consuming components never import useEffect
 * directly for this purpose.
 */
export function useFetchChats(
  client: FangornClient,
  userId: string | undefined,
  fetchChats: (client: FangornClient, userId?: string) => Promise<void>,
): void {
  useEffect(() => {
    if (userId) {
      fetchChats(client, userId);
    }
  }, [client, fetchChats, userId]);
}
