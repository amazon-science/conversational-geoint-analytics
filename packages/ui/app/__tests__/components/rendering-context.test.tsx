/**
 * Contract under test (components/rendering/rendering-context.tsx):
 *
 * RenderingProvider provides rendering preferences via React context,
 * consumed with useRenderingPreferences():
 *
 * 1. Defaults: inlineDocuments=true, inlineCitations=true, sidebarVisible=true,
 *    showEventTimestamps=false, showEventTypes=false, expandedEvents={}.
 * 2. Initial state is hydrated from localStorage key "rendering-preferences"
 *    (parsed JSON merged over defaults). Corrupt JSON falls back to defaults
 *    without throwing.
 * 3. Preferences are persisted back to the same localStorage key, debounced
 *    by 500ms (rapid successive changes result in one save of final state).
 *    Persistence failures are swallowed (logged, no crash).
 * 4. toggleSidebar() flips sidebarVisible; setInlineDocuments(b) /
 *    setInlineCitations(b) set their flags.
 * 5. getEventKey(event) returns `${type}-${response_id}-${sequence}` when
 *    sequence is present; missing type -> "unknown", missing response_id ->
 *    "no-id"; missing sequence -> a per-provider-instance random suffix that
 *    is stable across renders.
 * 6. toggleEventExpansion(key) flips expandedEvents[key];
 *    isEventExpanded(event) reports expansion using the sequence-based key
 *    (empty suffix when no sequence) and returns false for unknown events.
 * 7. useRenderingPreferences() outside a provider returns defaults with
 *    no-op actions (getEventKey -> "", isEventExpanded -> false).
 */

import React from 'react';
import { render, screen, act, fireEvent } from '@testing-library/react';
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

/** Harness exposing the context values and actions as DOM. */
function Harness({ event }: { event?: StreamingEvent }) {
  const prefs = useRenderingPreferences();
  const ev = event ?? makeEvent();
  return (
    <div>
      <div data-testid="inlineDocuments">{String(prefs.inlineDocuments)}</div>
      <div data-testid="inlineCitations">{String(prefs.inlineCitations)}</div>
      <div data-testid="sidebarVisible">{String(prefs.sidebarVisible)}</div>
      <div data-testid="showEventTimestamps">
        {String(prefs.showEventTimestamps)}
      </div>
      <div data-testid="showEventTypes">{String(prefs.showEventTypes)}</div>
      <div data-testid="eventKey">{prefs.getEventKey(ev)}</div>
      <div data-testid="isExpanded">{String(prefs.isEventExpanded(ev))}</div>
      <button onClick={() => prefs.toggleSidebar()}>toggle-sidebar</button>
      <button onClick={() => prefs.setInlineDocuments(false)}>
        docs-off
      </button>
      <button onClick={() => prefs.setInlineDocuments(true)}>docs-on</button>
      <button onClick={() => prefs.setInlineCitations(false)}>
        citations-off
      </button>
      <button onClick={() => prefs.toggleEventExpansion(prefs.getEventKey(ev))}>
        toggle-event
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

beforeEach(() => {
  localStorage.clear();
  jest.useFakeTimers();
});

afterEach(() => {
  act(() => {
    jest.runOnlyPendingTimers();
  });
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe('RenderingProvider defaults and hydration', () => {
  it('provides default preferences when localStorage is empty', () => {
    renderWithProvider();
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('true');
    expect(screen.getByTestId('inlineCitations')).toHaveTextContent('true');
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('true');
    expect(screen.getByTestId('showEventTimestamps')).toHaveTextContent(
      'false',
    );
    expect(screen.getByTestId('showEventTypes')).toHaveTextContent('false');
    expect(screen.getByTestId('isExpanded')).toHaveTextContent('false');
  });

  it('hydrates saved preferences from localStorage, merged over defaults', () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ sidebarVisible: false, showEventTypes: true }),
    );
    renderWithProvider();
    // overridden values
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('false');
    expect(screen.getByTestId('showEventTypes')).toHaveTextContent('true');
    // untouched defaults survive the merge
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('true');
    expect(screen.getByTestId('inlineCitations')).toHaveTextContent('true');
  });

  it('falls back to defaults when saved preferences are corrupt JSON', () => {
    const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    localStorage.setItem(STORAGE_KEY, '{not-json');
    renderWithProvider();
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('true');
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('true');
    expect(errSpy).toHaveBeenCalled();
  });

  it('restores expandedEvents from localStorage so isEventExpanded reflects it', () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ expandedEvents: { 'content-resp-1-7': true } }),
    );
    renderWithProvider(makeEvent({ sequence: 7 }));
    expect(screen.getByTestId('isExpanded')).toHaveTextContent('true');
  });
});

describe('preference actions', () => {
  it('toggleSidebar flips sidebarVisible back and forth', () => {
    renderWithProvider();
    fireEvent.click(screen.getByText('toggle-sidebar'));
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('false');
    fireEvent.click(screen.getByText('toggle-sidebar'));
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('true');
  });

  it('setInlineDocuments sets the flag to the given value', () => {
    renderWithProvider();
    fireEvent.click(screen.getByText('docs-off'));
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('false');
    fireEvent.click(screen.getByText('docs-on'));
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('true');
  });

  it('setInlineCitations sets the flag and leaves other prefs alone', () => {
    renderWithProvider();
    fireEvent.click(screen.getByText('citations-off'));
    expect(screen.getByTestId('inlineCitations')).toHaveTextContent('false');
    expect(screen.getByTestId('inlineDocuments')).toHaveTextContent('true');
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('true');
  });
});

