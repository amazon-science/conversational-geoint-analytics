/**
 * CONTRACT — ContentEventRenderer
 *
 * Given a `content` streaming event, the renderer:
 *  - renders the event's markdown content (empty string when content is
 *    missing — never crashes)
 *  - applies a caller-provided className to the root element
 *  - delegates clicks inside the rendered prose: a click on an element with
 *    the `citation-marker` class and a `data-document-id` attribute looks up
 *    that document in the citation store and opens its `pointer` URL in a
 *    new tab (window.open(pointer, '_blank'))
 *  - clicks on citation markers for unknown documents, documents without a
 *    pointer, markers without a document id, or on ordinary content do NOT
 *    open anything
 */

import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';

import { ContentEventRenderer } from '@/components/chat/event-renderers/content-event-renderer';
import { useCitationStore } from '@/lib/store/citation-slice';
import { createContentEvent } from '@/__tests__/helpers/eventHelpers';

/** Insert a citation-marker span into the rendered prose so the delegated
 *  click handler (attached to the wrapper div) can be exercised. */
function injectCitationMarker(
  container: HTMLElement,
  documentId?: string,
): HTMLElement {
  const prose = container.querySelector('.prose') as HTMLElement;
  const marker = document.createElement('span');
  marker.className = 'citation-marker';
  if (documentId) marker.setAttribute('data-document-id', documentId);
  marker.textContent = '[1]';
  prose.appendChild(marker);
  return marker;
}

describe('ContentEventRenderer', () => {
  let openSpy: jest.SpyInstance;

  beforeEach(() => {
    useCitationStore.getState().reset();
    openSpy = jest.spyOn(window, 'open').mockReturnValue(null);
  });

  afterEach(() => {
    openSpy.mockRestore();
  });

  it('renders the event content as markdown', () => {
    render(<ContentEventRenderer event={createContentEvent('Hello world')} />);

    expect(screen.getByText('Hello world')).toBeInTheDocument();
  });

  it('renders empty content without crashing when content is missing', () => {
    const event = createContentEvent('');
    // Simulate an event whose content field never arrived
    (event as { content?: string }).content = undefined;

    const { container } = render(<ContentEventRenderer event={event} />);

    expect(container.firstElementChild).toBeInTheDocument();
    expect(container.textContent).toBe('');
  });

  it('applies a caller-provided className to the root element', () => {
    const { container } = render(
      <ContentEventRenderer
        event={createContentEvent('x')}
        className="content-extra-class"
      />,
    );

    expect(container.firstElementChild).toHaveClass('content-extra-class');
  });

  it('opens the document pointer in a new tab when a citation marker is clicked', () => {
    useCitationStore.getState().addDocument({
      document_id: 'doc-1',
      title: 'Report',
      pointer: 'https://example.com/report.pdf',
      mime_type: 'application/pdf',
    });

    const { container } = render(
      <ContentEventRenderer event={createContentEvent('See [1]')} />,
    );
    const marker = injectCitationMarker(container, 'doc-1');

    fireEvent.click(marker);

    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(openSpy).toHaveBeenCalledWith(
      'https://example.com/report.pdf',
      '_blank',
    );
  });

  it('does not open anything for a citation marker with an unknown document', () => {
    const { container } = render(
      <ContentEventRenderer event={createContentEvent('See [1]')} />,
    );
    const marker = injectCitationMarker(container, 'missing-doc');

    fireEvent.click(marker);

    expect(openSpy).not.toHaveBeenCalled();
  });

  it('does not open anything when the document has no pointer', () => {
    useCitationStore.getState().addDocument({
      document_id: 'doc-2',
      title: 'No pointer',
      pointer: '',
      mime_type: 'text/plain',
    });

    const { container } = render(
      <ContentEventRenderer event={createContentEvent('See [2]')} />,
    );
    const marker = injectCitationMarker(container, 'doc-2');

    fireEvent.click(marker);

    expect(openSpy).not.toHaveBeenCalled();
  });

  it('does not open anything for a citation marker without a document id', () => {
    const { container } = render(
      <ContentEventRenderer event={createContentEvent('See [3]')} />,
    );
    const marker = injectCitationMarker(container, undefined);

    fireEvent.click(marker);

    expect(openSpy).not.toHaveBeenCalled();
  });

  it('ignores clicks on ordinary (non-citation) content', () => {
    useCitationStore.getState().addDocument({
      document_id: 'doc-1',
      title: 'Report',
      pointer: 'https://example.com/report.pdf',
      mime_type: 'application/pdf',
    });

    render(<ContentEventRenderer event={createContentEvent('Plain text')} />);

    fireEvent.click(screen.getByText('Plain text'));

    expect(openSpy).not.toHaveBeenCalled();
  });
});
