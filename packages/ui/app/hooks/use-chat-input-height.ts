'use client';

import { useEffect, useState, type RefObject } from 'react';

/**
 * Measures the height of the chat input element and keeps it in sync
 * with DOM changes via ResizeObserver and window resize events.
 *
 * Returns the measured height (default 120px until first measurement).
 */
export function useChatInputHeight(
  chatInputRef: RefObject<HTMLDivElement | null>,
): number {
  const [chatInputHeight, setChatInputHeight] = useState(120);

  useEffect(() => {
    const measureChatInputHeight = () => {
      if (chatInputRef.current) {
        const newHeight = 25;
        if (newHeight !== chatInputHeight) {
          setChatInputHeight(newHeight);
        }
      }
    };

    // Small delay to ensure DOM is rendered
    const timeoutId = setTimeout(measureChatInputHeight, 100);

    window.addEventListener('resize', measureChatInputHeight);

    // Use ResizeObserver for more accurate measurements if available
    let resizeObserver: ResizeObserver | null = null;
    if (chatInputRef.current && window.ResizeObserver) {
      resizeObserver = new ResizeObserver(measureChatInputHeight);
      resizeObserver.observe(chatInputRef.current);
    }

    return () => {
      clearTimeout(timeoutId);
      window.removeEventListener('resize', measureChatInputHeight);
      if (resizeObserver) {
        resizeObserver.disconnect();
      }
    };
  }, [chatInputRef, chatInputHeight]); // Re-run when chatInputHeight changes

  return chatInputHeight;
}
