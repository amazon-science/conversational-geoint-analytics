/**
 * Contract of app/providers.tsx (Providers, client component):
 *
 * - Composes the app-wide provider stack and renders `children` inside a
 *   full-height main region.
 * - Initializes the singleton routerService with the Next.js app router so
 *   non-React code can navigate (routerService.isReady() becomes true and
 *   routerService.navigate(url) performs client-side navigation).
 * - Provides the runtime config to descendants via useRuntimeConfig();
 *   when the `runtimeConfig` prop is omitted, DEFAULT_RUNTIME_CONFIG is
 *   provided instead.
 * - Route guarding (RouteGuard, internal):
 *   - Public routes — exactly proxy.ts's list, isPublicRoute from
 *     lib/auth/cookie-constants ('/', '/auth', '/api/auth', '/vendor' and
 *     their subpaths) — render children without any auth check.
 *   - Non-public routes render children through AuthGuard:
 *     - while the session is loading, children are hidden and a
 *       "Verifying authentication..." indicator is shown;
 *     - unauthenticated users see a "signing you back in" message and are
 *       sent into the login flow (a full-page navigation, not a push to '/');
 *     - authenticated users see the children.
 *   - Prefix matching is on path segments: '/authother' is NOT public.
 */
import { render, screen } from '@testing-library/react';
import React from 'react';

// ---- Boundary mocks ----

const mockPush = jest.fn();
const mockReplace = jest.fn();
let mockPathname = '/';

jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: mockReplace,
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
  usePathname: () => mockPathname,
}));

// Better-Auth session (network boundary consumed by the real AuthProvider)
let mockSession: {
  data: { user: { id: string; email: string } } | null;
  isPending: boolean;
  error: unknown;
} = { data: null, isPending: false, error: null };

jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: {
    signIn: { social: jest.fn() },
    signOut: jest.fn(),
  },
  useSession: () => mockSession,
}));

// jsdom lacks matchMedia (needed by next-themes with enableSystem)
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: jest.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: jest.fn(),
    removeListener: jest.fn(),
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    dispatchEvent: jest.fn(),
  })),
});

import { Providers } from '@/app/providers';
import { routerService } from '@/lib/services/router-service';
import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';
import { DEFAULT_RUNTIME_CONFIG } from '@/lib/runtime-config';

function ConfigProbe() {
  const config = useRuntimeConfig();
  return (
    <div data-testid="config-probe">
      {config.appTitle ?? 'no-title'}|{config.defaultAuthProvider}
    </div>
  );
}

describe('Providers', () => {
  let logSpy: jest.SpyInstance;
  let debugSpy: jest.SpyInstance;
  let warnSpy: jest.SpyInstance;

  beforeEach(() => {
    mockPush.mockClear();
    mockReplace.mockClear();
    mockPathname = '/';
    mockSession = { data: null, isPending: false, error: null };
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    debugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {});
    warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  });

  afterEach(() => {
    logSpy.mockRestore();
    debugSpy.mockRestore();
    warnSpy.mockRestore();
  });

  it('renders children on the public root route inside a main region', () => {
    render(
      <Providers>
        <div data-testid="child">hello</div>
      </Providers>,
    );

    const child = screen.getByTestId('child');
    expect(child).toBeInTheDocument();
    expect(screen.getByRole('main')).toContainElement(child);
  });

  it('renders children on public subpaths without requiring auth', () => {
    mockPathname = '/auth/callback';
    mockSession = { data: null, isPending: false, error: null };

    render(
      <Providers>
        <div data-testid="child">callback</div>
      </Providers>,
    );

    expect(screen.getByTestId('child')).toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it.each(['/api/auth/callback/keycloak', '/vendor/plotly.min.js'])(
    'treats %s as public, matching the server-side list',
    (pathname) => {
      mockPathname = pathname;
      mockSession = { data: null, isPending: false, error: null };

      render(
        <Providers>
          <div data-testid="child">public</div>
        </Providers>,
      );

      expect(screen.getByTestId('child')).toBeInTheDocument();
    },
  );

  it('does not treat a non-segment prefix like /authother as public', () => {
    // The guard starts the login flow via window.location, which jsdom reports
    // through console.error — swallow it.
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    try {
      mockPathname = '/authother';
      mockSession = { data: null, isPending: false, error: null };

      render(
        <Providers>
          <div data-testid="child">secret</div>
        </Providers>,
      );

      // Not public + unauthenticated → guarded away into the login flow (a
      // full-page navigation, not a client-side push to '/').
      expect(screen.queryByTestId('child')).not.toBeInTheDocument();
      expect(mockPush).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('hides children on protected routes for unauthenticated users and starts the login flow', () => {
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    try {
      mockPathname = '/home';
      mockSession = { data: null, isPending: false, error: null };

      render(
        <Providers>
          <div data-testid="child">protected</div>
        </Providers>,
      );

      expect(screen.queryByTestId('child')).not.toBeInTheDocument();
      // A visible message, never a blank page or a client-side push to '/'.
      expect(screen.getByText(/signing you back in/i)).toBeInTheDocument();
      expect(mockPush).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('shows a verification indicator on protected routes while the session loads', () => {
    mockPathname = '/home';
    mockSession = { data: null, isPending: true, error: null };

    render(
      <Providers>
        <div data-testid="child">protected</div>
      </Providers>,
    );

    expect(screen.queryByTestId('child')).not.toBeInTheDocument();
    expect(
      screen.getByText(/Verifying authentication/i),
    ).toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('renders children on protected routes for authenticated users', () => {
    mockPathname = '/workspace/abc-123';
    mockSession = {
      data: { user: { id: 'u1', email: 'a@example.com' } },
      isPending: false,
      error: null,
    };

    render(
      <Providers>
        <div data-testid="child">workspace</div>
      </Providers>,
    );

    expect(screen.getByTestId('child')).toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('provides the supplied runtime config to descendants', () => {
    render(
      <Providers
        runtimeConfig={{
          ...DEFAULT_RUNTIME_CONFIG,
          appTitle: 'Custom Title',
          defaultAuthProvider: 'cognito',
        }}
      >
        <ConfigProbe />
      </Providers>,
    );

    expect(screen.getByTestId('config-probe')).toHaveTextContent(
      'Custom Title|cognito',
    );
  });

  it('falls back to DEFAULT_RUNTIME_CONFIG when no runtimeConfig prop is given', () => {
    render(
      <Providers>
        <ConfigProbe />
      </Providers>,
    );

    expect(screen.getByTestId('config-probe')).toHaveTextContent(
      `no-title|${DEFAULT_RUNTIME_CONFIG.defaultAuthProvider}`,
    );
  });

  it('initializes the router service so non-React code can navigate', () => {
    render(
      <Providers>
        <div>content</div>
      </Providers>,
    );

    expect(routerService.isReady()).toBe(true);

    routerService.navigate('/somewhere');
    expect(mockPush).toHaveBeenCalledWith('/somewhere');
  });
});
