/**
 * Contract of DocumentSidebar (components/chat/document-sidebar.tsx):
 *
 * - Renders nothing at all when there are no documents (from store for the
 *   given chatId, nor from the deprecated `documents` prop) and no mergeable
 *   citations.
 * - Reads documents via useChatDocuments(chatId) and citations via
 *   useChatCitations(chatId); citations that carry a document_id AND a
 *   document_title and whose document_id is not already among the documents
 *   are surfaced as additional source cards. Citations duplicating an
 *   existing document_id are NOT duplicated.
 * - If the deprecated `documents` prop is provided and non-empty, it takes
 *   precedence over store documents and a deprecation warning is logged.
 * - Without a chatId, store documents/citations are ignored; only prop
 *   documents can produce content.
 * - Desktop (media query not matching), sidebar visible (default from
 *   RenderingProvider): shows horizontal "Sources"/"Artifacts" tabs, a
 *   collapse button (aria-label "Collapse documents panel"), and one
 *   DocumentCard per sidebar item under the Sources tab. Switching to the
 *   Artifacts tab shows "No artifacts available" and hides the cards;
 *   switching back restores them.
 * - Clicking the collapse button hides the content area and shows collapsed
 *   tab rails; clicking a collapsed "Sources"/"Artifacts" tab re-expands the
 *   sidebar (toggleSidebar through the RenderingPreferences context).
 * - Mobile (media query matching): renders a floating "Show documents panel"
 *   button; clicking it opens a modal listing the documents with a close
 *   button that dismisses the modal.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import { DocumentSidebar } from '@/components/chat/document-sidebar';
import { RenderingProvider } from '@/components/rendering/rendering-context';
import { useMessageStore } from '@/lib/store/message/message-slice';
import type { DocumentEvent } from '@/lib/services/streaming-types';

// Boundary mock: zustand store (components are tested with a mocked store).
jest.mock('@/lib/store/message/message-slice', () => ({
  useMessageStore: jest.fn(),
}));

// Browser API boundary: matchMedia (used by useMediaQuery).
let isMobileViewport = false;
beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: jest.fn().mockImplementation((query: string) => ({
      matches: isMobileViewport,
      media: query,
      onchange: null,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      addListener: jest.fn(),
      removeListener: jest.fn(),
      dispatchEvent: jest.fn(),
    })),
  });
});

const CHAT_ID = 'chat-1';

const makeDoc = (
  id: string,
  title: string,
  extra: Partial<DocumentEvent> = {},
): DocumentEvent =>
  ({
    type: 'document',
    document_id: id,
    pointer: `s3://bucket/${id}.pdf`,
    title,
    mime_type: 'application/pdf',
    ...extra,
  }) as DocumentEvent;

interface StoreShape {
  chatDocuments?: Record<string, DocumentEvent[]>;
  chatCitations?: Record<string, unknown[]>;
}

function setStoreState(state: StoreShape) {
  (useMessageStore as unknown as jest.Mock).mockImplementation(
    (selector: (s: StoreShape) => unknown) => selector(state),
  );
}

function renderSidebar(props: React.ComponentProps<typeof DocumentSidebar>) {
  return render(
    <RenderingProvider>
      <DocumentSidebar {...props} />
    </RenderingProvider>,
  );
}

beforeEach(() => {
  isMobileViewport = false;
  localStorage.clear();
  setStoreState({ chatDocuments: {}, chatCitations: {} });
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('DocumentSidebar — empty states', () => {
  it('renders nothing when the chat has no documents or citations', () => {
    const { container } = renderSidebar({ chatId: CHAT_ID });
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing without a chatId even if the store has documents', () => {
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Store Doc')] },
      chatCitations: {},
    });
    const { container } = renderSidebar({});
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when only citations exist (no documents)', () => {
    // sidebarItems short-circuits to [] when there are zero documents,
    // even if citations are present.
    setStoreState({
      chatDocuments: { [CHAT_ID]: [] },
      chatCitations: {
        [CHAT_ID]: [
          {
            document_id: 'c1',
            document_title: 'Citation Only',
            document_pointer: 'http://x.test/a.pdf',
          },
        ],
      },
    });
    const { container } = renderSidebar({ chatId: CHAT_ID });
    expect(container).toBeEmptyDOMElement();
  });
});

describe('DocumentSidebar — desktop expanded view', () => {
  it('shows document cards from the store under the Sources tab', () => {
    setStoreState({
      chatDocuments: {
        [CHAT_ID]: [makeDoc('d1', 'Alpha Report'), makeDoc('d2', 'Bravo Map')],
      },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });

    expect(screen.getByText('Alpha Report')).toBeInTheDocument();
    expect(screen.getByText('Bravo Map')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Collapse documents panel' }),
    ).toBeInTheDocument();
    expect(screen.queryByText('No artifacts available')).not.toBeInTheDocument();
  });

  it('passes the document summary through to the card', () => {
    setStoreState({
      chatDocuments: {
        [CHAT_ID]: [
          makeDoc('d1', 'Summarized Doc', {
            summary: 'A concise synopsis of the doc',
          } as Partial<DocumentEvent>),
        ],
      },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });
    expect(
      screen.getByText('A concise synopsis of the doc'),
    ).toBeInTheDocument();
  });

  it('merges citations with document info into the sources list without duplicating existing docs', () => {
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Alpha Report')] },
      chatCitations: {
        [CHAT_ID]: [
          // New citation → should appear as a card
          {
            document_id: 'c9',
            document_title: 'Cited Study',
            document_pointer: 'http://example.test/study.pdf',
          },
          // Duplicate of an existing doc → must NOT be added again
          { document_id: 'd1', document_title: 'Alpha Report Dup' },
          // Missing title → excluded
          { document_id: 'c10' },
          // Missing document_id → excluded
          { document_title: 'No Id Citation' },
        ],
      },
    });
    renderSidebar({ chatId: CHAT_ID });

    expect(screen.getByText('Cited Study')).toBeInTheDocument();
    expect(screen.getAllByText('Alpha Report')).toHaveLength(1);
    expect(screen.queryByText('Alpha Report Dup')).not.toBeInTheDocument();
    expect(screen.queryByText('No Id Citation')).not.toBeInTheDocument();
    // Exactly two cards total: the doc and the new citation
    expect(document.querySelectorAll('.document-card')).toHaveLength(2);
  });

  it('switches between Sources and Artifacts tabs', async () => {
    const user = userEvent.setup();
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Alpha Report')] },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });

    await user.click(screen.getByText('Artifacts'));
    expect(screen.getByText('No artifacts available')).toBeInTheDocument();
    expect(screen.queryByText('Alpha Report')).not.toBeInTheDocument();

    await user.click(screen.getByText('Sources'));
    expect(screen.getByText('Alpha Report')).toBeInTheDocument();
    expect(screen.queryByText('No artifacts available')).not.toBeInTheDocument();
  });

  it('collapses on the collapse button and re-expands from a collapsed tab', async () => {
    const user = userEvent.setup();
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Alpha Report')] },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });

    // Collapse
    await user.click(
      screen.getByRole('button', { name: 'Collapse documents panel' }),
    );
    expect(screen.queryByText('Alpha Report')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Collapse documents panel' }),
    ).not.toBeInTheDocument();
    // Collapsed rails render Sources/Artifacts labels (fixed + in-flow rails)
    expect(screen.getAllByText('Sources').length).toBeGreaterThanOrEqual(1);

    // Re-expand by clicking a collapsed "Artifacts" tab — should expand AND
    // activate the artifacts tab
    await user.click(screen.getAllByText('Artifacts')[0]);
    expect(screen.getByText('No artifacts available')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Collapse documents panel' }),
    ).toBeInTheDocument();
  });

  // When collapsed, the component renders TWO tab rails (a fixed-position one
  // and an in-flow one). Each rail's Sources/Artifacts tab must re-expand the
  // sidebar, so exercise each rail independently (index 0 = fixed, 1 = in-flow).
  it.each([0, 1])(
    're-expands via collapsed Sources tab in rail %i and shows document cards again',
    async (railIndex) => {
      const user = userEvent.setup();
      setStoreState({
        chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Alpha Report')] },
        chatCitations: {},
      });
      renderSidebar({ chatId: CHAT_ID });

      await user.click(
        screen.getByRole('button', { name: 'Collapse documents panel' }),
      );
      expect(screen.queryByText('Alpha Report')).not.toBeInTheDocument();
      expect(screen.getAllByText('Sources')).toHaveLength(2);

      await user.click(screen.getAllByText('Sources')[railIndex]);
      expect(screen.getByText('Alpha Report')).toBeInTheDocument();
    },
  );

  it.each([0, 1])(
    're-expands via collapsed Artifacts tab in rail %i and activates the artifacts tab',
    async (railIndex) => {
      const user = userEvent.setup();
      setStoreState({
        chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Alpha Report')] },
        chatCitations: {},
      });
      renderSidebar({ chatId: CHAT_ID });

      await user.click(
        screen.getByRole('button', { name: 'Collapse documents panel' }),
      );
      expect(screen.getAllByText('Artifacts')).toHaveLength(2);

      await user.click(screen.getAllByText('Artifacts')[railIndex]);
      expect(screen.getByText('No artifacts available')).toBeInTheDocument();
      expect(
        screen.getByRole('button', { name: 'Collapse documents panel' }),
      ).toBeInTheDocument();
    },
  );
});

describe('DocumentSidebar — deprecated documents prop', () => {
  it('prefers prop documents over store documents and logs a deprecation warning', () => {
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('sd', 'Store Doc')] },
      chatCitations: {},
    });
    renderSidebar({
      chatId: CHAT_ID,
      documents: [makeDoc('pd', 'Prop Doc')],
    });

    expect(screen.getByText('Prop Doc')).toBeInTheDocument();
    expect(screen.queryByText('Store Doc')).not.toBeInTheDocument();
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('deprecated'),
    );
  });

  it('renders prop documents even without a chatId', () => {
    renderSidebar({ documents: [makeDoc('pd', 'Legacy Only Doc')] });
    expect(screen.getByText('Legacy Only Doc')).toBeInTheDocument();
  });

  it('falls back to store documents when the prop is an empty array', () => {
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('sd', 'Store Doc')] },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID, documents: [] });
    expect(screen.getByText('Store Doc')).toBeInTheDocument();
  });
});

describe('DocumentSidebar — mobile view', () => {
  beforeEach(() => {
    isMobileViewport = true;
  });

  it('shows a floating toggle and opens a modal listing documents', async () => {
    const user = userEvent.setup();
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Mobile Doc')] },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });

    // Modal closed initially — no document cards yet
    expect(screen.queryByText('Mobile Doc')).not.toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Show documents panel' }),
    );
    expect(screen.getByText('Mobile Doc')).toBeInTheDocument();
  });

  it('closes the modal with the close button', async () => {
    const user = userEvent.setup();
    setStoreState({
      chatDocuments: { [CHAT_ID]: [makeDoc('d1', 'Mobile Doc')] },
      chatCitations: {},
    });
    renderSidebar({ chatId: CHAT_ID });

    await user.click(
      screen.getByRole('button', { name: 'Show documents panel' }),
    );
    expect(screen.getByText('Mobile Doc')).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Close documents panel' }),
    );
    expect(screen.queryByText('Mobile Doc')).not.toBeInTheDocument();
  });

  it('renders nothing on mobile when there are no documents', () => {
    const { container } = renderSidebar({ chatId: CHAT_ID });
    expect(container).toBeEmptyDOMElement();
  });
});
