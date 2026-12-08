'use client';

import { useRef } from 'react';
import { useMessageStore } from '@/lib/store/message/message-slice';

/**
 * Provider component that initializes SSE handlers for messaging
 * This should be added near the root of the application to ensure
 * SSE streaming functionality is available throughout the app
 */
export function MessageProvider({ children }: { children: React.ReactNode }) {
  const { initializeHandlers } = useMessageStore();
  const initializedRef = useRef<true | null>(null);

  // Initialize SSE handlers once (ref guard, no useEffect needed)
  if (initializedRef.current == null) {
    initializedRef.current = true;
    initializeHandlers();
  }

  return <>{children}</>;
}