describe('event keys and expansion', () => {
  it('getEventKey uses type-responseId-sequence when sequence is present', () => {
    renderWithProvider(
      makeEvent({ type: 'tool_use', response_id: 'abc', sequence: 42 }),
    );
    expect(screen.getByTestId('eventKey')).toHaveTextContent(
      'tool_use-abc-42',
    );
  });

  it('getEventKey substitutes "unknown" and "no-id" for missing fields', () => {
    renderWithProvider(
      makeEvent({ type: undefined, response_id: undefined, sequence: 3 }),
    );
    expect(screen.getByTestId('eventKey')).toHaveTextContent(
      'unknown-no-id-3',
    );
  });

  it('getEventKey without sequence appends a stable random suffix', () => {
    renderWithProvider(makeEvent({ sequence: undefined }));
    const first = screen.getByTestId('eventKey').textContent!;
    expect(first).toMatch(/^content-resp-1-.+/);
    const suffix = first.replace(/^content-resp-1-/, '');
    expect(suffix.length).toBeGreaterThan(0);
    // Trigger a re-render via a state change; suffix must be stable
    fireEvent.click(screen.getByText('toggle-sidebar'));
    expect(screen.getByTestId('eventKey').textContent).toBe(first);
  });

  it('toggleEventExpansion flips isEventExpanded for the matching event', () => {
    renderWithProvider(makeEvent({ sequence: 9 }));
    expect(screen.getByTestId('isExpanded')).toHaveTextContent('false');
    fireEvent.click(screen.getByText('toggle-event'));
    expect(screen.getByTestId('isExpanded')).toHaveTextContent('true');
    fireEvent.click(screen.getByText('toggle-event'));
    expect(screen.getByTestId('isExpanded')).toHaveTextContent('false');
  });

  it('expansion of one event does not leak to a different event key', () => {
    function TwoEvents() {
      const prefs = useRenderingPreferences();
      const a = makeEvent({ sequence: 1 });
      const b = makeEvent({ sequence: 2 });
      return (
        <div>
          <div data-testid="a-expanded">{String(prefs.isEventExpanded(a))}</div>
          <div data-testid="b-expanded">{String(prefs.isEventExpanded(b))}</div>
          <button onClick={() => prefs.toggleEventExpansion(prefs.getEventKey(a))}>
            toggle-a
          </button>
        </div>
      );
    }
    render(
      <RenderingProvider>
        <TwoEvents />
      </RenderingProvider>,
    );
    fireEvent.click(screen.getByText('toggle-a'));
    expect(screen.getByTestId('a-expanded')).toHaveTextContent('true');
    expect(screen.getByTestId('b-expanded')).toHaveTextContent('false');
  });
});

describe('debounced localStorage persistence', () => {
  it('persists preferences 500ms after a change (not before)', () => {
    renderWithProvider();
    act(() => {
      jest.advanceTimersByTime(600); // flush initial mount save
    });
    localStorage.removeItem(STORAGE_KEY);

    fireEvent.click(screen.getByText('toggle-sidebar'));
    act(() => {
      jest.advanceTimersByTime(400);
    });
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();

    act(() => {
      jest.advanceTimersByTime(150);
    });
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!);
    expect(saved.sidebarVisible).toBe(false);
    expect(saved.inlineDocuments).toBe(true);
  });

  it('debounces rapid changes into a single final save', () => {
    renderWithProvider();
    const setItemSpy = jest.spyOn(Storage.prototype, 'setItem');

    fireEvent.click(screen.getByText('docs-off'));
    act(() => {
      jest.advanceTimersByTime(200);
    });
    fireEvent.click(screen.getByText('citations-off'));
    act(() => {
      jest.advanceTimersByTime(200);
    });
    fireEvent.click(screen.getByText('toggle-sidebar'));
    act(() => {
      jest.advanceTimersByTime(500);
    });

    const calls = setItemSpy.mock.calls.filter(([k]) => k === STORAGE_KEY);
    expect(calls).toHaveLength(1);
    const saved = JSON.parse(calls[0][1] as string);
    expect(saved).toMatchObject({
      inlineDocuments: false,
      inlineCitations: false,
      sidebarVisible: false,
    });
  });

  it('survives localStorage.setItem throwing (logs, does not crash)', () => {
    const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    renderWithProvider();
    jest
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(() => {
        throw new Error('quota exceeded');
      });
    fireEvent.click(screen.getByText('toggle-sidebar'));
    act(() => {
      jest.advanceTimersByTime(600);
    });
    expect(errSpy).toHaveBeenCalled();
    // App state remained functional despite the save failure
    expect(screen.getByTestId('sidebarVisible')).toHaveTextContent('false');
  });
});

describe('useRenderingPreferences outside a provider', () => {
  it('returns defaults with no-op actions', () => {
    function Bare() {
      const prefs = useRenderingPreferences();
      return (
        <div>
          <div data-testid="bare-sidebar">{String(prefs.sidebarVisible)}</div>
          <div data-testid="bare-key">
            {`[${prefs.getEventKey(makeEvent())}]`}
          </div>
          <div data-testid="bare-expanded">
            {String(prefs.isEventExpanded(makeEvent()))}
          </div>
          <button onClick={() => prefs.toggleSidebar()}>bare-toggle</button>
        </div>
      );
    }
    render(<Bare />);
    expect(screen.getByTestId('bare-sidebar')).toHaveTextContent('true');
    expect(screen.getByTestId('bare-key')).toHaveTextContent('[]');
    expect(screen.getByTestId('bare-expanded')).toHaveTextContent('false');
    // no-op action does not throw or change anything
    fireEvent.click(screen.getByText('bare-toggle'));
    expect(screen.getByTestId('bare-sidebar')).toHaveTextContent('true');
  });
});
