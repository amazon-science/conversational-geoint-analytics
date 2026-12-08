/**
 * Contract (from ErrorEvent type + EventRendererProps):
 *
 * ErrorEventRenderer renders a card for an `error` streaming event.
 * - The header shows a human-friendly version of event.error_type:
 *     - snake_case → spaces ("runtime_error" → "Runtime Error")
 *     - camelCase/PascalCase → spaces ("ValidationError" → "Validation Error")
 *     - each word is capitalized
 *     - empty error_type falls back to "Error"
 * - The body shows event.message verbatim.
 * - When isLatest is true the outer container gets the error border
 *   (border-error); otherwise it gets the subtle border (border-subtle).
 * - Custom className prop is merged onto the outer container.
 *
 * Session-level errors (!425 follow-up): error_code 'SESSION_UNRECOVERABLE'
 * means the failure belongs to the session, not the turn — retrying re-raises.
 * That renders session-level copy plus a "Start a new chat" affordance instead
 * of the generic card. Every other code — including the transient, genuinely
 * retryable SERVICE_UNAVAILABLE — keeps the generic rendering.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

import { ErrorEventRenderer } from '@/components/chat/event-renderers/error-event-renderer';
import { createErrorEvent } from '@/__tests__/helpers/eventHelpers';

// next/navigation (router boundary) — only the session-error branch routes.
const mockPush = jest.fn();
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
}));

// zustand message store (store boundary) — the affordance clears chat state.
const mockClearMessages = jest.fn();
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: {
    getState: () => ({ clearMessages: mockClearMessages }),
  },
}));

beforeEach(() => {
  mockPush.mockClear();
  mockClearMessages.mockClear();
});

describe('ErrorEventRenderer', () => {
  it('renders the error message verbatim', () => {
    const event = createErrorEvent(
      'runtime_error',
      'Something went badly wrong',
    );

    render(<ErrorEventRenderer event={event} />);

    expect(screen.getByText('Something went badly wrong')).toBeInTheDocument();
  });

  it('formats snake_case error types into capitalized words', () => {
    const event = createErrorEvent('runtime_error', 'boom');

    render(<ErrorEventRenderer event={event} />);

    expect(screen.getByText('Runtime Error')).toBeInTheDocument();
  });

  it('splits camelCase/PascalCase error types into words', () => {
    const event = createErrorEvent('ValidationError', 'invalid input');

    render(<ErrorEventRenderer event={event} />);

    expect(screen.getByText('Validation Error')).toBeInTheDocument();
  });

  it('handles mixed snake and camel case error types', () => {
    const event = createErrorEvent('toolExecution_timeout', 'timed out');

    render(<ErrorEventRenderer event={event} />);

    expect(screen.getByText('Tool Execution Timeout')).toBeInTheDocument();
  });

  it('falls back to "Error" when error_type is empty', () => {
    const event = createErrorEvent('', 'mystery failure');

    render(<ErrorEventRenderer event={event} />);

    expect(screen.getByText('Error')).toBeInTheDocument();
    expect(screen.getByText('mystery failure')).toBeInTheDocument();
  });

  it('applies the error border when isLatest is true', () => {
    const event = createErrorEvent('runtime_error', 'boom');
    const { container } = render(
      <ErrorEventRenderer event={event} isLatest={true} />,
    );

    expect(container.firstElementChild).toHaveClass('border-error');
    expect(container.firstElementChild).not.toHaveClass('border-subtle');
  });

  it('applies the subtle border when isLatest is false or omitted', () => {
    const event = createErrorEvent('runtime_error', 'boom');
    const { container } = render(<ErrorEventRenderer event={event} />);

    expect(container.firstElementChild).toHaveClass('border-subtle');
    expect(container.firstElementChild).not.toHaveClass('border-error');
  });

  it('merges a custom className onto the outer container', () => {
    const event = createErrorEvent();
    const { container } = render(
      <ErrorEventRenderer event={event} className="my-error-class" />,
    );

    expect(container.firstElementChild).toHaveClass('my-error-class');
  });

  describe('unrecoverable session errors (SESSION_UNRECOVERABLE)', () => {
    const sessionErrorEvent = () =>
      createErrorEvent(
        'SessionError',
        // The server sends generic "please try again" copy here; the renderer
        // must not repeat it, because retrying cannot succeed.
        'I encountered an error processing your request. Please try again.',
        undefined,
        'resp-123',
        1,
        { error_code: 'SESSION_UNRECOVERABLE' },
      );

    it('renders session-level copy instead of the generic turn failure', () => {
      render(<ErrorEventRenderer event={sessionErrorEvent()} />);

      expect(screen.getByText('Session Unavailable')).toBeInTheDocument();
      expect(
        screen.getByText(/this chat could not be restored/i),
      ).toBeInTheDocument();
      // Generic "Session Error" header and the misleading retry copy are gone.
      expect(screen.queryByText('Session Error')).not.toBeInTheDocument();
      expect(screen.queryByText(/please try again/i)).not.toBeInTheDocument();
    });

    it('offers a start-a-new-chat affordance that clears state and navigates', async () => {
      const user = userEvent.setup();
      render(<ErrorEventRenderer event={sessionErrorEvent()} />);

      await user.click(
        screen.getByRole('button', { name: 'Start a new chat' }),
      );

      expect(mockClearMessages).toHaveBeenCalledTimes(1);
      expect(mockPush).toHaveBeenCalledWith('/');
    });

    it('keeps the generic rendering for the transient SERVICE_UNAVAILABLE', () => {
      // SERVICE_UNAVAILABLE is classified transient (WardenUnavailableError, the
      // Xylem client's 5xx wrapper), so retrying CAN succeed — it must not be
      // presented as a dead session. This is the case the recoded server-side
      // guards stopped conflating.
      const event = createErrorEvent(
        'WardenUnavailableError',
        'Warden service unavailable',
        undefined,
        'resp-123',
        1,
        { error_code: 'SERVICE_UNAVAILABLE' },
      );

      render(<ErrorEventRenderer event={event} />);

      expect(screen.getByText('Warden Unavailable Error')).toBeInTheDocument();
      expect(screen.getByText('Warden service unavailable')).toBeInTheDocument();
      expect(screen.queryByText('Session Unavailable')).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Start a new chat' }),
      ).not.toBeInTheDocument();
    });

    it('renders the session card for any exception type carrying the code', () => {
      // The predicate reads error_code alone, so SessionExpiredError /
      // SessionInvalidStateError — which default to SESSION_UNRECOVERABLE — get
      // the recovery path without the renderer enumerating class names.
      const event = createErrorEvent(
        'SessionExpiredError',
        'session expired',
        undefined,
        'resp-123',
        1,
        { error_code: 'SESSION_UNRECOVERABLE' },
      );

      render(<ErrorEventRenderer event={event} />);

      expect(screen.getByText('Session Unavailable')).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Start a new chat' }),
      ).toBeInTheDocument();
    });

    it('keeps the generic rendering for an unrecognised error_code', () => {
      const event = createErrorEvent(
        'ValidationError',
        'invalid input',
        undefined,
        'resp-123',
        1,
        { error_code: 'INVALID_INPUT' },
      );

      render(<ErrorEventRenderer event={event} />);

      expect(screen.getByText('Validation Error')).toBeInTheDocument();
      expect(screen.getByText('invalid input')).toBeInTheDocument();
      expect(screen.queryByText('Session Unavailable')).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Start a new chat' }),
      ).not.toBeInTheDocument();
    });

    it('keeps the generic rendering when error_code is absent', () => {
      render(
        <ErrorEventRenderer event={createErrorEvent('SessionError', 'boom')} />,
      );

      expect(screen.getByText('Session Error')).toBeInTheDocument();
      expect(screen.getByText('boom')).toBeInTheDocument();
      expect(screen.queryByText('Session Unavailable')).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Start a new chat' }),
      ).not.toBeInTheDocument();
    });
  });
});
