'use client';

import { createContext, useContext, type ReactNode } from 'react';
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from '@/lib/runtime-config';

/**
 * Holds the public runtime configuration read server-side and passed down to
 * the client. Client components consume it via {@link useRuntimeConfig} instead
 * of reading `process.env.NEXT_PUBLIC_*` (which is frozen at build time).
 *
 * The default value is only used if a component renders outside the provider
 * (e.g. isolated unit tests); in the running app the root layout always supplies
 * the request-time config.
 */
const RuntimeConfigContext = createContext<PublicRuntimeConfig>(
  DEFAULT_RUNTIME_CONFIG,
);

export function RuntimeConfigProvider({
  config,
  children,
}: {
  config: PublicRuntimeConfig;
  children: ReactNode;
}) {
  return (
    <RuntimeConfigContext.Provider value={config}>
      {children}
    </RuntimeConfigContext.Provider>
  );
}

/** Read the public runtime configuration injected by the server. */
export function useRuntimeConfig(): PublicRuntimeConfig {
  return useContext(RuntimeConfigContext);
}
