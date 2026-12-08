/**
 * Contract (from ResponseStartEvent type + EventRendererProps + docstring):
 *
 * ResponseStartEventRenderer renders a minimal debug card for a
 * `response_start` streaming event (normally hidden by EventStream,
 * shown explicitly e.g. in debug mode).
 * - Always shows a "Response Start" header label.
 * - Shows the event's model_id and task in a "model: <id> · task: <task>"
 *   body line.
 * - Custom className prop is merged onto the outer container.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { ResponseStartEventRenderer } from '@/components/chat/event-renderers/response-start-event-renderer';
import { createResponseStartEvent } from '@/__tests__/helpers/eventHelpers';

describe('ResponseStartEventRenderer', () => {
  it('renders the Response Start header', () => {
    const event = createResponseStartEvent();

    render(<ResponseStartEventRenderer event={event} />);

    expect(screen.getByText('Response Start')).toBeInTheDocument();
  });

  it('renders the model id and task in the body', () => {
    const event = createResponseStartEvent(
      'req-1',
      'chat-1',
      'cedar',
      'sonnet-4.6',
    );

    render(<ResponseStartEventRenderer event={event} />);

    const body = screen.getByText(/model:/);
    expect(body).toHaveTextContent('model: sonnet-4.6');
    expect(body).toHaveTextContent('task: cedar');
  });

  it('reflects different model/task values per event', () => {
    const event = createResponseStartEvent(
      'req-2',
      'chat-2',
      'chat',
      'opus-4.5',
    );

    render(<ResponseStartEventRenderer event={event} />);

    const body = screen.getByText(/model:/);
    expect(body).toHaveTextContent('model: opus-4.5');
    expect(body).toHaveTextContent('task: chat');
    expect(body).not.toHaveTextContent('sonnet-4.6');
  });

  it('merges a custom className onto the outer container', () => {
    const event = createResponseStartEvent();
    const { container } = render(
      <ResponseStartEventRenderer event={event} className="my-start-class" />,
    );

    expect(container.firstElementChild).toHaveClass('my-start-class');
    // Base card classes are preserved alongside the custom class
    expect(container.firstElementChild).toHaveClass('rounded-lg');
  });
});
