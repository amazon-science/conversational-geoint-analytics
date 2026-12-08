'use client';

import { useEffect, useRef } from 'react';

/**
 * Hands focus back to a trigger when the surface it opened closes.
 *
 * Use it for surfaces that can be closed from outside the trigger (a close
 * button inside the surface, a global shortcut), where the focused element
 * unmounts and the browser drops focus on <body>. Focus is only reclaimed when
 * it was lost that way; if the user has already moved focus to another
 * control, it stays there.
 *
 * Args:
 *   isOpen: whether the surface is currently open.
 *   triggerRef: the control that opens the surface.
 *
 * This is a leaf hook — one of the few places useEffect is allowed.
 */
export function useReturnFocusOnClose(
  isOpen: boolean,
  triggerRef: React.RefObject<HTMLElement | null>,
): void {
  const wasOpen = useRef(isOpen);

  useEffect(() => {
    const didClose = wasOpen.current && !isOpen;
    wasOpen.current = isOpen;
    if (!didClose) return;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    triggerRef.current?.focus();
  }, [isOpen, triggerRef]);
}
