/**
 * Contract of app/auth/callback/page.tsx (OAuth2 callback page, default export):
 *
 * Reads auth state (isAuthenticated, isLoading, user, logout), URL search
 * params, and runtime config, then renders exactly one of these states:
 *
 * - While auth is loading (no error/conflict): a "Completing sign in..."
 *   spinner.
 * - `?error=<msg>` in the URL: shows <msg> in an error card, then redirects
 *   to `/` after 3 seconds.
 * - Authenticated with no email conflict: shows "Authentication complete!
 *   Redirecting..." and redirects to `/` — or to a `returnUrl` previously
 *   stashed in sessionStorage (which is consumed).
 * - Not loading and NOT authenticated: shows "Authentication failed. Please
 *   try again." and redirects to `/` after 3 seconds.
 * - Email conflict (sessionStorage `attemptedAuthEmail` differs from the
 *   authenticated user's email): renders a "Choose Account" card showing both
 *   emails with two actions:
 *     * "Continue as <current>": clears attemptedAuthEmail, pushes `/`, and
 *       swaps to a "Continuing with provider account..." spinner.
 *     * "Switch to <attempted>": stores attemptedAuthEmail for after logout,
 *       fetches the ID token from /api/auth/get-id-token, calls logout(),
 *       and navigates the browser to the Keycloak end-session endpoint
 *       (built from runtime config, falling back to localhost:8080/fangorn)
 *       with `id_token_hint` when a token was retrieved, or `client_id`
 *       (runtime config / 'fangorn-ui') when it was not; always with
 *       `post_logout_redirect_uri` = window.location.origin. Meanwhile a
 *       "Signing out and redirecting..." spinner is shown.
 * - Header logo: /logo-dark.png when the (resolved) theme is dark, otherwise
 *   /logo-light.png.
 */
import { render, screen, act, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';
import AuthCallback from '@/app/auth/callback/page';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from '@/lib/runtime-config';

// ---- Boundary mocks ----

const mockPush = jest.fn();
let mockSearchParams = new URLSearchParams();
jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
  useSearchParams: () => mockSearchParams,
}));

// Auth session state is a network-backed boundary.
const mockLogout = jest.fn();
let mockAuthState: {
  isAuthenticated: boolean;
  isLoading: boolean;
  user: { email?: string } | null;
} = { isAuthenticated: false, isLoading: true, user: null };
jest.mock('@/hooks/auth', () => ({
  useAuth: () => ({
    ...mockAuthState,
    error: null,
    login: jest.fn(),
    logout: mockLogout,
  }),
}));

