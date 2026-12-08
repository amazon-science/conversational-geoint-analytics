/**
 * Contract (from ResponseEndEvent type + EventRendererProps + docstring):
 *
 * ResponseEndEventRenderer renders a minimal debug card for a
 * `response_end` streaming event (normally hidden by EventStream).
 * - Always shows a "Response End" header label.
 * - Shows "status: <event.status>" in the body.
 * - Custom className prop is merged onto the outer container.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { ResponseEndEventRenderer } from '@/components/chat/event-renderers/response-end-event-renderer';
import { createResponseEndEvent } from '@/__tests__/helpers/eventHelpers';

describe('ResponseEndEventRenderer', () => {
  it('renders the Response End header', () => {
    const event = createResponseEndEvent('complete');

    render(<ResponseEndEventRenderer event={event} />);

    expect(screen.getByText('Response End')).toBeInTheDocument();
  });

  it('renders the event status in the body', () => {
    const event = createResponseEndEvent('complete');

    render(<ResponseEndEventRenderer event={event} />);

    expect(screen.getByText('status: complete')).toBeInTheDocument();
  });

  it('reflects a non-default status value', () => {
    const event = createResponseEndEvent('cancelled');

    render(<ResponseEndEventRenderer event={event} />);

    expect(screen.getByText('status: cancelled')).toBeInTheDocument();
    expect(screen.queryByText('status: complete')).not.toBeInTheDocument();
  });

  it('merges a custom className onto the outer container', () => {
    const event = createResponseEndEvent();
    const { container } = render(
      <ResponseEndEventRenderer event={event} className="my-end-class" />,
    );

    expect(container.firstElementChild).toHaveClass('my-end-class');
  });
});
