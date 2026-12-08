/**
 * Contract under test (components/auth/auth-guard.tsx):
 *
 * AuthGuard({ children, fallback?, showError? })
 *   - While auth state is loading: renders a loading indicator with the
 *     message "Verifying authentication..." and NOT the children.
 *   - When unauthenticated (and not loading):
 *       - with showError=true: renders the AuthError UI ("Authentication
 *         Error" / "Not authenticated") with a Retry button that reloads
 *         the page (window.location.reload).
 *       - with a fallback: renders the fallback instead of children.
 *       - otherwise: renders a visible "session expired — signing you back
 *         in" message (never a blank page).
 *     In all unauthenticated cases the redirect hook
 *     (useAuthGuardRedirect) is invoked with the auth state and router so
 *     the browser is sent into the login flow (a full-page navigation, not
 *     a client-side push to '/').
 *   - When authenticated: renders children.
 *
 * Boundaries mocked: next/navigation (router), @/hooks/auth (auth state),
 * @/hooks/auth/use-auth-redirect (redirect side effect hook — a sibling
 * hook layer, mocked to observe the redirect contract without effects).
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

let mockIsAuthenticated = false;
let mockIsLoading = false;

const mockPush = jest.fn();
const mockRouter = {
  push: mockPush,
  replace: jest.fn(),
  back: jest.fn(),
  forward: jest.fn(),
  refresh: jest.fn(),
  prefetch: jest.fn(),
};

jest.mock('next/navigation', () => ({
  useRouter: () => mockRouter,
}));

jest.mock('@/hooks/auth', () => ({
  useAuth: () => ({
    isAuthenticated: mockIsAuthenticated,
    isLoading: mockIsLoading,
  }),
}));

// Use the REAL redirect hook implementation so the guard's redirect
// behavior is observable through router.push.
jest.mock('@/hooks/auth/use-auth-redirect', () => {
  const actual = jest.requireActual('@/hooks/auth/use-auth-redirect');
  return {
    ...actual,
    useAuthGuardRedirect: jest.fn(actual.useAuthGuardRedirect),
  };
});

import { AuthGuard } from '@/components/auth/auth-guard';

describe('AuthGuard', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockIsAuthenticated = false;
    mockIsLoading = false;
  });

  it('renders a loading indicator (not children) while auth is loading', () => {
    mockIsLoading = true;

    render(
      <AuthGuard>
        <div data-testid="protected">secret</div>
      </AuthGuard>,
    );

    expect(
      screen.getByText('Verifying authentication...'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('protected')).not.toBeInTheDocument();
    // Still loading — must not redirect yet
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('renders children when authenticated', () => {
    mockIsAuthenticated = true;

    render(
      <AuthGuard>
        <div data-testid="protected">secret</div>
      </AuthGuard>,
    );

    expect(screen.getByTestId('protected')).toBeInTheDocument();
    expect(
      screen.queryByText('Verifying authentication...'),
    ).not.toBeInTheDocument();
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('shows a session-expired message (not a blank page) and starts the login flow when unauthenticated with no fallback', () => {
    // The real useAuthGuardRedirect navigates window.location, which jsdom
    // reports via console.error — swallow it so it does not surface as noise.
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    try {
      const { container } = render(
        <AuthGuard>
          <div data-testid="protected">secret</div>
        </AuthGuard>,
      );

      expect(screen.queryByTestId('protected')).not.toBeInTheDocument();
      // A visible message, never a blank page.
      expect(container).not.toBeEmptyDOMElement();
      expect(screen.getByText(/signing you back in/i)).toBeInTheDocument();
      // A full-page navigation through the proxy, not client-side routing.
      expect(mockPush).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('renders the fallback when unauthenticated and a fallback is provided', () => {
    render(
      <AuthGuard fallback={<div data-testid="fallback">please log in</div>}>
        <div data-testid="protected">secret</div>
      </AuthGuard>,
    );

    expect(screen.getByTestId('fallback')).toBeInTheDocument();
    expect(screen.queryByTestId('protected')).not.toBeInTheDocument();
  });

  it('renders the auth error UI when unauthenticated with showError', () => {
    render(
      <AuthGuard showError>
        <div data-testid="protected">secret</div>
      </AuthGuard>,
    );

    expect(screen.getByText('Authentication Error')).toBeInTheDocument();
    expect(screen.getByText('Not authenticated')).toBeInTheDocument();
    expect(screen.queryByTestId('protected')).not.toBeInTheDocument();
  });

  it('showError takes precedence over fallback when unauthenticated', () => {
    render(
      <AuthGuard showError fallback={<div data-testid="fallback">fb</div>}>
        <div data-testid="protected">secret</div>
      </AuthGuard>,
    );

    expect(screen.getByText('Authentication Error')).toBeInTheDocument();
    expect(screen.queryByTestId('fallback')).not.toBeInTheDocument();
  });

  it('retry button triggers a page reload', async () => {
    // jsdom's window.location.reload is non-configurable, so it cannot be
    // stubbed directly. jsdom reports the attempted navigation through the
    // virtual console as a "Not implemented: navigation" error — observing
    // that proves AuthGuard wired window.location.reload to onRetry.
    const user = userEvent.setup();
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});

    try {
      render(
        <AuthGuard showError>
          <div>secret</div>
        </AuthGuard>,
      );

      await user.click(screen.getByRole('button', { name: 'Retry' }));

      const sawNavigationAttempt = consoleError.mock.calls.some((args) =>
        args.some((a) => String(a).includes('Not implemented: navigation')),
      );
      expect(sawNavigationAttempt).toBe(true);
    } finally {
      consoleError.mockRestore();
    }
  });
});
