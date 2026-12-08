/**
 * Contract (from DocumentEvent type + EventRendererProps + usage in the
 * event registry):
 *
 * DocumentEventRenderer renders a card for a `document` streaming event.
 * - Always shows a "Document" header label.
 * - Always shows the document title (event.title).
 * - Shows a metadata line joining, in order, with " · " separators:
 *     - mime_type (when present)
 *     - "<word_count, locale-formatted> rows" (when word_count present)
 *     - "<page_count> pages" (when page_count present)
 * - When none of mime_type/word_count/page_count are present, no metadata
 *   line is rendered at all.
 * - Custom className prop is merged onto the outer container.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import { DocumentEventRenderer } from '@/components/chat/event-renderers/document-event-renderer';
import { createDocumentEvent } from '@/__tests__/helpers/eventHelpers';

describe('DocumentEventRenderer', () => {
  it('renders the Document header and the document title', () => {
    const event = createDocumentEvent(
      'doc-1',
      'Quarterly Maritime Report',
      's3://bucket/report.pdf',
      'application/pdf',
    );

    render(<DocumentEventRenderer event={event} />);

    expect(screen.getByText('Document')).toBeInTheDocument();
    expect(screen.getByText('Quarterly Maritime Report')).toBeInTheDocument();
  });

  it('renders mime type, word count, and page count joined with middle dots', () => {
    const event = createDocumentEvent(
      'doc-2',
      'Big Dataset',
      's3://bucket/data.csv',
      'text/csv',
      'resp-123',
      1,
      { word_count: 1234567, page_count: 42 },
    );

    render(<DocumentEventRenderer event={event} />);

    const expectedRows = (1234567).toLocaleString();
    expect(
      screen.getByText(`text/csv · ${expectedRows} rows · 42 pages`),
    ).toBeInTheDocument();
  });

  it('renders only the mime type when counts are absent', () => {
    const event = createDocumentEvent(
      'doc-3',
      'Plain Doc',
      's3://bucket/doc.pdf',
      'application/pdf',
    );

    render(<DocumentEventRenderer event={event} />);

    expect(screen.getByText('application/pdf')).toBeInTheDocument();
    expect(screen.queryByText(/rows/)).not.toBeInTheDocument();
    expect(screen.queryByText(/pages/)).not.toBeInTheDocument();
  });

  it('renders word count without page count', () => {
    const event = createDocumentEvent(
      'doc-4',
      'Rows Only',
      's3://bucket/rows.parquet',
      'application/parquet',
      'resp-123',
      1,
      { word_count: 500 },
    );

    render(<DocumentEventRenderer event={event} />);

    expect(
      screen.getByText(`application/parquet · ${(500).toLocaleString()} rows`),
    ).toBeInTheDocument();
    expect(screen.queryByText(/pages/)).not.toBeInTheDocument();
  });

  it('renders page count without word count', () => {
    const event = createDocumentEvent(
      'doc-5',
      'Pages Only',
      's3://bucket/pages.pdf',
      'application/pdf',
      'resp-123',
      1,
      { page_count: 7 },
    );

    render(<DocumentEventRenderer event={event} />);

    expect(
      screen.getByText('application/pdf · 7 pages'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/rows/)).not.toBeInTheDocument();
  });

  it('omits the metadata line entirely when no metadata fields are set', () => {
    const event = createDocumentEvent(
      'doc-6',
      'Bare Document',
      's3://bucket/bare',
      // mime_type intentionally emptied via override below
      'application/pdf',
      'resp-123',
      1,
      { mime_type: '' },
    );

    const { container } = render(<DocumentEventRenderer event={event} />);

    expect(screen.getByText('Bare Document')).toBeInTheDocument();
    // Only two <p> children would exist if meta rendered; assert the meta
    // paragraph (the one after the title) is absent.
    const paragraphs = container.querySelectorAll('p');
    expect(paragraphs).toHaveLength(1);
    expect(paragraphs[0]).toHaveTextContent('Bare Document');
  });

  it('merges a custom className onto the outer container', () => {
    const event = createDocumentEvent();
    const { container } = render(
      <DocumentEventRenderer event={event} className="my-custom-class" />,
    );

    expect(container.firstElementChild).toHaveClass('my-custom-class');
  });
});
