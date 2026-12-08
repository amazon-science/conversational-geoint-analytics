/**
 * CONTRACT — MetadataEventRenderer
 *
 * Props: { event: MetadataEvent, className? }.
 *
 * Collapsed (default) state:
 *  - Renders a "Metadata" header card.
 *  - Preview block appears only when there is a model name OR input tokens:
 *    - model: taken from metadata.model, falling back to metadata.model_id,
 *      rendered as `model: "<name>"`.
 *    - tokens line: rendered only when BOTH input and output token counts are
 *      present; input falls back input_tokens → prompt_tokens, output falls
 *      back output_tokens → completion_tokens. Counts are locale-formatted
 *      (e.g. 12345 → "12,345"). A count of 0 still renders (null-checks, not
 *      truthiness).
 *  - No model and no input tokens → no preview block at all.
 *
 * Expanded state (after clicking the card):
 *  - Shows the full metadata as pretty-printed JSON, hides the preview.
 *  - Clicking again collapses back to the preview.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

import { MetadataEventRenderer } from '@/components/chat/event-renderers/metadata-event-renderer';
import { createMetadataEvent } from '@/__tests__/helpers/eventHelpers';

/** Matches the innermost element whose full text equals `expected`. */
const exactLeafText = (expected: string) => (_: string, el: Element | null) =>
  el?.textContent === expected && el.children.length === 0;

describe('MetadataEventRenderer — collapsed preview', () => {
  it('shows the model and formatted token counts', () => {
    const event = createMetadataEvent({
      model: 'claude-fable-5',
      usage: { input_tokens: 12345, output_tokens: 678 },
    });

    render(<MetadataEventRenderer event={event} />);

    expect(screen.getByText('Metadata')).toBeInTheDocument();
    expect(screen.getByText(/model: "claude-fable-5"/)).toBeInTheDocument();
    expect(
      screen.getByText(exactLeafText('tokens: 12,345 in / 678 out')),
    ).toBeInTheDocument();
  });

  it('falls back to model_id when model is absent', () => {
    const event = createMetadataEvent({ model_id: 'model-abc' });

    render(<MetadataEventRenderer event={event} />);

    expect(screen.getByText(/model: "model-abc"/)).toBeInTheDocument();
  });

  it('prefers model over model_id', () => {
    const event = createMetadataEvent({
      model: 'primary-name',
      model_id: 'secondary-id',
    });

    render(<MetadataEventRenderer event={event} />);

    expect(screen.getByText(/model: "primary-name"/)).toBeInTheDocument();
    expect(screen.queryByText(/secondary-id/)).not.toBeInTheDocument();
  });

  it('falls back to prompt/completion token fields', () => {
    const event = createMetadataEvent({
      usage: { prompt_tokens: 1000, completion_tokens: 2000 },
    });

    render(<MetadataEventRenderer event={event} />);

    expect(
      screen.getByText(exactLeafText('tokens: 1,000 in / 2,000 out')),
    ).toBeInTheDocument();
  });

  it('renders the token line when counts are zero', () => {
    const event = createMetadataEvent({
      usage: { input_tokens: 0, output_tokens: 0 },
    });

    render(<MetadataEventRenderer event={event} />);

    expect(
      screen.getByText(exactLeafText('tokens: 0 in / 0 out')),
    ).toBeInTheDocument();
  });

  it('omits the token line when output tokens are missing', () => {
    const event = createMetadataEvent({
      model: 'm1',
      usage: { input_tokens: 50 },
    });

    render(<MetadataEventRenderer event={event} />);

    expect(screen.getByText(/model: "m1"/)).toBeInTheDocument();
    expect(screen.queryByText(/tokens:/)).not.toBeInTheDocument();
  });

  it('shows no preview block when there is no model and no input tokens', () => {
    const event = createMetadataEvent({ something_else: true });

    render(<MetadataEventRenderer event={event} />);

    expect(screen.getByText('Metadata')).toBeInTheDocument();
    expect(screen.queryByText(/model:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/tokens:/)).not.toBeInTheDocument();
  });
});

describe('MetadataEventRenderer — expand/collapse', () => {
  it('expands to full JSON on click and collapses back on second click', async () => {
    const user = userEvent.setup();
    const metadata = {
      model: 'claude-fable-5',
      usage: { input_tokens: 10, output_tokens: 20 },
      trace_id: 'trace-xyz',
    };
    const event = createMetadataEvent(metadata);

    render(<MetadataEventRenderer event={event} />);

    // Collapsed: non-preview fields hidden
    expect(screen.queryByText(/trace-xyz/)).not.toBeInTheDocument();

    await user.click(screen.getByText('Metadata'));

    // Expanded: full pretty-printed JSON, preview hidden
    const pre = document.querySelector('pre')!;
    expect(pre).not.toBeNull();
    expect(JSON.parse(pre.textContent!)).toEqual(metadata);
    expect(screen.queryByText(/model: "claude-fable-5"/)).not.toBeInTheDocument();

    await user.click(screen.getByText('Metadata'));

    // Collapsed again: preview restored, JSON gone
    expect(screen.getByText(/model: "claude-fable-5"/)).toBeInTheDocument();
    expect(screen.queryByText(/trace-xyz/)).not.toBeInTheDocument();
  });
});
