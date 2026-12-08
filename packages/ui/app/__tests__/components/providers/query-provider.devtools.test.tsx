/**
 * CONTRACT (query-provider.tsx — devtools-enabled branch):
 *
 * - The UI_DEV_TOOLS_ENABLED flag is read once at module load. When it is
 *   'true', QueryProvider lazily mounts the React Query devtools (client-side
 *   only, via next/dynamic with ssr: false).
 * - Enabling devtools must NOT break the provider contract: children still
 *   render, and descendant useQuery hooks still resolve against the shared
 *   QueryClient.
 *
 * The flag is captured at import time, so this branch lives in its own test
 * file where the env var is set before the module is required.
 */

import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { useQuery } from '@tanstack/react-query';
import { queryClient } from '@/lib/react-query';

// Boundary mock: give the devtools package a detectable marker so we can
// assert the enabled branch actually mounts it.
jest.mock('@tanstack/react-query-devtools', () => ({
  ReactQueryDevtools: () => (
    <div data-testid="react-query-devtools">devtools</div>
  ),
}));

// Must be set before the module under test is loaded (import statements
// hoist; require below does not). Saved/restored so the flag does not leak
// into other test files running in the same jest worker process.
const originalDevToolsFlag = process.env.UI_DEV_TOOLS_ENABLED;
process.env.UI_DEV_TOOLS_ENABLED = 'true';

afterAll(() => {
  if (originalDevToolsFlag === undefined) {
    delete process.env.UI_DEV_TOOLS_ENABLED;
  } else {
    process.env.UI_DEV_TOOLS_ENABLED = originalDevToolsFlag;
  }
});


const { QueryProvider } = require('@/components/providers/query-provider') as {
  QueryProvider: React.ComponentType<{ children: React.ReactNode }>;
};

function DataProbe() {
  const { data, isSuccess } = useQuery({
    queryKey: ['query-provider-devtools-test'],
    queryFn: async () => 'data with devtools on',
  });
  return <div data-testid="query-data">{isSuccess ? data : 'loading'}</div>;
}

describe('QueryProvider with UI_DEV_TOOLS_ENABLED=true', () => {
  afterEach(() => {
    queryClient.clear();
  });

  it('mounts the devtools and still renders children', async () => {
    render(
      <QueryProvider>
        <div data-testid="child">app content</div>
      </QueryProvider>,
    );
    expect(screen.getByTestId('child')).toBeInTheDocument();
    // next/dynamic resolves the devtools import asynchronously
    await waitFor(() =>
      expect(screen.getByTestId('react-query-devtools')).toBeInTheDocument(),
    );
  });

  it('still provides a functioning query client to descendants', async () => {
    render(
      <QueryProvider>
        <DataProbe />
      </QueryProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId('query-data')).toHaveTextContent(
        'data with devtools on',
      ),
    );
    expect(queryClient.getQueryData(['query-provider-devtools-test'])).toBe(
      'data with devtools on',
    );
  });
});
