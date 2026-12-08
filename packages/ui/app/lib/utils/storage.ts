/**
 * Persist a value to localStorage with proper serialization and error handling
 * Handles QuotaExceededError by clearing old resume data
 */
export function persistToLocalStorage<T>(key: string, value: T): void {
  if (typeof window === 'undefined') {
    return;
  }

  try {
    // Handle Set serialization specially
    const serialized =
      value instanceof Set
        ? JSON.stringify(Array.from(value))
        : JSON.stringify(value);

    localStorage.setItem(key, serialized);
  } catch (e) {
    if (e instanceof DOMException && e.name === 'QuotaExceededError') {
      console.warn('localStorage quota exceeded, clearing old resume data');

      // Clear old resume-related data to make space
      try {
        localStorage.removeItem('lastEventSequence');
        localStorage.removeItem('activeGenerations');
        localStorage.removeItem('activeGenerationChats');

        try {
          const serialized =
            value instanceof Set
              ? JSON.stringify(Array.from(value))
              : JSON.stringify(value);
          localStorage.setItem(key, serialized);
          console.log(`Successfully persisted ${key} after cleanup`);
        } catch (retryError) {
          console.error(
            `Failed to persist ${key} even after cleanup:`,
            retryError,
          );
        }
      } catch (cleanupError) {
        console.error('Failed to cleanup localStorage:', cleanupError);
      }
    } else {
      console.error(`Failed to persist ${key}:`, e);
    }
  }
}

/**
 * Restore a value from localStorage with proper deserialization
 */
export function restoreFromLocalStorage<T>(key: string, defaultValue: T): T {
  if (typeof window === 'undefined') {
    return defaultValue;
  }

  try {
    const saved = localStorage.getItem(key);
    if (!saved) {
      return defaultValue;
    }

    const parsed = JSON.parse(saved);

    // If default value is a Set, restore as Set
    if (defaultValue instanceof Set) {
      return new Set(parsed) as T;
    }

    return parsed;
  } catch (e) {
    console.error(`Failed to restore ${key}:`, e);
    return defaultValue;
  }
}

/**
 * localStorage key for a chat's selected branch leaf (the message_id at the
 * tip of the conversation path the analyst is viewing).
 */
const activeLeafKey = (chatId: string): string => `activeLeaf:${chatId}`;

/**
 * Persist the selected branch leaf for a chat so the chosen conversation
 * branch survives a page reload. The "leaf" is the last message_id on
 * the active path. On reload, fetchMessages walks parent links from this leaf
 * to rebuild the exact branch the user was viewing.
 *
 * @param leafId - The tip message_id of the active path (null clears it)
 */
export function persistActiveLeaf(chatId: string, leafId: string | null): void {
  if (typeof window === 'undefined' || !chatId) {
    return;
  }
  if (!leafId) {
    clearActiveLeaf(chatId);
    return;
  }
  persistToLocalStorage(activeLeafKey(chatId), leafId);
}

/**
 * Restore the persisted branch leaf for a chat, or null if none is stored.
 */
export function restoreActiveLeaf(chatId: string): string | null {
  if (typeof window === 'undefined' || !chatId) {
    return null;
  }
  return restoreFromLocalStorage<string | null>(activeLeafKey(chatId), null);
}

/**
 * Remove the persisted branch leaf for a chat (e.g. on chat deletion).
 */
export function clearActiveLeaf(chatId: string): void {
  if (typeof window === 'undefined' || !chatId) {
    return;
  }
  try {
    localStorage.removeItem(activeLeafKey(chatId));
  } catch (e) {
    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
    console.error(`Failed to clear active leaf for ${chatId}:`, e);
  }
}
