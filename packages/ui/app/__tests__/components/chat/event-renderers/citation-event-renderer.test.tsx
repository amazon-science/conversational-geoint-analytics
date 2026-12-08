/**
 * Contract (from CitationEvent type + EventRendererProps):
 *
 * CitationEventRenderer renders a card for a `citation` streaming event.
 * - Always shows a "Citation" header label.
 * - Shows a reference badge whose text is, in priority order:
 *     event.reference_number → event.citation_id → "?"
 * - Shows the quoted citation text (event.text) wrapped in curly quotes.
 * - When event.page is set, appends " (p. <page>)" after the quote.
 * - When event.page is absent, no page suffix is rendered.
 * - Custom className prop is merged onto the outer container.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { CitationEventRenderer } from '@/components/chat/event-renderers/citation-event-renderer';
import { createCitationEvent } from '@/__tests__/helpers/eventHelpers';

describe('CitationEventRenderer', () => {
  it('renders the Citation header and the quoted text', () => {
    const event = createCitationEvent(
      'doc-1',
      'Vessel AIS gaps correlate with dark activity',
    );

    render(<CitationEventRenderer event={event} />);

    expect(screen.getByText('Citation')).toBeInTheDocument();
    expect(
      screen.getByText(/Vessel AIS gaps correlate with dark activity/),
    ).toBeInTheDocument();
    // curly quotes wrap the citation text
    expect(screen.getByText(/“/)).toBeInTheDocument();
    expect(screen.getByText(/”/)).toBeInTheDocument();
  });

  it('shows reference_number in the badge when present', () => {
    const event = createCitationEvent('doc-1', 'Some text', 'Doc', 'r', 1, {
      reference_number: 3,
      citation_id: 'cit-xyz',
    });

    render(<CitationEventRenderer event={event} />);

    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.queryByText('cit-xyz')).not.toBeInTheDocument();
  });

  it('falls back to citation_id when reference_number is absent', () => {
    const event = createCitationEvent('doc-1', 'Some text', 'Doc', 'r', 1, {
      citation_id: 'cit-42',
    });

    render(<CitationEventRenderer event={event} />);

    expect(screen.getByText('cit-42')).toBeInTheDocument();
  });

  it('falls back to "?" when neither reference_number nor citation_id exist', () => {
    const event = createCitationEvent('doc-1', 'Some text', 'Doc', 'r', 1, {
      citation_id: undefined,
      reference_number: undefined,
    });
    // Helper always sets citation_id; explicitly clear both.
    delete (event as Record<string, unknown>).citation_id;
    delete (event as Record<string, unknown>).reference_number;

    render(<CitationEventRenderer event={event} />);

    expect(screen.getByText('?')).toBeInTheDocument();
  });

  it('appends the page reference when page is set', () => {
    const event = createCitationEvent('doc-1', 'Cited passage', 'Doc', 'r', 1, {
      page: 17,
    });

    render(<CitationEventRenderer event={event} />);

    expect(screen.getByText(/\(p\. 17\)/)).toBeInTheDocument();
  });

  it('omits the page reference when page is absent', () => {
    const event = createCitationEvent('doc-1', 'Cited passage');

    render(<CitationEventRenderer event={event} />);

    expect(screen.queryByText(/\(p\./)).not.toBeInTheDocument();
  });

  it('merges a custom className onto the outer container', () => {
    const event = createCitationEvent();
    const { container } = render(
      <CitationEventRenderer event={event} className="my-citation-class" />,
    );

    expect(container.firstElementChild).toHaveClass('my-citation-class');
  });
});
