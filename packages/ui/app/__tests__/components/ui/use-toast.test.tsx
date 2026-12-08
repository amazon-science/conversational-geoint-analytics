/*
 * Observable contract of @/components/ui/use-toast (derived from its exports
 * and call sites: toaster.tsx renders `toasts` from useToast(); chat-input
 * calls toast({ title, description })):
 *
 * - `toast(props)` registers a new toast (open: true) visible to every
 *   mounted `useToast()` consumer, and returns { id, dismiss, update }.
 *   Each call yields a distinct id.
 * - New toasts appear FIRST in `toasts` (most-recent-first ordering) and the
 *   list is capped at 5 entries — adding a 6th evicts the oldest.
 * - `update(props)` mutates only the matching toast; other toasts unchanged.
 * - `dismiss()` (from the return value, or useToast().dismiss(id)) marks the
 *   toast closed (open: false) but keeps it in the list until a 5000 ms
 *   removal delay elapses, after which it is removed from state entirely.
 * - `useToast().dismiss()` with no id closes ALL toasts, and all are removed
 *   after the delay.
 * - Each toast's `onOpenChange(false)` (wired for Radix close/swipe) dismisses
 *   that toast; `onOpenChange(true)` does NOT dismiss it.
 * - State lives in an external store: multiple useToast() hooks observe the
 *   same list, and updates from one propagate to the other. Unmounted hooks
 *   stop receiving updates without breaking remaining subscribers.
 * - `reducer(state, action)` is a pure exported reducer implementing
 *   ADD_TOAST / UPDATE_TOAST / DISMISS_TOAST / REMOVE_TOAST as above.
 */

import { act, renderHook } from '@testing-library/react';

import { reducer, toast, useToast } from '@/components/ui/use-toast';

type ToasterToast = ReturnType<typeof useToast>['toasts'][number];

const makeToast = (id: string, extra: Partial<ToasterToast> = {}) =>
  ({ id, title: `title-${id}`, open: true, ...extra }) as ToasterToast;

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  // Drain the shared module-level store so tests stay independent:
  // dismiss everything, then let the removal timers fire.
  const { result, unmount } = renderHook(() => useToast());
  act(() => {
    result.current.dismiss();
    jest.runAllTimers();
  });
  unmount();
  jest.useRealTimers();
});

describe('reducer', () => {
  it('ADD_TOAST prepends the new toast', () => {
    const state = { toasts: [makeToast('a')] };
    const next = reducer(state, { type: 'ADD_TOAST', toast: makeToast('b') });
    expect(next.toasts.map((t) => t.id)).toEqual(['b', 'a']);
  });

  it('ADD_TOAST caps the list at 5, evicting the oldest', () => {
    let state = { toasts: [] as ToasterToast[] };
    for (const id of ['1', '2', '3', '4', '5', '6']) {
      state = reducer(state, { type: 'ADD_TOAST', toast: makeToast(id) });
    }
    expect(state.toasts).toHaveLength(5);
    expect(state.toasts.map((t) => t.id)).toEqual(['6', '5', '4', '3', '2']);
  });

  it('UPDATE_TOAST merges props into only the matching toast', () => {
    const state = { toasts: [makeToast('a'), makeToast('b')] };
    const next = reducer(state, {
      type: 'UPDATE_TOAST',
      toast: { id: 'b', title: 'updated' },
    });
    expect(next.toasts.find((t) => t.id === 'b')?.title).toBe('updated');
    expect(next.toasts.find((t) => t.id === 'a')?.title).toBe('title-a');
  });

  it('DISMISS_TOAST with an id closes only that toast', () => {
    const state = { toasts: [makeToast('rd-a'), makeToast('rd-b')] };
    const next = reducer(state, { type: 'DISMISS_TOAST', toastId: 'rd-a' });
    expect(next.toasts.find((t) => t.id === 'rd-a')?.open).toBe(false);
    expect(next.toasts.find((t) => t.id === 'rd-b')?.open).toBe(true);
  });

  it('DISMISS_TOAST without an id closes every toast', () => {
    const state = { toasts: [makeToast('rd-c'), makeToast('rd-d')] };
    const next = reducer(state, { type: 'DISMISS_TOAST' });
    expect(next.toasts.every((t) => t.open === false)).toBe(true);
    expect(next.toasts).toHaveLength(2); // still present until removal
  });

  it('REMOVE_TOAST with an id removes only that toast', () => {
    const state = { toasts: [makeToast('a'), makeToast('b')] };
    const next = reducer(state, { type: 'REMOVE_TOAST', toastId: 'a' });
    expect(next.toasts.map((t) => t.id)).toEqual(['b']);
  });

  it('REMOVE_TOAST without an id clears the list', () => {
    const state = { toasts: [makeToast('a'), makeToast('b')] };
    const next = reducer(state, { type: 'REMOVE_TOAST' });
    expect(next.toasts).toEqual([]);
  });
});

