'use client';

import { useEffect, useRef } from 'react';

/**
 * Attaches an event listener to a target element, cleaning up on unmount.
 * Uses a ref for the handler so callers don't need to memoize it.
 *
 * This is an approved leaf hook — one of the few places useEffect is allowed.
 */
export function useEventListener<K extends keyof WindowEventMap>(
  target: EventTarget | null | undefined,
  event: K,
  handler: (e: WindowEventMap[K]) => void,
  options?: boolean | AddEventListenerOptions,
): void {
  const handlerRef = useRef(handler);

  useEffect(() => {
    handlerRef.current = handler;
  });

  useEffect(() => {
    const el = target;
    if (!el) return;

    const listener = (e: Event) => handlerRef.current(e as WindowEventMap[K]);
    el.addEventListener(event, listener, options);
    return () => el.removeEventListener(event, listener, options);
  }, [target, event, options]);
}
