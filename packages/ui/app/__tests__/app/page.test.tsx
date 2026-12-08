/**
 * Contract of app/page.tsx (Home page, default export):
 *
 * Reads auth state (isAuthenticated, isLoading, login) and the runtime
 * config flag showLandingPage, then:
 *
 * - showLandingPage === false:
 *   - Always renders nothing (null), regardless of auth state.
 *   - When auth has finished loading and the user is NOT authenticated,
 *     triggers IDP login exactly once (via useAuthRedirect).
 *   - When auth has finished loading and the user IS authenticated,
 *     redirects to /home via router.replace exactly once.
 * - showLandingPage === true:
 *   - While auth is loading: renders a loading indicator ("Loading...")
 *     and does NOT trigger login or redirect.
 *   - Authenticated: renders nothing and redirects to /home.
 *   - Unauthenticated: renders the landing page (app title heading and
 *     sign-in UI) and does NOT auto-trigger login.
 */
import { render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// ---- Boundary mocks ----

const mockReplace = jest.fn();
const mockPush = jest.fn();
jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: mockReplace,
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

// Auth session state is a network-backed boundary. page.tsx imports useAuth
// from '@/hooks/auth' while LandingPage imports '@/hooks/auth/use-auth', so
// both paths share one mock state.
const mockLogin = jest.fn();
const mockLogout = jest.fn();
let mockAuthState = {
  isAuthenticated: false,
  isLoading: false,
  user: null as { email?: string } | null,
};
const useAuthMock = () => ({
  ...mockAuthState,
  error: null,
  provider: null,
  login: mockLogin,
  logout: mockLogout,
});
jest.mock('@/hooks/auth', () => ({
  useAuth: () => useAuthMock(),
}));
jest.mock('@/hooks/auth/use-auth', () => ({
  useAuth: () => useAuthMock(),
}));

import Home from '@/app/page';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
import { DEFAULT_RUNTIME_CONFIG } from '@/lib/runtime-config';

function renderHome({
  showLandingPage,
  appTitle = null,
}: {
  showLandingPage: boolean;
  appTitle?: string | null;
}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <RuntimeConfigProvider
        config={{ ...DEFAULT_RUNTIME_CONFIG, showLandingPage, appTitle }}
      >
        <Home />
      </RuntimeConfigProvider>
    </QueryClientProvider>,
  );
}

describe('Home page', () => {
  let logSpy: jest.SpyInstance;
  const originalFetch = global.fetch;

  beforeEach(() => {
    mockReplace.mockClear();
    mockPush.mockClear();
    mockLogin.mockClear();
    mockAuthState = { isAuthenticated: false, isLoading: false, user: null };
    sessionStorage.clear();
    // Network boundary: LandingPage fetches /api/auth/providers via
    // react-query (jsdom has no fetch, so define one).
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        providers: [
          {
            id: 'keycloak',
            displayName: 'Keycloak',
            available: true,
            type: 'oidc',
          },
        ],
      }),
    }) as unknown as typeof fetch;
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  });

  afterEach(() => {
    global.fetch = originalFetch;
    logSpy.mockRestore();
  });

  describe('when the landing page is disabled', () => {
    it('renders nothing and triggers IDP login for unauthenticated users', () => {
      const { container } = renderHome({ showLandingPage: false });

      expect(container).toBeEmptyDOMElement();
      expect(mockLogin).toHaveBeenCalledTimes(1);
      expect(mockReplace).not.toHaveBeenCalled();
    });

    it('renders nothing and redirects authenticated users to /home', () => {
      mockAuthState = { isAuthenticated: true, isLoading: false, user: null };

      const { container } = renderHome({ showLandingPage: false });

      expect(container).toBeEmptyDOMElement();
      expect(mockReplace).toHaveBeenCalledTimes(1);
      expect(mockReplace).toHaveBeenCalledWith('/home');
      expect(mockLogin).not.toHaveBeenCalled();
    });

    it('does not login or redirect while auth is still loading', () => {
      mockAuthState = { isAuthenticated: false, isLoading: true, user: null };

      const { container } = renderHome({ showLandingPage: false });

      expect(container).toBeEmptyDOMElement();
      expect(mockLogin).not.toHaveBeenCalled();
      expect(mockReplace).not.toHaveBeenCalled();
    });
  });

  describe('when the landing page is enabled', () => {
    it('shows a loading indicator while auth is loading', () => {
      mockAuthState = { isAuthenticated: false, isLoading: true, user: null };

      renderHome({ showLandingPage: true });

      expect(screen.getByText('Loading...')).toBeInTheDocument();
      expect(mockLogin).not.toHaveBeenCalled();
      expect(mockReplace).not.toHaveBeenCalled();
    });

    it('renders nothing and redirects to /home when authenticated', () => {
      mockAuthState = { isAuthenticated: true, isLoading: false, user: null };

      const { container } = renderHome({ showLandingPage: true });

      expect(container).toBeEmptyDOMElement();
      expect(mockReplace).toHaveBeenCalledWith('/home');
    });

    it('renders the landing page for unauthenticated users without auto-login', async () => {
      renderHome({ showLandingPage: true, appTitle: 'Test Analytics' });

      // Landing page renders the configured app title
      expect(
        screen.getByRole('heading', { name: 'Test Analytics' }),
      ).toBeInTheDocument();

      // Sign-in UI appears once providers load
      await waitFor(() => {
        expect(
          screen.getByText(/Sign in with Keycloak/i),
        ).toBeInTheDocument();
      });

      expect(mockLogin).not.toHaveBeenCalled();
      expect(mockReplace).not.toHaveBeenCalled();
    });
  });
});
