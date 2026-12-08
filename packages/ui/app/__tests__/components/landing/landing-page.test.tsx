/**
 * Contract of components/landing/landing-page.tsx (LandingPage):
 *
 * Rendering:
 * - Shows a logo image whose src depends on the resolved theme
 *   (dark -> /logo-dark.png, otherwise /logo-light.png; theme==='system'
 *   defers to resolvedTheme).
 * - Shows the app title from runtime config (fallback 'Fangorn') and the
 *   subtitle only when configured.
 * - While providers are loading: shows a spinner, no sign-in controls.
 * - When no providers are available: shows a "No authentication providers
 *   configured" help panel.
 * - Single provider: email input + one "Sign in with <name>" button.
 * - Multiple providers: outline buttons for every provider EXCEPT the first,
 *   an "Or" divider, then the email input + primary button for the first
 *   provider.
 * - If already authenticated (and no conflict): a green banner "You are
 *   currently signed in as <email>".
 *
 * Behavior:
 * - Email state initializes from sessionStorage key 'attemptedAuthEmail'
 *   (and removes the key).
 * - Submitting with an empty email shows a validation error and does NOT
 *   call login; typing afterwards clears the error.
 * - Submit (button click or Enter key) with a valid email:
 *   checks /api/auth/get-session; if no conflicting session, stores the
 *   lowercased email in sessionStorage.attemptedAuthEmail and calls
 *   login(firstProviderId, email); shows a spinner and disables controls.
 * - If authenticated as a different email than entered: shows the
 *   "Authentication Conflict Detected" alert (naming both emails) and does
 *   not call login. Cancel clears the email + hides the alert.
 *   "Sign Out & Clear Sessions" calls logout and persists the attempted
 *   email to sessionStorage.
 * - If /api/auth/get-session returns a session with a different email:
 *   shows the conflict alert and reloads the page; login is not called.
 *   (jsdom 30 locks window.location, so the reload itself is asserted via
 *   its sibling observable effects: alert shown, no login, no storage.)
 * - Clicking a secondary provider button calls login(providerId) and, when
 *   an email containing '@' is present, stores it (lowercased) in
 *   sessionStorage for post-OAuth conflict detection.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';

// ---- Boundary mocks (hooks layer + theme lib) ----

const mockLogin = jest.fn();
const mockLogout = jest.fn().mockResolvedValue(undefined);

let mockAuthState: {
  user: { email?: string } | null;
  isAuthenticated: boolean;
} = { user: null, isAuthenticated: false };

let mockProvidersState: {
  providers: { id: string; name: string; available: boolean; type: string }[];
  isLoading: boolean;
  hasProviders: boolean;
} = {
  providers: [
    { id: 'keycloak', name: 'Keycloak', available: true, type: 'oidc' },
  ],
  isLoading: false,
  hasProviders: true,
};

let mockThemeState: { theme?: string; resolvedTheme?: string } = {
  theme: 'light',
  resolvedTheme: 'light',
};

jest.mock('@/hooks/auth/use-auth', () => ({
  useAuth: () => ({
    login: mockLogin,
    logout: mockLogout,
    user: mockAuthState.user,
    isAuthenticated: mockAuthState.isAuthenticated,
  }),
}));

jest.mock('@/hooks/auth/use-auth-providers', () => ({
  useAuthProviders: () => mockProvidersState,
}));

// These hooks have their own effects (timers, fetch); they are tested
// separately. Neutralize them so this suite exercises only LandingPage.
jest.mock('@/hooks/auth/use-auto-reauth', () => ({
  useAutoReauth: jest.fn(),
}));
jest.mock('@/hooks/auth/use-email-validation', () => ({
  useEmailValidation: jest.fn(),
}));

jest.mock('next-themes', () => ({
  useTheme: () => mockThemeState,
}));

// The shared __mocks__/lucide-react.js is missing the Shield icon used by
// the signed-in banner. Reuse the shared mock and add only that icon.
jest.mock('lucide-react', () => {
  const shared = jest.requireActual('lucide-react'); // mapped to __mocks__
  if (!shared.Shield) {
    const ReactActual = jest.requireActual('react');
    const Shield = ReactActual.forwardRef(
      (props: Record<string, unknown>, ref: unknown) =>
        ReactActual.createElement('svg', {
          ref,
          'data-testid': 'lucide-shield',
          ...props,
        }),
    );
    Shield.displayName = 'LucideShield';
    return { ...shared, Shield };
  }
  return shared;
});

import { LandingPage } from '@/components/landing/landing-page';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
import { DEFAULT_RUNTIME_CONFIG } from '@/lib/runtime-config';

// fetch boundary
const mockFetch = jest.fn();

function fetchResolves(body: unknown, ok = true) {
  mockFetch.mockResolvedValue({
    ok,
    json: async () => body,
  });
}

function renderPage(config: Partial<typeof DEFAULT_RUNTIME_CONFIG> = {}) {
  return render(
    <RuntimeConfigProvider
      config={{ ...DEFAULT_RUNTIME_CONFIG, ...config }}
    >
      <LandingPage />
    </RuntimeConfigProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  global.fetch = mockFetch as unknown as typeof fetch;
  fetchResolves(null, false); // default: no existing session
  mockAuthState = { user: null, isAuthenticated: false };
  mockProvidersState = {
    providers: [
      { id: 'keycloak', name: 'Keycloak', available: true, type: 'oidc' },
    ],
    isLoading: false,
    hasProviders: true,
  };
  mockThemeState = { theme: 'light', resolvedTheme: 'light' };
});

describe('LandingPage rendering', () => {
  it('renders the configured app title and subtitle', () => {
    renderPage({ appTitle: 'GeoIntel', appSubtitle: 'Analysis Suite' });

    expect(
      screen.getByRole('heading', { name: 'GeoIntel' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Analysis Suite')).toBeInTheDocument();
  });

  it('falls back to the Fangorn title and omits an empty subtitle', () => {
    renderPage({ appTitle: '', appSubtitle: '' });

    expect(
      screen.getByRole('heading', { name: 'Fangorn' }),
    ).toBeInTheDocument();
    // Subtitle paragraph should not render at all
    const heading = screen.getByRole('heading', { name: 'Fangorn' });
    expect(heading.parentElement?.querySelector('p')).toBeNull();
  });

  it('uses the light logo in light theme', () => {
    mockThemeState = { theme: 'light', resolvedTheme: 'light' };
    renderPage();
    expect(screen.getByAltText('Logo')).toHaveAttribute(
      'src',
      '/logo-light.png',
    );
  });

  it('uses the dark logo in dark theme', () => {
    mockThemeState = { theme: 'dark', resolvedTheme: 'dark' };
    renderPage();
    expect(screen.getByAltText('Logo')).toHaveAttribute(
      'src',
      '/logo-dark.png',
    );
  });

  it('resolves the system theme via resolvedTheme', () => {
    mockThemeState = { theme: 'system', resolvedTheme: 'dark' };
    renderPage();
    expect(screen.getByAltText('Logo')).toHaveAttribute(
      'src',
      '/logo-dark.png',
    );
  });

  it('shows a loading spinner (and no sign-in controls) while providers load', () => {
    mockProvidersState = {
      providers: [],
      isLoading: true,
      hasProviders: false,
    };
    renderPage();

    expect(screen.getByTestId('lucide-loader2')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByPlaceholderText(/username or email/i)).toBeNull();
  });

  it('shows configuration help when no providers are available', () => {
    mockProvidersState = {
      providers: [],
      isLoading: false,
      hasProviders: false,
    };
    renderPage();

    expect(
      screen.getByText('No authentication providers configured'),
    ).toBeInTheDocument();
    expect(screen.getByText('For localhost development:')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/username or email/i)).toBeNull();
  });

  it('single provider: renders email input plus one sign-in button', () => {
    renderPage();

    expect(
      screen.getByPlaceholderText('Username or email address'),
    ).toBeInTheDocument();
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent('Sign in with Keycloak');
  });

  it('multiple providers: renders secondary buttons, an Or divider, and the first-provider email button', () => {
    mockProvidersState = {
      providers: [
        { id: 'keycloak', name: 'Keycloak', available: true, type: 'oidc' },
        { id: 'cognito', name: 'Cognito', available: true, type: 'oidc' },
        { id: 'okta', name: 'Okta', available: true, type: 'oidc' },
      ],
      isLoading: false,
      hasProviders: true,
    };
    renderPage();

    // Secondary providers get their own buttons; the FIRST provider does not.
    expect(
      screen.getByRole('button', { name: /sign in with cognito/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /sign in with okta/i }),
    ).toBeInTheDocument();
    expect(screen.getByText('Or')).toBeInTheDocument();
    // First provider is the email sign-in button
    expect(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText('Username or email address'),
    ).toBeInTheDocument();
  });

  it('shows the signed-in banner when authenticated without a conflict', () => {
    mockAuthState = {
      user: { email: 'analyst@example.com' },
      isAuthenticated: true,
    };
    renderPage();

    expect(
      screen.getByText(/you are currently signed in as/i),
    ).toBeInTheDocument();
    expect(screen.getByText('analyst@example.com')).toBeInTheDocument();
  });
});

describe('email initialization from sessionStorage', () => {
  it('pre-fills the email from attemptedAuthEmail and removes the key', () => {
    sessionStorage.setItem('attemptedAuthEmail', 'stored@example.com');
    renderPage();

    expect(
      screen.getByPlaceholderText('Username or email address'),
    ).toHaveValue('stored@example.com');
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
  });
});

describe('email sign-in flow (single provider)', () => {
  it('rejects an empty email with a validation error and no login', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    expect(
      screen.getByText('Please enter your username or email address'),
    ).toBeInTheDocument();
    expect(mockLogin).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
  });

  it('clears the validation error once the user types again', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );
    expect(
      screen.getByText('Please enter your username or email address'),
    ).toBeInTheDocument();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'a',
    );
    expect(
      screen.queryByText('Please enter your username or email address'),
    ).toBeNull();
  });

  it('signs in with the first provider, passing the email as login hint and persisting it lowercased', async () => {
    const user = userEvent.setup();
    renderPage();

    const input = screen.getByPlaceholderText('Username or email address');
    await user.type(input, 'Analyst@Example.COM');
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'Analyst@Example.COM',
      ),
    );
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
      'analyst@example.com',
    );
    // Signing-in state disables the controls and shows a spinner
    expect(input).toBeDisabled();
    expect(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    ).toBeDisabled();
    expect(screen.getByTestId('lucide-loader2')).toBeInTheDocument();
  });

  it('submits on Enter in the email input', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'analyst@example.com{Enter}',
    );

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'analyst@example.com',
      ),
    );
  });

  it('proceeds when the authenticated user matches the entered email (case-insensitive)', async () => {
    mockAuthState = {
      user: { email: 'ANALYST@example.com' },
      isAuthenticated: true,
    };
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'analyst@EXAMPLE.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'analyst@EXAMPLE.com',
      ),
    );
    expect(
      screen.queryByText('Authentication Conflict Detected'),
    ).toBeNull();
  });

  it('proceeds when the server session matches the entered email', async () => {
    fetchResolves({ user: { email: 'analyst@example.com' } });
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'analyst@example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'analyst@example.com',
      ),
    );
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
      'analyst@example.com',
    );
  });

  it('still signs in when the session check request throws', async () => {
    mockFetch.mockRejectedValue(new Error('network down'));
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'analyst@example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'analyst@example.com',
      ),
    );
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
      'analyst@example.com',
    );
    consoleError.mockRestore();
  });

  it('falls back to the keycloak provider id when the provider list is empty', async () => {
    mockProvidersState = {
      providers: [],
      isLoading: false,
      hasProviders: true, // forces the provider layout despite empty list
    };
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'analyst@example.com',
    );
    // Empty provider list renders the multi-provider layout's email button
    await user.click(screen.getByRole('button', { name: /sign in with/i }));

    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith(
        'keycloak',
        'analyst@example.com',
      ),
    );
  });
});

describe('authentication conflict handling', () => {
  it('blocks sign-in and shows the conflict alert when authenticated as a different email', async () => {
    mockAuthState = {
      user: { email: 'current@example.com' },
      isAuthenticated: true,
    };
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'other@example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    expect(
      await screen.findByText('Authentication Conflict Detected'),
    ).toBeInTheDocument();
    // Alert names both identities
    expect(screen.getAllByText('current@example.com').length).toBeGreaterThan(
      0,
    );
    expect(screen.getByText('other@example.com')).toBeInTheDocument();
    expect(mockLogin).not.toHaveBeenCalled();
    // The green signed-in banner (Shield icon) is suppressed while conflicted
    expect(screen.queryByTestId('lucide-shield')).toBeNull();
  });

  it('does not proceed on subsequent submits while a conflict is active', async () => {
    mockAuthState = {
      user: { email: 'current@example.com' },
      isAuthenticated: true,
    };
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'other@example.com',
    );
    const signInButton = screen.getByRole('button', {
      name: /sign in with keycloak/i,
    });
    await user.click(signInButton);
    await screen.findByText('Authentication Conflict Detected');

    // Second attempt short-circuits on the authConflict guard
    await user.click(signInButton);
    expect(mockLogin).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
  });

  it('Cancel clears the email and dismisses the conflict alert', async () => {
    mockAuthState = {
      user: { email: 'current@example.com' },
      isAuthenticated: true,
    };
    const user = userEvent.setup();
    renderPage();

    const input = screen.getByPlaceholderText('Username or email address');
    await user.type(input, 'other@example.com');
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );
    await screen.findByText('Authentication Conflict Detected');

    await user.click(screen.getByRole('button', { name: 'Cancel' }));

    expect(
      screen.queryByText('Authentication Conflict Detected'),
    ).toBeNull();
    expect(input).toHaveValue('');
  });

  it('Sign Out & Clear Sessions logs out and persists the attempted email', async () => {
    mockAuthState = {
      user: { email: 'current@example.com' },
      isAuthenticated: true,
    };
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'other@example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );
    await screen.findByText('Authentication Conflict Detected');

    await user.click(
      screen.getByRole('button', { name: /sign out & clear sessions/i }),
    );

    await waitFor(() => expect(mockLogout).toHaveBeenCalled());
    await waitFor(() =>
      expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
        'other@example.com',
      ),
    );
    // Reauth spinner state disables the sign-out button
    expect(
      screen.getByRole('button', { name: /sign out & clear sessions/i }),
    ).toBeDisabled();
  });

  it('detects a server-side session conflict, shows the alert, and aborts login', async () => {
    fetchResolves({ user: { email: 'session-user@example.com' } });
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'different@example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    );

    expect(
      await screen.findByText('Authentication Conflict Detected'),
    ).toBeInTheDocument();
    expect(screen.getByText('different@example.com')).toBeInTheDocument();
    // Early return: no login, no attempted-email persistence
    expect(mockLogin).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
  });
});

describe('secondary provider sign-in (multi-provider)', () => {
  beforeEach(() => {
    mockProvidersState = {
      providers: [
        { id: 'keycloak', name: 'Keycloak', available: true, type: 'oidc' },
        { id: 'cognito', name: 'Cognito', available: true, type: 'oidc' },
      ],
      isLoading: false,
      hasProviders: true,
    };
  });

  it('clicking a secondary provider logs in with that provider id (no email stored when blank)', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(
      screen.getByRole('button', { name: /sign in with cognito/i }),
    );

    expect(mockLogin).toHaveBeenCalledWith('cognito');
    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
    // All sign-in buttons become disabled while signing in
    expect(
      screen.getByRole('button', { name: /sign in with cognito/i }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: /sign in with keycloak/i }),
    ).toBeDisabled();
    expect(
      screen.getByPlaceholderText('Username or email address'),
    ).toBeDisabled();
  });

  it('stores the lowercased email for conflict detection when it contains @', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'Someone@Example.com',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with cognito/i }),
    );

    expect(sessionStorage.getItem('attemptedAuthEmail')).toBe(
      'someone@example.com',
    );
    expect(mockLogin).toHaveBeenCalledWith('cognito');
  });

  it('does not store a non-email username', async () => {
    const user = userEvent.setup();
    renderPage();

    await user.type(
      screen.getByPlaceholderText('Username or email address'),
      'plainusername',
    );
    await user.click(
      screen.getByRole('button', { name: /sign in with cognito/i }),
    );

    expect(sessionStorage.getItem('attemptedAuthEmail')).toBeNull();
    expect(mockLogin).toHaveBeenCalledWith('cognito');
  });
});
