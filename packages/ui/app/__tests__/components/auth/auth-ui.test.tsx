/**
 * Contract under test (components/auth/auth-ui.tsx):
 *
 * LoadingIndicator({ message?, className? })
 *   - Always renders a spinner element.
 *   - Renders the `message` text when provided; renders no message text
 *     when omitted.
 *   - Appends `className` to the container classes when provided, without
 *     a trailing space when omitted.
 *
 * ClientLoadingIndicator
 *   - Client-only (next/dynamic, ssr: false) version of LoadingIndicator;
 *     on the client it renders the same output (spinner + message).
 *
 * AuthError({ error, onRetry? })
 *   - Renders an "Authentication Error" heading.
 *   - Renders the error message: the string itself when `error` is a
 *     string, or `error.message` when it is an Error instance.
 *   - Renders a "Retry" button only when `onRetry` is provided; clicking
 *     it invokes `onRetry` exactly once per click.
 */

import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  LoadingIndicator,
  ClientLoadingIndicator,
  AuthError,
} from '@/components/auth/auth-ui';

describe('LoadingIndicator', () => {
  it('renders the message text when provided', () => {
    render(<LoadingIndicator message="Verifying authentication..." />);
    expect(
      screen.getByText('Verifying authentication...'),
    ).toBeInTheDocument();
  });

  it('renders no message text when message is omitted', () => {
    const { container } = render(<LoadingIndicator />);
    // Only the spinner div should be present inside the container
    expect(container.textContent).toBe('');
  });

  it('appends a custom className to the container', () => {
    const { container } = render(
      <LoadingIndicator message="Loading" className="my-custom-class" />,
    );
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).toContain('my-custom-class');
  });

  it('has no trailing space in class list when className is omitted', () => {
    const { container } = render(<LoadingIndicator message="Loading" />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).toBe(
      'flex flex-col h-full items-center justify-center',
    );
  });
});

describe('ClientLoadingIndicator', () => {
  it('renders the loading message on the client', async () => {
    render(<ClientLoadingIndicator message="Client loading" />);
    await waitFor(() =>
      expect(screen.getByText('Client loading')).toBeInTheDocument(),
    );
  });
});

describe('AuthError', () => {
  it('renders the heading and a string error message', () => {
    render(<AuthError error="Session expired" />);
    expect(screen.getByText('Authentication Error')).toBeInTheDocument();
    expect(screen.getByText('Session expired')).toBeInTheDocument();
  });

  it('renders the message from an Error instance', () => {
    render(<AuthError error={new Error('Token invalid')} />);
    expect(screen.getByText('Token invalid')).toBeInTheDocument();
  });

  it('does not render a Retry button when onRetry is not provided', () => {
    render(<AuthError error="oops" />);
    expect(
      screen.queryByRole('button', { name: 'Retry' }),
    ).not.toBeInTheDocument();
  });

  it('renders a Retry button that invokes onRetry when clicked', async () => {
    const user = userEvent.setup();
    const onRetry = jest.fn();
    render(<AuthError error="oops" onRetry={onRetry} />);

    const button = screen.getByRole('button', { name: 'Retry' });
    expect(button).toBeInTheDocument();

    await user.click(button);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
