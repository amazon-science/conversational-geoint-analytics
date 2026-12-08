/**
 * Contract under test: components/rendering/rendering-context.tsx
 *
 * Exports:
 *  - RenderingProvider: React provider that owns rendering preferences state.
 *  - useRenderingPreferences: hook returning preferences + actions.
 *
 * Observable contract:
 *  1. Defaults (no persisted state): inlineDocuments=true, inlineCitations=true,
 *     sidebarVisible=true, showEventTimestamps=false, showEventTypes=false,
 *     expandedEvents={}.
 *  2. Initial state is hydrated from localStorage key "rendering-preferences"
 *     (merged over defaults). A corrupt value is ignored (falls back to
 *     defaults, logs an error, does not throw).
 *  3. Preferences are persisted back to the same localStorage key, debounced
 *     by 500ms (a change followed by another change within 500ms only writes
 *     the latest value).
 *  4. toggleEventExpansion(id) flips expandedEvents[id]; other ids are
 *     preserved. toggleSidebar() flips sidebarVisible. setInlineDocuments /
 *     setInlineCitations set their flags to the given boolean.
 *  5. getEventKey(event) returns `${type}-${response_id}-${sequence}` with
 *     fallbacks "unknown" / "no-id" for missing type/response_id, and a
 *     stable per-provider random suffix when sequence is absent (so two calls
 *     for the same sequence-less event return the same key).
 *  6. isEventExpanded(event) reflects expandedEvents for the key
 *     `${type}-${response_id}-${sequence}` (empty suffix when no sequence),
 *     so toggling getEventKey(event)'s key for an event WITH a sequence makes
 *     isEventExpanded(event) true.
 *  7. useRenderingPreferences outside a provider returns inert defaults
 *     (no-op actions, getEventKey -> '', isEventExpanded -> false).
 */

import React from 'react';
import { render, screen, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  RenderingProvider,
  useRenderingPreferences,
} from '@/components/rendering/rendering-context';
import type { StreamingEvent } from '@/lib/services/streaming-types';

const STORAGE_KEY = 'rendering-preferences';

const makeEvent = (overrides: Record<string, unknown> = {}): StreamingEvent =>
  ({
    type: 'content',
    response_id: 'resp-1',
    sequence: 7,
    ...overrides,
  }) as unknown as StreamingEvent;

/** Test harness that surfaces context state and actions in the DOM. */
function Harness({ event }: { event?: StreamingEvent }) {
  const prefs = useRenderingPreferences();
  const evt = event ?? makeEvent();
  return (
    <div>
      <span data-testid="inline-documents">
        {String(prefs.inlineDocuments)}
      </span>
      <span data-testid="inline-citations">
        {String(prefs.inlineCitations)}
      </span>
      <span data-testid="sidebar-visible">{String(prefs.sidebarVisible)}</span>
      <span data-testid="show-timestamps">
        {String(prefs.showEventTimestamps)}
      </span>
      <span data-testid="show-types">{String(prefs.showEventTypes)}</span>
      <span data-testid="expanded-events">
        {JSON.stringify(prefs.expandedEvents)}
      </span>
      <span data-testid="event-key">{prefs.getEventKey(evt)}</span>
      <span data-testid="event-key-again">{prefs.getEventKey(evt)}</span>
      <span data-testid="event-expanded">
        {String(prefs.isEventExpanded(evt))}
      </span>
      <button onClick={() => prefs.toggleSidebar()}>toggle sidebar</button>
      <button onClick={() => prefs.setInlineDocuments(false)}>
        hide documents
      </button>
      <button onClick={() => prefs.setInlineDocuments(true)}>
        show documents
      </button>
      <button onClick={() => prefs.setInlineCitations(false)}>
        hide citations
      </button>
      <button onClick={() => prefs.toggleEventExpansion(prefs.getEventKey(evt))}>
        toggle event
      </button>
      <button onClick={() => prefs.toggleEventExpansion('other-key')}>
        toggle other
      </button>
    </div>
  );
}

function renderWithProvider(event?: StreamingEvent) {
  return render(
    <RenderingProvider>
      <Harness event={event} />
    </RenderingProvider>,
  );
}

