/**
 * Contract of DocumentCard (components/chat/document-card.tsx):
 *
 * Named export `DocumentCard` (memoized component) takes a DocumentEvent
 * plus optional `isNew`, `className`, `summary` and renders:
 * - A heading with the document title, falling back to the literal
 *   "Document" when the title is empty.
 * - When `summary` is non-empty: the summary text, and NO domain/page-count
 *   metadata line.
 * - When `summary` is empty and the pointer is a parseable http(s) URL:
 *   the URL's hostname, plus "<N> pages" when page_count is set (omitted
 *   otherwise).
 * - When the pointer is not http (e.g. s3://) or is an unparseable http
 *   string: no hostname line; and the "View source" link only appears for
 *   pointers that start with "http".
 * - Web documents (pointer starts with "http") render a "View source"
 *   anchor with href = pointer, opening in a new tab with
 *   rel="noopener noreferrer".
 *
 * Default export: a memo wrapper that only re-renders when
 * title/pointer/mime_type/isNew/className change — notably a changed
 * `summary` alone does NOT trigger a re-render (stale summary is kept),
 * while a changed title does re-render.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import DefaultDocumentCard, {
  DocumentCard,
} from '@/components/chat/document-card';
import type { DocumentEvent } from '@/lib/services/streaming-types';

function makeDocument(overrides: Partial<DocumentEvent> = {}): DocumentEvent {
  return {
    type: 'document',
    response_id: 'resp-1',
    document_id: 'doc-1',
    title: 'Maritime Traffic Report',
    pointer: 'https://reports.example.com/maritime/2026.pdf',
    mime_type: 'application/pdf',
    ...overrides,
  };
}

describe('DocumentCard', () => {
  it('renders the document title as a heading', () => {
    render(<DocumentCard document={makeDocument()} />);

    expect(
      screen.getByRole('heading', { name: 'Maritime Traffic Report' }),
    ).toBeInTheDocument();
  });

  it('falls back to "Document" when the title is empty', () => {
    render(<DocumentCard document={makeDocument({ title: '' })} />);

    expect(
      screen.getByRole('heading', { name: 'Document' }),
    ).toBeInTheDocument();
  });

  it('shows the summary and hides the domain metadata when a summary is provided', () => {
    render(
      <DocumentCard
        document={makeDocument({ page_count: 12 })}
        summary="Vessel movements in the Baltic Sea."
      />,
    );

    expect(
      screen.getByText('Vessel movements in the Baltic Sea.'),
    ).toBeInTheDocument();
    expect(screen.queryByText('reports.example.com')).not.toBeInTheDocument();
    expect(screen.queryByText('12 pages')).not.toBeInTheDocument();
  });

  it('shows hostname and page count for web documents without a summary', () => {
    render(<DocumentCard document={makeDocument({ page_count: 42 })} />);

    expect(screen.getByText('reports.example.com')).toBeInTheDocument();
    expect(screen.getByText('42 pages')).toBeInTheDocument();
  });

  it('omits the page count when page_count is not set', () => {
    render(<DocumentCard document={makeDocument()} />);

    expect(screen.getByText('reports.example.com')).toBeInTheDocument();
    expect(screen.queryByText(/pages/)).not.toBeInTheDocument();
  });

  it('renders a "View source" link opening the pointer in a new tab', () => {
    render(<DocumentCard document={makeDocument()} />);

    const link = screen.getByRole('link', { name: /view source/i });
    expect(link).toHaveAttribute(
      'href',
      'https://reports.example.com/maritime/2026.pdf',
    );
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('renders no hostname or link for non-http pointers', () => {
    render(
      <DocumentCard
        document={makeDocument({ pointer: 's3://bucket/key.pdf' })}
      />,
    );

    expect(
      screen.queryByRole('link', { name: /view source/i }),
    ).not.toBeInTheDocument();
    // No hostname line either.
    expect(screen.queryByText('bucket')).not.toBeInTheDocument();
  });

  it('tolerates unparseable http pointers: no hostname, but link still renders', () => {
    render(<DocumentCard document={makeDocument({ pointer: 'http://' })} />);

    // URL parsing fails -> no domain metadata line, even without a summary.
    const heading = screen.getByRole('heading', {
      name: 'Maritime Traffic Report',
    });
    expect(heading).toBeInTheDocument();
    expect(screen.queryByText(/pages/)).not.toBeInTheDocument();
    // The pointer still "starts with http", so the source link is kept.
    expect(
      screen.getByRole('link', { name: /view source/i }),
    ).toHaveAttribute('href', 'http://');
  });

  it('applies the fade-in animation class only when isNew is true', () => {
    const { container, rerender } = render(
      <DocumentCard document={makeDocument()} isNew />,
    );
    const card = container.querySelector('.document-card');
    expect(card).toHaveClass('animate-fade-in');

    rerender(<DocumentCard document={makeDocument()} isNew={false} />);
    expect(container.querySelector('.document-card')).not.toHaveClass(
      'animate-fade-in',
    );
  });

  it('passes a custom className through to the card element', () => {
    const { container } = render(
      <DocumentCard document={makeDocument()} className="custom-class" />,
    );
    expect(container.querySelector('.document-card')).toHaveClass(
      'custom-class',
    );
  });

  it('handles a missing pointer without crashing (title only, no link)', () => {
    render(
      <DocumentCard
        document={makeDocument({ pointer: undefined as unknown as string })}
      />,
    );

    expect(
      screen.getByRole('heading', { name: 'Maritime Traffic Report' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: /view source/i }),
    ).not.toBeInTheDocument();
  });
});

describe('default export memoization', () => {
  it('does NOT re-render when only the summary changes (stale summary kept)', () => {
    const doc = makeDocument();
    const { rerender } = render(
      <DefaultDocumentCard document={doc} summary="First summary" />,
    );
    expect(screen.getByText('First summary')).toBeInTheDocument();

    rerender(<DefaultDocumentCard document={doc} summary="Second summary" />);

    // The custom comparator ignores `summary`, so the old one persists.
    expect(screen.getByText('First summary')).toBeInTheDocument();
    expect(screen.queryByText('Second summary')).not.toBeInTheDocument();
  });

  it('re-renders when the title changes', () => {
    const doc = makeDocument();
    const { rerender } = render(
      <DefaultDocumentCard document={doc} summary="First summary" />,
    );

    rerender(
      <DefaultDocumentCard
        document={{ ...doc, title: 'Updated Title' }}
        summary="Second summary"
      />,
    );

    expect(
      screen.getByRole('heading', { name: 'Updated Title' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Second summary')).toBeInTheDocument();
  });

  it('re-renders when isNew changes', () => {
    const doc = makeDocument();
    const { rerender } = render(
      <DefaultDocumentCard document={doc} summary="First summary" />,
    );

    rerender(
      <DefaultDocumentCard document={doc} isNew summary="Second summary" />,
    );

    expect(screen.getByText('Second summary')).toBeInTheDocument();
  });
});