// The shared lucide-react mock does not export the User icon this page
// needs; extend it for this suite only.
jest.mock('lucide-react', () => {
  const actual = jest.requireActual('lucide-react');
  const ReactLib = jest.requireActual('react');
  const make = (name: string) => {
    const Icon = ReactLib.forwardRef(
      (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
        ReactLib.createElement('svg', {
          ref,
          'data-testid': `lucide-${name.toLowerCase()}`,
          ...props,
        }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return {
    ...actual,
    User: make('User'),
  };
});

let mockTheme = 'light';
let mockResolvedTheme = 'light';
jest.mock('next-themes', () => ({
  useTheme: () => ({
    theme: mockTheme,
    resolvedTheme: mockResolvedTheme,
    setTheme: jest.fn(),
  }),
}));

// Network boundary for the ID-token fetch during sign-out.
const mockFetch = jest.fn();

// The page logs the Keycloak logout URL right before assigning
// window.location.href (which jsdom cannot perform and reports via
// console.error). Capture the former, silence the latter.
let logSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;

function renderPage(config: Partial<PublicRuntimeConfig> = {}) {
  return render(
    <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, ...config }}>
      <AuthCallback />
    </RuntimeConfigProvider>,
  );
}

/** Extract the Keycloak logout URL the page navigates to. */
async function loggedLogoutUrl(): Promise<URL> {
  await waitFor(() => {
    expect(
      logSpy.mock.calls.some(
        (c) => c[0] === 'Redirecting to Keycloak logout:',
      ),
    ).toBe(true);
  });
  const call = logSpy.mock.calls.find(
    (c) => c[0] === 'Redirecting to Keycloak logout:',
  )!;
  return new URL(call[1] as string);
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mockSearchParams = new URLSearchParams();
  mockAuthState = { isAuthenticated: false, isLoading: true, user: null };
  mockTheme = 'light';
  mockResolvedTheme = 'light';
  global.fetch = mockFetch as unknown as typeof fetch;
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  logSpy.mockRestore();
  errorSpy.mockRestore();
  warnSpy.mockRestore();
});

describe('AuthCallback page', () => {
  it('shows a "Completing sign in..." spinner while auth is loading', () => {
    mockAuthState = { isAuthenticated: false, isLoading: true, user: null };
    renderPage();

    expect(screen.getByText('Completing sign in...')).toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
    expect(
      screen.queryByText('Authentication failed. Please try again.'),
    ).not.toBeInTheDocument();
  });

  it('shows the error param and redirects to / after 3 seconds', () => {
    jest.useFakeTimers();
    try {
      mockSearchParams = new URLSearchParams('error=access_denied');
      mockAuthState = { isAuthenticated: false, isLoading: false, user: null };
      renderPage();

      expect(screen.getByText('access_denied')).toBeInTheDocument();
      // Error state suppresses the spinner and status messages.
      expect(
        screen.queryByText('Completing sign in...'),
      ).not.toBeInTheDocument();

      expect(mockPush).not.toHaveBeenCalled();
      act(() => {
        jest.advanceTimersByTime(2999);
      });
      expect(mockPush).not.toHaveBeenCalled();
      act(() => {
        jest.advanceTimersByTime(1);
      });
      expect(mockPush).toHaveBeenCalledWith('/');
    } finally {
      jest.useRealTimers();
    }
  });

  it('redirects authenticated users to / and shows the completion message', () => {
    mockAuthState = {
      isAuthenticated: true,
      isLoading: false,
      user: { email: 'ana@example.com' },
    };
    renderPage();

    expect(
      screen.getByText('Authentication complete! Redirecting...'),
    ).toBeInTheDocument();
    expect(mockPush).toHaveBeenCalledWith('/');
  });

  it('consumes a stored returnUrl and redirects there instead of /', () => {
    sessionStorage.setItem('returnUrl', '/maps/42');
    mockAuthState = {
      isAuthenticated: true,
      isLoading: false,
      user: { email: 'ana@example.com' },
    };
    renderPage();

    expect(mockPush).toHaveBeenCalledWith('/maps/42');
    expect(mockPush).not.toHaveBeenCalledWith('/');
    expect(sessionStorage.getItem('returnUrl')).toBeNull();
  });

  it('shows a failure message and delayed redirect when auth completes unauthenticated', () => {
    jest.useFakeTimers();
    try {
      mockAuthState = { isAuthenticated: false, isLoading: false, user: null };
      renderPage();

      expect(
        screen.getByText('Authentication failed. Please try again.'),
      ).toBeInTheDocument();
      act(() => {
        jest.advanceTimersByTime(3000);
      });
      expect(mockPush).toHaveBeenCalledWith('/');
    } finally {
      jest.useRealTimers();
    }
  });

  describe('email conflict resolution', () => {
    beforeEach(() => {
      sessionStorage.setItem('attemptedAuthEmail', 'other@example.com');
      mockAuthState = {
        isAuthenticated: true,
        isLoading: false,
        user: { email: 'ana@example.com' },
      };
    });

    it('renders the Choose Account card with both emails and no auto-redirect', () => {
      renderPage();

      expect(screen.getByText('Choose Account')).toBeInTheDocument();
      expect(screen.getByText('ana@example.com')).toBeInTheDocument();
      expect(screen.getByText('other@example.com')).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Continue as ana@example.com' }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Switch to other@example.com' }),
      ).toBeInTheDocument();
      expect(mockPush).not.toHaveBeenCalled();
    });

    it('does NOT flag a conflict when the attempted email matches the user', () => {
      sessionStorage.setItem('attemptedAuthEmail', 'ana@example.com');
      mockAuthState.user = { email: 'Ana@Example.com' }; // case-insensitive
      renderPage();

      expect(screen.queryByText('Choose Account')).not.toBeInTheDocument();
      expect(mockPush).toHaveBeenCalledWith('/');
      expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
    });

    it('"Continue as" clears the attempted email, redirects home, and shows the continue spinner', async () => {
      const user = userEvent.setup();
      renderPage();

      await user.click(
        screen.getByRole('button', { name: 'Continue as ana@example.com' }),
      );

      expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
      expect(mockPush).toHaveBeenCalledWith('/');
      expect(
        screen.getByText('Continuing with provider account...'),
      ).toBeInTheDocument();
      // The conflict card is replaced by the resolving spinner.
      expect(screen.queryByText('Choose Account')).not.toBeInTheDocument();
    });

    it('"Switch to" signs out and navigates to Keycloak logout with id_token_hint', async () => {
      mockFetch.mockResolvedValue({
        ok: true,
        json: async () => ({ idToken: 'tok-123' }),
      });
      mockLogout.mockResolvedValue(undefined);
      const user = userEvent.setup();
      renderPage({
        keycloakUrl: 'https://kc.example.com',
        keycloakRealm: 'myrealm',
      });

      await user.click(
        screen.getByRole('button', { name: 'Switch to other@example.com' }),
      );

      // Spinner swaps in immediately with the sign-out message.
      expect(
        screen.getByText('Signing out and redirecting...'),
      ).toBeInTheDocument();

      const url = await loggedLogoutUrl();
      expect(url.origin).toBe('https://kc.example.com');
      expect(url.pathname).toBe(
        '/realms/myrealm/protocol/openid-connect/logout',
      );
      expect(url.searchParams.get('id_token_hint')).toBe('tok-123');
      expect(url.searchParams.get('post_logout_redirect_uri')).toBe(
        window.location.origin,
      );
      // client_id is only a fallback when no ID token is available.
      expect(url.searchParams.get('client_id')).toBeNull();

      // ID token fetched from the app API with cookies, app logout invoked,
      // and the attempted email preserved for after re-auth.
      expect(mockFetch).toHaveBeenCalledWith('/api/auth/get-id-token', {
        credentials: 'include',
      });
      expect(mockLogout).toHaveBeenCalled();
      expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
        'other@example.com',
      );
    });

    it('falls back to client_id and default Keycloak config when the token endpoint fails', async () => {
      mockFetch.mockResolvedValue({
        ok: false,
        text: async () => 'no session',
      });
      mockLogout.mockResolvedValue(undefined);
      const user = userEvent.setup();
      renderPage(); // keycloakUrl/realm/clientId all null -> defaults

      await user.click(
        screen.getByRole('button', { name: 'Switch to other@example.com' }),
      );

      const url = await loggedLogoutUrl();
      expect(url.origin).toBe('http://localhost:8080');
      expect(url.pathname).toBe(
        '/realms/fangorn/protocol/openid-connect/logout',
      );
      expect(url.searchParams.get('id_token_hint')).toBeNull();
      expect(url.searchParams.get('client_id')).toBe('fangorn-ui');
      expect(url.searchParams.get('post_logout_redirect_uri')).toBe(
        window.location.origin,
      );
    });

    it('still logs out via client_id when the token fetch throws', async () => {
      mockFetch.mockRejectedValue(new Error('network down'));
      mockLogout.mockResolvedValue(undefined);
      const user = userEvent.setup();
      renderPage({ keycloakClientId: 'custom-client' });

      await user.click(
        screen.getByRole('button', { name: 'Switch to other@example.com' }),
      );

      const url = await loggedLogoutUrl();
      expect(url.searchParams.get('client_id')).toBe('custom-client');
      expect(url.searchParams.get('id_token_hint')).toBeNull();
      expect(mockLogout).toHaveBeenCalled();
    });
  });

  describe('logo theming', () => {
    it('uses the dark logo when the resolved system theme is dark', () => {
      mockTheme = 'system';
      mockResolvedTheme = 'dark';
      renderPage();

      expect(screen.getByAltText('Logo')).toHaveAttribute(
        'src',
        '/logo-dark.png',
      );
    });

    it('uses the light logo for an explicit light theme', () => {
      mockTheme = 'light';
      mockResolvedTheme = 'dark'; // must be ignored when theme is explicit
      renderPage();

      expect(screen.getByAltText('Logo')).toHaveAttribute(
        'src',
        '/logo-light.png',
      );
    });
  });
});
