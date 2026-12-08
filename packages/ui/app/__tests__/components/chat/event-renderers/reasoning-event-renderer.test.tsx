/**
 * CONTRACT — ReasoningEventRenderer
 *
 * Props: { event: ReasoningEvent, events?: ReasoningEvent[], isLatest?,
 *          className?, isGrouped? }.
 *
 * Collapsed (default) state:
 *  - Renders a toggle button labelled "Thinking".
 *  - Single event with text: shows an inline preview of the text; texts
 *    longer than 80 chars are truncated to 80 chars + "...", and newlines
 *    are flattened to spaces.
 *  - Grouped (isGrouped && events.length > 1): shows "(N steps)" where N is
 *    the number of events that carry non-empty text; no preview text.
 *  - Event with no text: only the "Thinking" label — no preview dash and no
 *    step count (empty texts are filtered out entirely).
 *
 * Expanded state (after clicking the button):
 *  - Shows the full text of every reasoning trace (untruncated, newlines
 *    preserved), hides the inline preview/step count.
 *  - Clicking again collapses back.
 *
 * Grouping only applies when isGrouped is true AND events has >1 entry;
 * otherwise only the single `event` is used.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

import { ReasoningEventRenderer } from '@/components/chat/event-renderers/reasoning-event-renderer';
import { createReasoningEvent } from '@/__tests__/helpers/eventHelpers';

describe('ReasoningEventRenderer — collapsed state', () => {
  it('shows the Thinking label with a short-text preview inline', () => {
    const event = createReasoningEvent('short reasoning trace');

    render(<ReasoningEventRenderer event={event} />);

    expect(
      screen.getByRole('button', { name: /Thinking/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/short reasoning trace/)).toBeInTheDocument();
  });

  it('truncates previews longer than 80 chars and flattens newlines', () => {
    const first80 = 'A'.repeat(40) + '\n' + 'B'.repeat(39); // 80 chars incl newline
    const text = first80 + 'OVERFLOW-MARKER';
    const event = createReasoningEvent(text);

    render(<ReasoningEventRenderer event={event} />);

    const expectedPreview = ('A'.repeat(40) + ' ' + 'B'.repeat(39)) + '...';
    expect(screen.getByText(new RegExp(expectedPreview))).toBeInTheDocument();
    expect(screen.queryByText(/OVERFLOW-MARKER/)).not.toBeInTheDocument();
  });

  it('does not truncate an exactly-80-char text', () => {
    const text = 'x'.repeat(80);
    render(<ReasoningEventRenderer event={createReasoningEvent(text)} />);

    expect(screen.getByText(new RegExp(text))).toBeInTheDocument();
    expect(screen.queryByText(/\.\.\./)).not.toBeInTheDocument();
  });

  it('shows only the bare Thinking label when the event has no text', () => {
    const event = createReasoningEvent('');

    render(<ReasoningEventRenderer event={event} />);

    const button = screen.getByRole('button', { name: /Thinking/ });
    expect(button).toBeInTheDocument();
    // No preview dash, no step count — empty texts are filtered out
    expect(button.textContent).toBe('Thinking');
  });

  it('shows a step count instead of a preview when grouped', () => {
    const events = [
      createReasoningEvent('first thought', 'resp-1', 1),
      createReasoningEvent('second thought', 'resp-1', 2),
      createReasoningEvent('third thought', 'resp-1', 3),
    ];

    render(
      <ReasoningEventRenderer event={events[0]} events={events} isGrouped />,
    );

    expect(screen.getByText('(3 steps)')).toBeInTheDocument();
    expect(screen.queryByText(/first thought/)).not.toBeInTheDocument();
  });

  it('excludes empty-text events from the grouped step count', () => {
    const events = [
      createReasoningEvent('kept', 'resp-1', 1),
      createReasoningEvent('', 'resp-1', 2),
      createReasoningEvent('also kept', 'resp-1', 3),
    ];

    render(
      <ReasoningEventRenderer event={events[0]} events={events} isGrouped />,
    );

    expect(screen.getByText('(2 steps)')).toBeInTheDocument();
  });

  it('ignores the events array when isGrouped is false', () => {
    const events = [
      createReasoningEvent('primary', 'resp-1', 1),
      createReasoningEvent('sibling', 'resp-1', 2),
    ];

    render(<ReasoningEventRenderer event={events[0]} events={events} />);

    expect(screen.getByText(/primary/)).toBeInTheDocument();
    expect(screen.queryByText(/steps\)/)).not.toBeInTheDocument();
  });
});

describe('ReasoningEventRenderer — expand/collapse', () => {
  it('expands to show the full untruncated text and collapses again on click', async () => {
    const user = userEvent.setup();
    const longText = 'y'.repeat(100) + ' TAIL-CONTENT';
    const event = createReasoningEvent(longText);

    render(<ReasoningEventRenderer event={event} />);

    // Collapsed: tail is cut off
    expect(screen.queryByText(/TAIL-CONTENT/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Thinking/ }));

    // Expanded: full text shown, preview hidden
    expect(screen.getByText(new RegExp('TAIL-CONTENT'))).toBeInTheDocument();
    expect(screen.queryByText(/\.\.\./)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Thinking/ }));
    expect(screen.queryByText(/TAIL-CONTENT/)).not.toBeInTheDocument();
  });

  it('shows every grouped trace when expanded', async () => {
    const user = userEvent.setup();
    const events = [
      createReasoningEvent('trace one body', 'resp-1', 1),
      createReasoningEvent('trace two body', 'resp-1', 2),
    ];

    render(
      <ReasoningEventRenderer event={events[0]} events={events} isGrouped />,
    );

    await user.click(screen.getByRole('button', { name: /Thinking/ }));

    expect(screen.getByText('trace one body')).toBeInTheDocument();
    expect(screen.getByText('trace two body')).toBeInTheDocument();
    // Step count is hidden while expanded
    expect(screen.queryByText('(2 steps)')).not.toBeInTheDocument();
  });
});
