import { useEffect } from 'react';

/**
 * Runs `onMissing` once the open chat is known not to exist (its GET
 * returned 404), so the caller can leave the dead conversation.
 *
 * Wraps a bare useEffect so that consuming components never import useEffect
 * directly for this purpose.
 */
export function useMissingChatRecovery(
  isMissing: boolean,
  onMissing: () => void,
): void {
  useEffect(() => {
    if (isMissing) {
      onMissing();
    }
  }, [isMissing, onMissing]);
}
