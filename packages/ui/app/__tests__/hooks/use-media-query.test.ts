/**
 * Contract for useMediaQuery(query: string): boolean
 *
 * - Returns the current match state of `query` against the viewport,
 *   i.e. window.matchMedia(query).matches at render time.
 * - Subscribes to 'change' events on the MediaQueryList: when the media
 *   match state changes, the hook re-renders and returns the new value.
 * - When the query string changes, the hook reports the match state of the
 *   NEW query (and no longer reacts to the old one).
 * - On unmount, the change listener is removed (no leaks, no updates after
 *   unmount).
 */
import { renderHook, act } from '@testing-library/react';
import { useMediaQuery } from '@/hooks/use-media-query';

type Listener = () => void;

class FakeMediaQueryList {
  matches = false;
  listeners = new Set<Listener>();

  constructor(public media: string) {}

  addEventListener(type: string, cb: Listener) {
    if (type === 'change') this.listeners.add(cb);
  }

  removeEventListener(type: string, cb: Listener) {
    if (type === 'change') this.listeners.delete(cb);
  }

  setMatches(value: boolean) {
    this.matches = value;
    this.listeners.forEach((cb) => cb());
  }
}

const registry = new Map<string, FakeMediaQueryList>();

function getMql(query: string): FakeMediaQueryList {
  let mql = registry.get(query);
  if (!mql) {
    mql = new FakeMediaQueryList(query);
    registry.set(query, mql);
  }
  return mql;
}

beforeEach(() => {
  registry.clear();
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string) => getMql(query),
  });
});

describe('useMediaQuery', () => {
  it('returns false when the query does not match', () => {
    getMql('(min-width: 768px)').matches = false;
    const { result } = renderHook(() => useMediaQuery('(min-width: 768px)'));
    expect(result.current).toBe(false);
  });

  it('returns true when the query matches', () => {
    getMql('(min-width: 768px)').matches = true;
    const { result } = renderHook(() => useMediaQuery('(min-width: 768px)'));
    expect(result.current).toBe(true);
  });

  it('updates when the media match state changes', () => {
    const mql = getMql('(prefers-color-scheme: dark)');
    mql.matches = false;
    const { result } = renderHook(() =>
      useMediaQuery('(prefers-color-scheme: dark)'),
    );
    expect(result.current).toBe(false);

    act(() => {
      mql.setMatches(true);
    });
    expect(result.current).toBe(true);

    act(() => {
      mql.setMatches(false);
    });
    expect(result.current).toBe(false);
  });

  it('tracks a new query when the query prop changes', () => {
    getMql('(min-width: 768px)').matches = false;
    getMql('(min-width: 1024px)').matches = true;

    const { result, rerender } = renderHook(
      ({ query }) => useMediaQuery(query),
      { initialProps: { query: '(min-width: 768px)' } },
    );
    expect(result.current).toBe(false);

    rerender({ query: '(min-width: 1024px)' });
    expect(result.current).toBe(true);

    // Reacts to changes on the new query...
    act(() => {
      getMql('(min-width: 1024px)').setMatches(false);
    });
    expect(result.current).toBe(false);
  });

  it('stops listening to the old query after the query prop changes', () => {
    const oldMql = getMql('(min-width: 768px)');
    oldMql.matches = false;
    getMql('(min-width: 1024px)').matches = true;

    const { result, rerender } = renderHook(
      ({ query }) => useMediaQuery(query),
      { initialProps: { query: '(min-width: 768px)' } },
    );
    rerender({ query: '(min-width: 1024px)' });
    expect(oldMql.listeners.size).toBe(0);

    // Changing the old query has no effect on the returned value.
    act(() => {
      oldMql.setMatches(true);
    });
    expect(result.current).toBe(true); // still reflects the new query
  });

  it('removes the change listener on unmount', () => {
    const mql = getMql('(min-width: 768px)');
    const { unmount } = renderHook(() => useMediaQuery('(min-width: 768px)'));
    expect(mql.listeners.size).toBeGreaterThan(0);

    unmount();
    expect(mql.listeners.size).toBe(0);
  });
});
