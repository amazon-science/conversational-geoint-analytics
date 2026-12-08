'use client';

import { QueryClientProvider } from '@tanstack/react-query';
import { queryClient } from '@/lib/react-query';
import { ReactNode } from 'react';
import dynamic from 'next/dynamic';

const devToolsEnabled = process.env.UI_DEV_TOOLS_ENABLED === 'true';

const ReactQueryDevtools = devToolsEnabled
  ? dynamic(
      () =>
        import('@tanstack/react-query-devtools').then(
          (m) => m.ReactQueryDevtools,
        ),
      { ssr: false },
    )
  : () => null;

interface QueryProviderProps {
  children: ReactNode;
}

export function QueryProvider({ children }: QueryProviderProps) {
  return (
    <QueryClientProvider client={queryClient}>
      {children}
      <ReactQueryDevtools initialIsOpen={false} />
    </QueryClientProvider>
  );
}