describe('toast() + useToast()', () => {
  it('adds an open toast visible to the hook and returns a unique id', () => {
    const { result } = renderHook(() => useToast());

    let first!: ReturnType<typeof toast>;
    let second!: ReturnType<typeof toast>;
    act(() => {
      first = result.current.toast({ title: 'hello' });
      second = result.current.toast({ title: 'world' });
    });

    expect(first.id).not.toBe(second.id);
    expect(result.current.toasts.map((t) => t.title)).toEqual([
      'world',
      'hello',
    ]);
    expect(result.current.toasts.every((t) => t.open)).toBe(true);
  });

  it('enforces the 5-toast limit through the public API', () => {
    const { result } = renderHook(() => useToast());
    act(() => {
      for (let i = 1; i <= 6; i++) {
        result.current.toast({ title: `t${i}` });
      }
    });
    expect(result.current.toasts).toHaveLength(5);
    expect(result.current.toasts[0].title).toBe('t6');
    expect(
      result.current.toasts.some((t) => t.title === 't1'),
    ).toBe(false);
  });

  it('update() changes only the targeted toast', () => {
    const { result } = renderHook(() => useToast());
    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'before' });
      result.current.toast({ title: 'other' });
    });
    act(() => {
      handle.update({ id: handle.id, title: 'after' } as never);
    });
    expect(
      result.current.toasts.find((t) => t.id === handle.id)?.title,
    ).toBe('after');
    expect(
      result.current.toasts.find((t) => t.id !== handle.id)?.title,
    ).toBe('other');
  });

  it('dismiss() closes the toast, which is only removed after the 5s delay', () => {
    const { result } = renderHook(() => useToast());
    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'bye' });
    });

    act(() => {
      handle.dismiss();
    });
    expect(result.current.toasts).toHaveLength(1);
    expect(result.current.toasts[0].open).toBe(false);

    // Just before the removal delay: still in state.
    act(() => {
      jest.advanceTimersByTime(4999);
    });
    expect(result.current.toasts).toHaveLength(1);

    // At the delay boundary: removed.
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(result.current.toasts).toHaveLength(0);
  });

  it('useToast().dismiss() with no id closes and later removes all toasts', () => {
    const { result } = renderHook(() => useToast());
    act(() => {
      result.current.toast({ title: 'a' });
      result.current.toast({ title: 'b' });
    });

    act(() => {
      result.current.dismiss();
    });
    expect(result.current.toasts).toHaveLength(2);
    expect(result.current.toasts.every((t) => t.open === false)).toBe(true);

    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(result.current.toasts).toHaveLength(0);
  });

  it('useToast().dismiss(id) closes only the targeted toast', () => {
    const { result } = renderHook(() => useToast());
    let target!: ReturnType<typeof toast>;
    act(() => {
      target = result.current.toast({ title: 'target' });
      result.current.toast({ title: 'keep' });
    });

    act(() => {
      result.current.dismiss(target.id);
    });
    const closed = result.current.toasts.find((t) => t.id === target.id);
    const kept = result.current.toasts.find((t) => t.id !== target.id);
    expect(closed?.open).toBe(false);
    expect(kept?.open).toBe(true);
  });

  it('onOpenChange(false) dismisses the toast; onOpenChange(true) does not', () => {
    const { result } = renderHook(() => useToast());
    act(() => {
      result.current.toast({ title: 'radix-controlled' });
    });
    const added = result.current.toasts[0];

    act(() => {
      added.onOpenChange?.(true);
    });
    expect(result.current.toasts[0].open).toBe(true);

    act(() => {
      added.onOpenChange?.(false);
    });
    expect(result.current.toasts[0].open).toBe(false);
  });

  it('shares state across multiple hook instances and survives unmounts', () => {
    const a = renderHook(() => useToast());
    const b = renderHook(() => useToast());

    act(() => {
      a.result.current.toast({ title: 'shared' });
    });
    expect(b.result.current.toasts.map((t) => t.title)).toEqual(['shared']);

    // Unmounting one subscriber must not break the other.
    a.unmount();
    act(() => {
      b.result.current.toast({ title: 'still-works' });
    });
    expect(b.result.current.toasts.map((t) => t.title)).toEqual([
      'still-works',
      'shared',
    ]);
  });
});
