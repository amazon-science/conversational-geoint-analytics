'use client';

import { useEffect } from 'react';


// Initial fetch can race auth/workspace readiness on a fresh page load —
// retry a few times with backoff instead of leaving the chat empty until
// the user navigates away and back (which remounts and refetches).
const MAX_FETCH_RETRIES = 3;
const RETRY_BASE_MS = 1000;

/**
 * Fetches messages for a chat and resumes any active generations.
 *
 * fetchMessages resolves false when the fetch failed retryably (auth/workspace
 * not ready yet, transient network error); the hook then retries with linear
 * backoff up to MAX_FETCH_RETRIES before giving up.
 */
export function useChatMessages<TClient>(
  client: TClient,
  chatId: string | undefined,
  fetchMessages: (
    client: TClient,
    chatId: string,
  ) => Promise<boolean | void>,
  checkAndResumeActiveGenerations: (
    client: TClient,
    chatId: string,
  ) => void,
): void {
  useEffect(() => {
    if (!chatId || chatId === 'new') {
      return;
    }

    let active = true;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;

    const attempt = (attemptIndex: number) => {
      fetchMessages(client, chatId).then((ok) => {
        if (!active) return;
        // Legacy void return (undefined) counts as success.
        if (ok === false && attemptIndex < MAX_FETCH_RETRIES) {
          retryTimer = setTimeout(
            () => attempt(attemptIndex + 1),
            RETRY_BASE_MS * (attemptIndex + 1),
          );
          return;
        }
        checkAndResumeActiveGenerations(client, chatId);
      });
    };

    attempt(0);

    return () => {
      active = false;
      if (retryTimer !== undefined) clearTimeout(retryTimer);
    };
  }, [client, chatId, fetchMessages, checkAndResumeActiveGenerations]);
}
