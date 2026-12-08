/**
 * Contract for app/auth/error/page.tsx (default export AuthError):
 *
 * - Renders a client-side authentication error page (no props, no hooks,
 *   no data fetching).
 * - Shows a heading/title "Authentication Error".
 * - Shows an explanatory message telling the user there was a problem
 *   signing in and to try again.
 * - Offers exactly two recovery actions, both rendered as links (Button
 *   asChild wrapping next/link) pointing at the app root "/":
 *     1. "Retry Login" — primary action
 *     2. "Home" — secondary/outline action
 * - Both actions must be real anchor elements so navigation works even
 *   without JS event handlers.
 */

import { render, screen } from '@testing-library/react';
import AuthError from '@/app/auth/error/page';

describe('AuthError page', () => {
  it('renders the error title and explanatory message', () => {
    render(<AuthError />);

    expect(
      screen.getByText('Authentication Error'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'There was a problem signing you in. Please try again.',
      ),
    ).toBeInTheDocument();
  });

  it('offers a "Retry Login" link back to the app root', () => {
    render(<AuthError />);

    const retry = screen.getByRole('link', { name: 'Retry Login' });
    expect(retry).toHaveAttribute('href', '/');
  });

  it('offers a "Home" link back to the app root', () => {
    render(<AuthError />);

    const home = screen.getByRole('link', { name: 'Home' });
    expect(home).toHaveAttribute('href', '/');
  });

  it('renders exactly the two recovery links and nothing else', () => {
    render(<AuthError />);

    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(2);
    // No button-only actions (both actions are links via asChild)
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
