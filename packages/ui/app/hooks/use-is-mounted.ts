/**
 * Leaf hook: returns true after the component has mounted on the client.
 * Safe for SSR hydration — always returns false on the server and during
 * the first client render, preventing React error #418.
 */

import { useState, useEffect } from 'react';

export function useIsMounted(): boolean {
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    setMounted(true);
  }, []);
  return mounted;
}
