/**
 * Contract of hooks/auth/use-auth-providers.tsx (useAuthProviders):
 *
 * Returns { providers, isLoading, hasProviders, defaultProvider } backed by
 * a react-query query keyed 'auth-providers'.
 *
 * Data source priority:
 * 1. Runtime API: GET /api/auth/providers (JSON). On an OK response, each
 *    entry of data.providers is mapped to
 *    { id, name: displayName, available, type } — i.e. the API's
 *    `displayName` becomes the hook's `name`, and `available` is passed
 *    through verbatim (even false).
 * 2. Fallback (non-OK response OR fetch throwing): client-side detection via
 *    getAvailableProviders()/AUTH_PROVIDERS from lib/auth/providers. Each
 *    detected provider id is mapped from the registry with available: true
 *    and the registry's displayName/type. (In jsdom the hostname is
 *    localhost, so detection runs in development mode: providers whose
 *    NEXT_PUBLIC_*_CLIENT_ID env var is set win; with none set, Keycloak is
 *    the development default.)
 *
 * Derived fields:
 * - providers defaults to [] while loading.
 * - hasProviders is true iff at least one provider was resolved.
 * - defaultProvider is the id of the FIRST provider, undefined when none.
 * - isLoading mirrors the query's loading state (true before resolution,
 *   false after).
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React, { type ReactNode } from 'react';
import { useAuthProviders } from '@/hooks/auth/use-auth-providers';

// Network boundary
const mockFetch = jest.fn();

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        {children}
      </QueryClientProvider>
    );
  };
}

const ENV_KEYS = [
  'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
  'NEXT_PUBLIC_COGNITO_CLIENT_ID',
  'NEXT_PUBLIC_MICROSOFT_CLIENT_ID',
];
const savedEnv: Record<string, string | undefined> = {};

let logSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;

beforeEach(() => {
  global.fetch = mockFetch as unknown as typeof fetch;
  mockFetch.mockReset();
  // The hook logs its results; keep test output clean.
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  for (const key of ENV_KEYS) {
    savedEnv[key] = process.env[key];
    delete process.env[key];
  }
});

afterEach(() => {
  logSpy.mockRestore();
  warnSpy.mockRestore();
  for (const key of ENV_KEYS) {
    if (savedEnv[key] === undefined) delete process.env[key];
    else process.env[key] = savedEnv[key];
  }
});

describe('useAuthProviders — runtime API path', () => {
  it('maps API providers (displayName -> name) and derives defaults', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({
        providers: [
          {
            id: 'keycloak',
            displayName: 'Keycloak SSO',
            available: true,
            type: 'oidc',
          },
          {
            id: 'cognito',
            displayName: 'Amazon Cognito',
            available: false,
            type: 'native',
          },
        ],
      }),
    });

    const { result } = renderHook(() => useAuthProviders(), {
      wrapper: createWrapper(),
    });

    // Initially loading with empty providers
    expect(result.current.isLoading).toBe(true);
    expect(result.current.providers).toEqual([]);
    expect(result.current.hasProviders).toBe(false);
    expect(result.current.defaultProvider).toBeUndefined();

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.providers).toEqual([
      { id: 'keycloak', name: 'Keycloak SSO', available: true, type: 'oidc' },
      {
        id: 'cognito',
        name: 'Amazon Cognito',
        available: false,
        type: 'native',
      },
    ]);
    expect(result.current.hasProviders).toBe(true);
    // defaultProvider is the FIRST provider's id
    expect(result.current.defaultProvider).toBe('keycloak');

    // It queried the runtime API endpoint, not the fallback
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/auth/providers',
      expect.objectContaining({ method: 'GET' }),
    );
  });

  it('reports no providers when the API returns an empty list', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ providers: [] }),
    });

    const { result } = renderHook(() => useAuthProviders(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.providers).toEqual([]);
    expect(result.current.hasProviders).toBe(false);
    expect(result.current.defaultProvider).toBeUndefined();
  });
});

describe('useAuthProviders — client-side fallback path', () => {
  it('falls back to registry detection when the API returns non-OK', async () => {
    // Configure an explicit provider so detection is deterministic.
    process.env.NEXT_PUBLIC_MICROSOFT_CLIENT_ID = 'ms-client-id';
    mockFetch.mockResolvedValue({ ok: false, status: 500 });

    const { result } = renderHook(() => useAuthProviders(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.providers).toEqual([
      { id: 'microsoft', name: 'Microsoft', available: true, type: 'native' },
    ]);
    expect(result.current.hasProviders).toBe(true);
    expect(result.current.defaultProvider).toBe('microsoft');
  });

  it('falls back to registry detection when fetch throws (network error)', async () => {
    process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID = 'cog-client-id';
    mockFetch.mockRejectedValue(new Error('network down'));

    const { result } = renderHook(() => useAuthProviders(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.providers).toEqual([
      {
        id: 'cognito',
        name: 'Amazon Cognito',
        available: true,
        type: 'native',
      },
    ]);
    expect(result.current.defaultProvider).toBe('cognito');
  });

  it('defaults to Keycloak in development when nothing is configured', async () => {
    // No NEXT_PUBLIC_* client ids set; jsdom hostname is localhost, so the
    // registry's development default (Keycloak) kicks in.
    mockFetch.mockRejectedValue(new Error('offline'));

    const { result } = renderHook(() => useAuthProviders(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.providers).toEqual([
      { id: 'keycloak', name: 'Keycloak', available: true, type: 'oidc' },
    ]);
    expect(result.current.hasProviders).toBe(true);
    expect(result.current.defaultProvider).toBe('keycloak');
  });
});
