/**
 * CONTRACT — StatusEventRenderer in grouped mode, and its empty-message case.
 *
 * Grouped mode (isGrouped && events.length > 1) renders a "Status Updates"
 * header with an "N updates" count and one row per event, sorted ascending by
 * timestamp, showing each event's message (or its status when it has none).
 * isGrouped with 0/1 events falls back to the single-event card.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { StatusEventRenderer } from '@/components/chat/event-renderers/status-event-renderer';
import { createStatusEvent } from '@/__tests__/helpers/eventHelpers';

describe('StatusEventRenderer — grouped mode', () => {
  const makeEvent = (
    description: string,
    timestamp: string,
    sequence: number,
  ) =>
    createStatusEvent('info', description, 'resp-1', sequence, { timestamp });

  it('renders a grouped card with header and update count', () => {
    const events = [
      makeEvent('first update', '2026-01-01T00:00:01Z', 1),
      makeEvent('second update', '2026-01-01T00:00:02Z', 2),
      makeEvent('third update', '2026-01-01T00:00:03Z', 3),
    ];

    render(
      <StatusEventRenderer event={events[0]} events={events} isGrouped />,
    );

    expect(screen.getByText('Status Updates')).toBeInTheDocument();
    expect(screen.getByText('3 updates')).toBeInTheDocument();
    expect(screen.getByText('first update')).toBeInTheDocument();
    expect(screen.getByText('second update')).toBeInTheDocument();
    expect(screen.getByText('third update')).toBeInTheDocument();
  });

  it('sorts grouped events ascending by timestamp regardless of input order', () => {
    const events = [
      makeEvent('newest', '2026-01-01T00:00:09Z', 3),
      makeEvent('oldest', '2026-01-01T00:00:01Z', 1),
      makeEvent('middle', '2026-01-01T00:00:05Z', 2),
    ];

    const { container } = render(
      <StatusEventRenderer event={events[0]} events={events} isGrouped />,
    );

    const text = container.textContent!;
    expect(text.indexOf('oldest')).toBeGreaterThan(-1);
    expect(text.indexOf('oldest')).toBeLessThan(text.indexOf('middle'));
    expect(text.indexOf('middle')).toBeLessThan(text.indexOf('newest'));
  });

  it("shows an event's status when it has no message", () => {
    const withoutMessage = createStatusEvent(
      'fetching layers',
      undefined,
      'resp-1',
      1,
      { timestamp: '2026-01-01T00:00:01Z' },
    );
    const events = [
      withoutMessage,
      makeEvent('described', '2026-01-01T00:00:02Z', 2),
    ];

    render(
      <StatusEventRenderer event={events[0]} events={events} isGrouped />,
    );

    expect(screen.getByText('fetching layers')).toBeInTheDocument();
    expect(screen.getByText('described')).toBeInTheDocument();
  });

  it('renders the single-event card when isGrouped but only one event', () => {
    const event = createStatusEvent('info', 'only one');

    render(<StatusEventRenderer event={event} events={[event]} isGrouped />);

    expect(screen.getByText('Status Update')).toBeInTheDocument();
    expect(screen.getByText('only one')).toBeInTheDocument();
    expect(screen.queryByText(/updates/)).not.toBeInTheDocument();
    expect(screen.queryByText('Status Updates')).not.toBeInTheDocument();
  });
});

describe('StatusEventRenderer — an event with no message', () => {
  it('shows the raw status string when the event has no message', () => {
    const event = createStatusEvent('provisioning workspace', undefined);

    render(<StatusEventRenderer event={event} />);

    expect(screen.getByText('Status Update')).toBeInTheDocument();
    expect(screen.getByText('provisioning workspace')).toBeInTheDocument();
  });
});
