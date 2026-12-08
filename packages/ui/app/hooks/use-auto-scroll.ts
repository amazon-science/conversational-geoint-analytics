'use client';

import { useEffect, useRef, useState, useCallback, RefObject } from 'react';

const BOTTOM_BUFFER = 100; // pixels - conservative buffer for "near bottom"
const UNLOCK_BUFFER = 150; // pixels - user must scroll this far up to unlock
const SCROLL_DEBOUNCE_MS = 50; // milliseconds - delay between auto-scroll updates during streaming

interface UseAutoScrollOptions {
  scrollContainerRef: RefObject<HTMLDivElement | null>;
  messagesEndRef: RefObject<HTMLDivElement | null>;
  isStreaming: boolean;
  currentStreamingId: string | null;
  messages: Record<string, unknown>;
  activeMessagePath: Record<string, string[]>;
  chatId: string | undefined;
}

interface UseAutoScrollReturn {
  isLockedToBottom: boolean;
  scrollToBottomSmart: (behavior?: 'smooth' | 'instant') => void;
}

/**
 * Manages auto-scroll behavior for the chat message list.
 *
 * Handles:
 * - Locking/unlocking scroll to bottom based on user scroll position
 * - Auto-scrolling during streaming when locked to bottom
 * - Initial scroll when messages load
 * - Scroll event listeners for lock/unlock detection
 * - Cleanup of timeouts and requestAnimationFrame on unmount
 *
 * This is an approved leaf hook -- one of the few places useEffect is allowed.
 */
export function useAutoScroll({
  scrollContainerRef,
  messagesEndRef,
  isStreaming,
  currentStreamingId,
  messages,
  activeMessagePath,
  chatId,
}: UseAutoScrollOptions): UseAutoScrollReturn {
  const lastMessageIdRef = useRef<string | null>(null);
  const scrollTimeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);
  const animationFrameRef = useRef<number | undefined>(undefined);
  const lastUserScrollTimeRef = useRef<number>(0);

  const [isLockedToBottom, setIsLockedToBottom] = useState(true);

  const scrollToBottomSmart = useCallback(
    (behavior: 'smooth' | 'instant' = 'smooth') => {
      if (messagesEndRef.current) {
        messagesEndRef.current.scrollIntoView({
          behavior: behavior === 'instant' ? 'auto' : 'smooth',
        });
      }
    },
    [messagesEndRef],
  );

  // Auto-scroll during streaming
  useEffect(() => {
    if (!currentStreamingId) return;

    const message = messages[currentStreamingId];
    if (!message) return;

    // New message - always scroll and lock to bottom
    if (currentStreamingId !== lastMessageIdRef.current) {
      lastMessageIdRef.current = currentStreamingId;

      setIsLockedToBottom(true);
      scrollToBottomSmart('instant');
      return;
    }

    // During streaming - only scroll if locked to bottom
    if (isStreaming && isLockedToBottom) {
      if (scrollTimeoutRef.current) {
        clearTimeout(scrollTimeoutRef.current);
      }
      if (animationFrameRef.current) {
        cancelAnimationFrame(animationFrameRef.current);
      }

      // Use longer debouncing for smoother experience
      scrollTimeoutRef.current = setTimeout(() => {
        animationFrameRef.current = requestAnimationFrame(() => {
          scrollToBottomSmart('smooth');
        });
      }, SCROLL_DEBOUNCE_MS);
    }
  }, [
    currentStreamingId,
    messages,
    isStreaming,
    isLockedToBottom,
    scrollToBottomSmart,
  ]);

  // Scroll event listeners for lock/unlock detection
  useEffect(() => {
    const container = scrollContainerRef.current;
    if (!container) return;

    const handleScroll = () => {
      // Track user scroll time to distinguish from programmatic scrolls
      const now = Date.now();
      const timeSinceLastUserScroll = now - lastUserScrollTimeRef.current;

      // Only process if this might be a user scroll (not too recent)
      if (timeSinceLastUserScroll < 100) return;

      const { scrollTop, scrollHeight, clientHeight } = container;
      const distanceFromBottom = scrollHeight - scrollTop - clientHeight;

      // User scrolled far enough up - unlock auto-scroll
      if (distanceFromBottom > UNLOCK_BUFFER && isLockedToBottom) {
        setIsLockedToBottom(false);
      }

      // User scrolled back near bottom - re-lock
      if (distanceFromBottom <= BOTTOM_BUFFER && !isLockedToBottom) {
        setIsLockedToBottom(true);
        scrollToBottomSmart('smooth');
      }
    };

    const handleUserScroll = () => {
      lastUserScrollTimeRef.current = Date.now();
    };

    container.addEventListener('scroll', handleScroll, { passive: true });
    container.addEventListener('wheel', handleUserScroll, { passive: true });
    container.addEventListener('touchmove', handleUserScroll, {
      passive: true,
    });

    return () => {
      container.removeEventListener('scroll', handleScroll);
      container.removeEventListener('wheel', handleUserScroll);
      container.removeEventListener('touchmove', handleUserScroll);
    };
  }, [scrollContainerRef, isLockedToBottom, scrollToBottomSmart]);

  // Initial scroll when messages are loaded
  useEffect(() => {
    if (chatId && activeMessagePath[chatId]?.length > 0) {
      scrollToBottomSmart('smooth');
    }
  }, [chatId, activeMessagePath, scrollToBottomSmart]);

  useEffect(() => {
    return () => {
      if (scrollTimeoutRef.current) {
        clearTimeout(scrollTimeoutRef.current);
      }
      if (animationFrameRef.current) {
        cancelAnimationFrame(animationFrameRef.current);
      }
    };
  }, []);

  return { isLockedToBottom, scrollToBottomSmart };
}
