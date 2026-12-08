/**
 * Contract under test (components/auth/logout-button.tsx):
 *
 * LogoutButton (forwardRef) props: { className?, label?, variant?, size?,
 * onClick?, ...rest }
 *   - Renders null during SSR (isServerSide() true).
 *   - Renders null when the user is NOT authenticated.
 *   - Default state (authenticated): renders an enabled button labeled
 *     "Sign Out" (or the custom `label`).
 *   - Clicking it invokes the parent `onClick` (if given) first, then
 *     awaits `logout()` from useAuth; while/after a successful logout the
 *     button shows a disabled "Signing out..." state (the page is
 *     expected to redirect afterwards).
 *   - If `logout()` rejects: shows a destructive "Retry sign out" button
 *     with title "Sign out failed"; clicking it re-attempts logout.
 *   - Forwards `ref` to the underlying button element and passes through
 *     extra props (e.g. data-* attributes).
 *
 * Boundaries mocked: @/hooks/auth (auth provider context) and
 * @/hooks/auth/utils isServerSide (window presence check).
 */

import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

let mockIsAuthenticated = true;
let mockLogout: jest.Mock = jest.fn();
let mockIsServerSide = false;

jest.mock('@/hooks/auth', () => ({
  useAuth: () => ({
    isAuthenticated: mockIsAuthenticated,
    logout: (...args: unknown[]) => mockLogout(...args),
  }),
}));

jest.mock('@/hooks/auth/utils', () => ({
  isServerSide: () => mockIsServerSide,
}));

// The shared lucide-react mock (__mocks__/lucide-react.js) does not export
// the LogOut icon; extend it for this suite only.
jest.mock('lucide-react', () => {
  const actual = jest.requireActual('lucide-react');
  const React = jest.requireActual('react');
  const LogOut = React.forwardRef(
    (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
      React.createElement('svg', { ref, 'data-testid': 'lucide-logout', ...props }),
  );
  LogOut.displayName = 'LucideLogOut';
  return { ...actual, LogOut };
});

import { LogoutButton } from '@/components/auth/logout-button';

describe('LogoutButton', () => {
  beforeEach(() => {
    mockIsAuthenticated = true;
    mockIsServerSide = false;
    mockLogout = jest.fn().mockResolvedValue(undefined);
  });

  it('renders nothing during SSR', () => {
    mockIsServerSide = true;
    const { container } = render(<LogoutButton />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when not authenticated', () => {
    mockIsAuthenticated = false;
    const { container } = render(<LogoutButton />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders an enabled Sign Out button when authenticated', () => {
    render(<LogoutButton />);
    expect(screen.getByRole('button', { name: /Sign Out/ })).toBeEnabled();
  });

  it('renders a custom label', () => {
    render(<LogoutButton label="Leave session" />);
    expect(
      screen.getByRole('button', { name: /Leave session/ }),
    ).toBeInTheDocument();
  });

  it('clicking Sign Out calls logout and shows the signing-out state', async () => {
    const user = userEvent.setup();
    render(<LogoutButton />);

    await user.click(screen.getByRole('button', { name: /Sign Out/ }));

    expect(mockLogout).toHaveBeenCalledTimes(1);
    // After a successful logout the component stays in the disabled
    // "Signing out..." state (a redirect is expected to follow).
    const signingOut = await screen.findByRole('button', {
      name: /Signing out/,
    });
    expect(signingOut).toBeDisabled();
  });

  it('calls the parent onClick handler before logout', async () => {
    const user = userEvent.setup();
    const parentOnClick = jest.fn();
    render(<LogoutButton onClick={parentOnClick} />);

    await user.click(screen.getByRole('button', { name: /Sign Out/ }));

    expect(parentOnClick).toHaveBeenCalledTimes(1);
    expect(mockLogout).toHaveBeenCalledTimes(1);
    expect(parentOnClick.mock.invocationCallOrder[0]).toBeLessThan(
      mockLogout.mock.invocationCallOrder[0],
    );
  });

  it('shows a Retry sign out button when logout fails', async () => {
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    const user = userEvent.setup();
    mockLogout = jest.fn().mockRejectedValue(new Error('network down'));

    render(<LogoutButton />);
    await user.click(screen.getByRole('button', { name: /Sign Out/ }));

    const retry = await screen.findByRole('button', {
      name: /Retry sign out/,
    });
    expect(retry).toBeEnabled();
    expect(retry).toHaveAttribute('title', 'Sign out failed');
    expect(
      screen.queryByRole('button', { name: /^Sign Out$/ }),
    ).not.toBeInTheDocument();

    consoleError.mockRestore();
  });

  it('clicking Retry re-attempts logout and can succeed', async () => {
    const consoleError = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    const user = userEvent.setup();
    mockLogout = jest
      .fn()
      .mockRejectedValueOnce(new Error('fail once'))
      .mockResolvedValueOnce(undefined);

    render(<LogoutButton />);
    await user.click(screen.getByRole('button', { name: /Sign Out/ }));

    const retry = await screen.findByRole('button', {
      name: /Retry sign out/,
    });
    await user.click(retry);

    expect(mockLogout).toHaveBeenCalledTimes(2);
    // Second attempt succeeded: back to the signing-out state
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: /Signing out/ }),
      ).toBeDisabled(),
    );

    consoleError.mockRestore();
  });

  it('forwards ref and passes through extra props', () => {
    const ref = React.createRef<HTMLButtonElement>();
    render(<LogoutButton ref={ref} data-testid="logout-btn" />);
    expect(ref.current).toBeInstanceOf(HTMLButtonElement);
    expect(screen.getByTestId('logout-btn')).toBe(ref.current);
  });
});
