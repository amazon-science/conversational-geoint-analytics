/**
 * Contract for components/providers/query-provider.tsx
 *
 * Exports <QueryProvider> which:
 *  1. Renders its children inside a @tanstack/react-query
 *     QueryClientProvider wired to the SHARED singleton queryClient from
 *     lib/react-query — so useQuery/useQueryClient anywhere under the
 *     provider hit the same cache the rest of the app (and plugin bridge)
 *     uses.
 *  2. Renders React Query devtools ONLY when UI_DEV_TOOLS_ENABLED === 'true'
 *     at module load; otherwise the devtools slot renders nothing (null),
 *     adding no extra DOM.
 *
 * Boundaries mocked: jose (ESM crypto pulled in transitively via
 * lib/react-query -> lib/api/client) and next/dynamic (framework boundary —
 * the real devtools component renders null under NODE_ENV=test, so the
 * enabled/disabled branch is only observable via whether dynamic() is used).
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

jest.mock('jose', () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

// Track every dynamic() call across module registries (isolateModules re-runs
// the factory, but this array lives in the test-file closure). `var` +
// `mock` prefix: jest hoists the jest.mock factory above imports, and the
// source module may call dynamic() during import — before a `const` here
// would initialize.
// eslint-disable-next-line no-var
var mockDynamicCalls: unknown[][];
jest.mock('next/dynamic', () => ({
  __esModule: true,
  default: (...args: unknown[]) => {
    (mockDynamicCalls ??= []).push(args);
    return function DevtoolsStub() {
      return <div data-testid="devtools-stub" />;
    };
  },
}));
const dynamicCalls = (mockDynamicCalls ??= []);

import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { QueryProvider } from '@/components/providers/query-provider';
import { queryClient as sharedQueryClient } from '@/lib/react-query';

let capturedClient: QueryClient | null = null;

function ClientProbe() {
  capturedClient = useQueryClient();
  return <div data-testid="probe">probe</div>;
}

beforeEach(() => {
  capturedClient = null;
  sharedQueryClient.clear();
});

describe('QueryProvider', () => {
  it('renders children and provides the shared singleton queryClient', () => {
    render(
      <QueryProvider>
        <ClientProbe />
      </QueryProvider>,
    );
    expect(screen.getByTestId('probe')).toHaveTextContent('probe');
    expect(capturedClient).toBe(sharedQueryClient);
  });

  it('children can read data seeded into the shared cache', () => {
    sharedQueryClient.setQueryData(['test-key'], { value: 'seeded' });

    function CacheProbe() {
      const qc = useQueryClient();
      const data = qc.getQueryData<{ value: string }>(['test-key']);
      return <div data-testid="cache">{data?.value ?? 'missing'}</div>;
    }

    render(
      <QueryProvider>
        <CacheProbe />
      </QueryProvider>,
    );
    expect(screen.getByTestId('cache')).toHaveTextContent('seeded');
  });

  it('renders no devtools when UI_DEV_TOOLS_ENABLED is not "true" (dynamic never invoked)', () => {
    // Module already loaded (top-level import) with the env var unset — the
    // disabled branch must not have called next/dynamic at all.
    expect(dynamicCalls).toHaveLength(0);

    const { container } = render(
      <QueryProvider>
        <span data-testid="only-child">child</span>
      </QueryProvider>,
    );
    // QueryClientProvider renders no DOM of its own; with devtools disabled
    // the provider's output is exactly the children.
    expect(screen.queryByTestId('devtools-stub')).toBeNull();
    expect(container.children).toHaveLength(1);
    expect(container.firstChild).toBe(screen.getByTestId('only-child'));
  });

  it('creates and renders the lazy devtools component when UI_DEV_TOOLS_ENABLED is "true" at module load', () => {
    const prev = process.env.UI_DEV_TOOLS_ENABLED;
    process.env.UI_DEV_TOOLS_ENABLED = 'true';
    const callsBefore = dynamicCalls.length;
    try {
      // isolateModules gives a fresh module registry (fresh React included),
      // so render with THAT registry's React/ReactDOM to avoid dual-React
      // hooks errors. RTL can't be re-required inside a test (it registers
      // lifecycle hooks), so use react-dom/client directly.
      jest.isolateModules(() => {

        const freshReact = require('react');
        const freshClient = require('react-dom/client');
        const { QueryProvider: FreshQueryProvider } =
          require('@/components/providers/query-provider');


        // Enabled branch: next/dynamic was invoked exactly once at module load
        expect(dynamicCalls).toHaveLength(callsBefore + 1);

        const host = document.createElement('div');
        document.body.appendChild(host);
        const root = freshClient.createRoot(host);
        freshReact.act(() => {
          root.render(
            freshReact.createElement(
              FreshQueryProvider,
              null,
              freshReact.createElement(
                'div',
                { 'data-testid': 'devtools-child' },
                'still renders',
              ),
            ),
          );
        });
        // Children render AND the dynamic devtools component is mounted
        const child = host.querySelector('[data-testid="devtools-child"]');
        expect(child?.textContent).toBe('still renders');
        expect(host.querySelector('[data-testid="devtools-stub"]')).not.toBeNull();
        freshReact.act(() => root.unmount());
        host.remove();
      });
    } finally {
      if (prev === undefined) delete process.env.UI_DEV_TOOLS_ENABLED;
      else process.env.UI_DEV_TOOLS_ENABLED = prev;
    }
  });
});
