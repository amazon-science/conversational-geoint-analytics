/**
 * Contract of app/not-found.tsx (NotFound page, default export):
 *
 * - Renders a 404 error page: a level-1 heading "404 - Page Not Found",
 *   explanatory copy telling the user the page doesn't exist or was moved,
 *   and a "Return to Home" button.
 * - Clicking "Return to Home" navigates to '/' via the Next.js router
 *   (router.push).
 * - The page wraps its content in AuthProvider so it can render on any
 *   route (including outside the normal provider stack) without crashing,
 *   regardless of session state.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';

const mockPush = jest.fn();

// The shared __mocks__/lucide-react.js does not export the `Home` icon used
// by this page, which makes React render `undefined`. Extend the shared mock
// with the missing icon rather than re-implementing it.
jest.mock('lucide-react', () => {
  const shared = jest.requireActual('../../__mocks__/lucide-react.js');
  const React = jest.requireActual('react');
  const Home = (props: Record<string, unknown>) =>
    React.createElement('svg', { 'data-testid': 'lucide-home', ...props });
  return { ...shared, Home };
});

jest.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

// Network boundary: better-auth session client (AuthProvider consumes it)
jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: {
    signIn: { social: jest.fn() },
    signOut: jest.fn(),
  },
  useSession: () => ({ data: null, isPending: false, error: null }),
}));

import NotFound from '@/app/not-found';

describe('NotFound page', () => {
  beforeEach(() => {
    mockPush.mockClear();
  });

  it('renders the 404 heading and explanation', () => {
    render(<NotFound />);

    expect(
      screen.getByRole('heading', { level: 1, name: /404 - Page Not Found/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/doesn't exist or has been moved/i),
    ).toBeInTheDocument();
  });

  it('navigates home when "Return to Home" is clicked', async () => {
    const user = userEvent.setup();
    render(<NotFound />);

    const button = screen.getByRole('button', { name: /Return to Home/i });
    expect(button).toBeEnabled();

    await user.click(button);

    expect(mockPush).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledWith('/');
  });

  it('does not navigate before the button is clicked', () => {
    render(<NotFound />);
    expect(mockPush).not.toHaveBeenCalled();
  });
});