describe('rendering-context', () => {
  beforeEach(() => {
    localStorage.clear();
    jest.restoreAllMocks();
  });

  describe('defaults and hydration', () => {
    it('provides documented defaults when nothing is persisted', () => {
      renderWithProvider();
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
      expect(screen.getByTestId('inline-citations')).toHaveTextContent('true');
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('true');
      expect(screen.getByTestId('show-timestamps')).toHaveTextContent('false');
      expect(screen.getByTestId('show-types')).toHaveTextContent('false');
      expect(screen.getByTestId('expanded-events')).toHaveTextContent('{}');
    });

    it('hydrates saved preferences merged over defaults', () => {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ sidebarVisible: false, inlineCitations: false }),
      );
      renderWithProvider();
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('false');
      expect(screen.getByTestId('inline-citations')).toHaveTextContent(
        'false',
      );
      // Untouched keys keep their defaults
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
    });

    it('falls back to defaults and does not throw on corrupt persisted JSON', () => {
      const consoleError = jest
        .spyOn(console, 'error')
        .mockImplementation(() => {});
      localStorage.setItem(STORAGE_KEY, '{not json');
      renderWithProvider();
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('true');
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
      expect(consoleError).toHaveBeenCalled();
      expect(screen.getByTestId('expanded-events')).toHaveTextContent('{}');
    });
  });

  describe('actions', () => {
    it('toggleSidebar flips sidebar visibility back and forth', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      await user.click(screen.getByText('toggle sidebar'));
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('false');
      await user.click(screen.getByText('toggle sidebar'));
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('true');
    });

    it('setInlineDocuments sets the flag to the exact value given', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      await user.click(screen.getByText('hide documents'));
      expect(screen.getByTestId('inline-documents')).toHaveTextContent(
        'false',
      );
      // Setting again to the same value keeps false (set, not toggle)
      await user.click(screen.getByText('hide documents'));
      expect(screen.getByTestId('inline-documents')).toHaveTextContent(
        'false',
      );
      await user.click(screen.getByText('show documents'));
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
    });

    it('setInlineCitations sets the flag', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      await user.click(screen.getByText('hide citations'));
      expect(screen.getByTestId('inline-citations')).toHaveTextContent(
        'false',
      );
    });

    it('toggleEventExpansion flips one key and preserves others', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      await user.click(screen.getByText('toggle other'));
      await user.click(screen.getByText('toggle event'));
      const expanded = JSON.parse(
        screen.getByTestId('expanded-events').textContent!,
      );
      expect(expanded).toEqual({
        'other-key': true,
        'content-resp-1-7': true,
      });
      // Toggle off flips only that key back
      await user.click(screen.getByText('toggle event'));
      const expanded2 = JSON.parse(
        screen.getByTestId('expanded-events').textContent!,
      );
      expect(expanded2).toEqual({
        'other-key': true,
        'content-resp-1-7': false,
      });
    });
  });

  describe('getEventKey', () => {
    it('builds key from type, response_id and sequence', () => {
      renderWithProvider(
        makeEvent({ type: 'tool_use', response_id: 'r-9', sequence: 42 }),
      );
      expect(screen.getByTestId('event-key')).toHaveTextContent(
        'tool_use-r-9-42',
      );
    });

    it('falls back to "unknown"/"no-id" for missing type and response_id', () => {
      renderWithProvider(
        makeEvent({
          type: undefined,
          response_id: undefined,
          sequence: 3,
        }),
      );
      expect(screen.getByTestId('event-key')).toHaveTextContent(
        'unknown-no-id-3',
      );
    });

    it('uses a stable random suffix when sequence is missing', () => {
      renderWithProvider(makeEvent({ sequence: undefined }));
      const key1 = screen.getByTestId('event-key').textContent!;
      const key2 = screen.getByTestId('event-key-again').textContent!;
      expect(key1).toMatch(/^content-resp-1-.+/);
      expect(key1).toBe(key2); // stable across calls within the provider
      // The suffix is non-empty (not just the prefix)
      expect(key1.length).toBeGreaterThan('content-resp-1-'.length);
    });
  });

  describe('isEventExpanded', () => {
    it('is false by default and true after toggling the event key', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      expect(screen.getByTestId('event-expanded')).toHaveTextContent('false');
      await user.click(screen.getByText('toggle event'));
      expect(screen.getByTestId('event-expanded')).toHaveTextContent('true');
      await user.click(screen.getByText('toggle event'));
      expect(screen.getByTestId('event-expanded')).toHaveTextContent('false');
    });

    it('does not report unrelated expanded keys as expanded', async () => {
      const user = userEvent.setup();
      renderWithProvider();
      await user.click(screen.getByText('toggle other'));
      expect(screen.getByTestId('event-expanded')).toHaveTextContent('false');
    });
  });

  describe('debounced persistence', () => {
    it('writes preferences to localStorage 500ms after a change', async () => {
      jest.useFakeTimers();
      try {
        const user = userEvent.setup({
          advanceTimers: jest.advanceTimersByTime,
        });
        renderWithProvider();
        // Flush the initial-mount debounce so it doesn't mask the change
        act(() => {
          jest.advanceTimersByTime(500);
        });
        await user.click(screen.getByText('toggle sidebar'));
        // Not yet written before the debounce interval elapses
        act(() => {
          jest.advanceTimersByTime(499);
        });
        expect(
          JSON.parse(localStorage.getItem(STORAGE_KEY)!).sidebarVisible,
        ).toBe(true);
        act(() => {
          jest.advanceTimersByTime(1);
        });
        const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!);
        expect(saved.sidebarVisible).toBe(false);
        expect(saved.inlineDocuments).toBe(true);
      } finally {
        jest.useRealTimers();
      }
    });

    it('debounces rapid changes: only the latest value is written', async () => {
      jest.useFakeTimers();
      try {
        const user = userEvent.setup({
          advanceTimers: jest.advanceTimersByTime,
        });
        renderWithProvider();
        act(() => {
          jest.advanceTimersByTime(500);
        });
        const setItem = jest.spyOn(Storage.prototype, 'setItem');
        await user.click(screen.getByText('hide documents'));
        act(() => {
          jest.advanceTimersByTime(300);
        });
        await user.click(screen.getByText('hide citations'));
        act(() => {
          jest.advanceTimersByTime(500);
        });
        expect(setItem).toHaveBeenCalledTimes(1);
        const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!);
        expect(saved.inlineDocuments).toBe(false);
        expect(saved.inlineCitations).toBe(false);
      } finally {
        jest.useRealTimers();
      }
    });

    it('logs but survives a localStorage write failure', async () => {
      jest.useFakeTimers();
      try {
        const consoleError = jest
          .spyOn(console, 'error')
          .mockImplementation(() => {});
        jest
          .spyOn(Storage.prototype, 'setItem')
          .mockImplementation(() => {
            throw new Error('quota exceeded');
          });
        const user = userEvent.setup({
          advanceTimers: jest.advanceTimersByTime,
        });
        renderWithProvider();
        await user.click(screen.getByText('toggle sidebar'));
        act(() => {
          jest.advanceTimersByTime(500);
        });
        expect(consoleError).toHaveBeenCalledWith(
          expect.stringContaining('rendering-preferences'),
          expect.any(Error),
        );
        // The app state itself is unaffected by the failed write
        expect(screen.getByTestId('sidebar-visible')).toHaveTextContent(
          'false',
        );
      } finally {
        jest.useRealTimers();
      }
    });
  });

  describe('useRenderingPreferences outside a provider', () => {
    it('returns inert defaults with no-op actions', () => {
      render(<Harness />);
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('true');
      // Default getEventKey returns '' and isEventExpanded returns false
      expect(screen.getByTestId('event-key').textContent).toBe('');
      expect(screen.getByTestId('event-expanded')).toHaveTextContent('false');
    });

    it('no-op actions do not throw or change state', async () => {
      const user = userEvent.setup();
      render(<Harness />);
      await user.click(screen.getByText('toggle sidebar'));
      await user.click(screen.getByText('hide documents'));
      await user.click(screen.getByText('toggle event'));
      expect(screen.getByTestId('sidebar-visible')).toHaveTextContent('true');
      expect(screen.getByTestId('inline-documents')).toHaveTextContent('true');
      expect(screen.getByTestId('expanded-events')).toHaveTextContent('{}');
    });
  });
});
