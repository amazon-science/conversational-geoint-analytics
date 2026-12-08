/**
 * Contract for components/ui/use-toast.ts — toast state manager
 * (react-hot-toast style) with a module-level store shared by all hook
 * consumers:
 *
 * - reducer(state, action) is a pure-ish reducer:
 *   - ADD_TOAST prepends the toast and caps the list at 5 (oldest dropped).
 *   - UPDATE_TOAST shallow-merges the patch into the toast with matching id,
 *     leaving other toasts untouched.
 *   - DISMISS_TOAST marks the matching toast (or ALL toasts when no id is
 *     given) as open:false and schedules their removal.
 *   - REMOVE_TOAST removes the matching toast, or ALL toasts when no id.
 * - toast(props) generates a unique id, adds an open toast, and returns
 *   { id, dismiss, update }: dismiss() closes that toast; update(props)
 *   patches it in place.
 * - The added toast's onOpenChange(false) dismisses it (Radix close/swipe
 *   integration); onOpenChange(true) is a no-op.
 * - useToast() exposes the shared { toasts } state plus toast and
 *   dismiss(toastId?). State is shared across hook instances and updates
 *   propagate to all mounted consumers.
 * - Dismissed toasts stay in the list (open:false) for 5000 ms, then are
 *   removed. Dismissing the same toast twice does not double-schedule.
 */

import { act, renderHook } from '@testing-library/react';

import { reducer, toast, useToast } from '@/components/ui/use-toast';

type State = Parameters<typeof reducer>[0];
type ToastItem = State['toasts'][number];

const makeToast = (id: string, extra: Partial<ToastItem> = {}): ToastItem => ({
  id,
  title: `title-${id}`,
  open: true,
  ...extra,
});

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  // Drain the shared module store so tests stay independent: dismiss all
  // toasts, then let the removal timers fire.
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
    const state: State = { toasts: [makeToast('r1')] };

    const next = reducer(state, { type: 'ADD_TOAST', toast: makeToast('r2') });

    expect(next.toasts.map((t) => t.id)).toEqual(['r2', 'r1']);
    // original state is not mutated
    expect(state.toasts).toHaveLength(1);
  });

  it('ADD_TOAST caps the list at 5, dropping the oldest', () => {
    let state: State = { toasts: [] };
    for (let i = 1; i <= 6; i++) {
      state = reducer(state, { type: 'ADD_TOAST', toast: makeToast(`r${i}`) });
    }

    expect(state.toasts).toHaveLength(5);
    expect(state.toasts.map((t) => t.id)).toEqual([
      'r6',
      'r5',
      'r4',
      'r3',
      'r2',
    ]);
  });

  it('UPDATE_TOAST merges the patch only into the matching toast', () => {
    const state: State = { toasts: [makeToast('ra'), makeToast('rb')] };

    const next = reducer(state, {
      type: 'UPDATE_TOAST',
      toast: { id: 'rb', title: 'patched' },
    });

    expect(next.toasts.find((t) => t.id === 'rb')).toMatchObject({
      title: 'patched',
      open: true, // pre-existing fields survive the merge
    });
    expect(next.toasts.find((t) => t.id === 'ra')?.title).toBe('title-ra');
  });

  it('DISMISS_TOAST with an id closes only that toast', () => {
    const state: State = { toasts: [makeToast('rc'), makeToast('rd')] };

    const next = reducer(state, { type: 'DISMISS_TOAST', toastId: 'rc' });

    expect(next.toasts.find((t) => t.id === 'rc')?.open).toBe(false);
    expect(next.toasts.find((t) => t.id === 'rd')?.open).toBe(true);
  });

  it('DISMISS_TOAST without an id closes every toast', () => {
    const state: State = { toasts: [makeToast('re'), makeToast('rf')] };

    const next = reducer(state, { type: 'DISMISS_TOAST' });

    expect(next.toasts.every((t) => t.open === false)).toBe(true);
    expect(next.toasts).toHaveLength(2);
  });

  it('REMOVE_TOAST removes the matching toast only', () => {
    const state: State = { toasts: [makeToast('rg'), makeToast('rh')] };

    const next = reducer(state, { type: 'REMOVE_TOAST', toastId: 'rg' });

    expect(next.toasts.map((t) => t.id)).toEqual(['rh']);
  });

  it('REMOVE_TOAST without an id clears the list', () => {
    const state: State = { toasts: [makeToast('ri'), makeToast('rj')] };

    const next = reducer(state, { type: 'REMOVE_TOAST' });

    expect(next.toasts).toEqual([]);
  });
});

describe('toast() + useToast()', () => {
  it('adds an open toast visible through the hook and returns handles', () => {
    const { result } = renderHook(() => useToast());

    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'Hello' });
    });

    expect(handle.id).toEqual(expect.any(String));
    expect(result.current.toasts).toHaveLength(1);
    expect(result.current.toasts[0]).toMatchObject({
      id: handle.id,
      title: 'Hello',
      open: true,
    });
  });

  it('assigns distinct ids to successive toasts and prepends newest first', () => {
    const { result } = renderHook(() => useToast());

    let a!: ReturnType<typeof toast>;
    let b!: ReturnType<typeof toast>;
    act(() => {
      a = result.current.toast({ title: 'first' });
      b = result.current.toast({ title: 'second' });
    });

    expect(a.id).not.toBe(b.id);
    expect(result.current.toasts.map((t) => t.id)).toEqual([b.id, a.id]);
  });

  it('shares state across independent hook instances', () => {
    const first = renderHook(() => useToast());
    act(() => {
      first.result.current.toast({ title: 'shared' });
    });

    const second = renderHook(() => useToast());
    expect(second.result.current.toasts).toHaveLength(1);
    expect(second.result.current.toasts[0].title).toBe('shared');

    // updates propagate to both consumers
    act(() => {
      second.result.current.dismiss();
    });
    expect(first.result.current.toasts[0].open).toBe(false);
  });

  it('caps live toasts at 5', () => {
    const { result } = renderHook(() => useToast());

    act(() => {
      for (let i = 1; i <= 6; i++) {
        result.current.toast({ title: `t${i}` });
      }
    });

    expect(result.current.toasts).toHaveLength(5);
    expect(result.current.toasts[0].title).toBe('t6');
    expect(
      result.current.toasts.find((t) => t.title === 't1'),
    ).toBeUndefined();
  });

  it('update() patches the toast in place', () => {
    const { result } = renderHook(() => useToast());

    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'before' });
    });
    act(() => {
      handle.update({
        id: handle.id,
        title: 'after',
        description: 'now with detail',
      } as never);
    });

    expect(result.current.toasts[0]).toMatchObject({
      id: handle.id,
      title: 'after',
      description: 'now with detail',
      open: true,
    });
  });

  it('handle.dismiss() closes the toast, which is removed after 5000ms', () => {
    const { result } = renderHook(() => useToast());

    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'ephemeral' });
    });
    act(() => {
      handle.dismiss();
    });

    expect(result.current.toasts[0].open).toBe(false);

    // Not removed one tick before the delay elapses...
    act(() => {
      jest.advanceTimersByTime(4999);
    });
    expect(result.current.toasts).toHaveLength(1);

    // ...removed once it does.
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(result.current.toasts).toHaveLength(0);
  });

  it('dismissing the same toast twice does not reset the removal timer', () => {
    const { result } = renderHook(() => useToast());

    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = result.current.toast({ title: 'double-dismiss' });
    });
    act(() => {
      handle.dismiss();
    });
    const timersAfterFirstDismiss = jest.getTimerCount();
    act(() => {
      jest.advanceTimersByTime(3000);
      handle.dismiss(); // must not re-queue a fresh 5000ms timer
    });
    // the second dismiss must not schedule an additional removal timer
    expect(jest.getTimerCount()).toBe(timersAfterFirstDismiss);
    act(() => {
      jest.advanceTimersByTime(2000); // original timer elapses here
    });

    expect(result.current.toasts).toHaveLength(0);
  });

  it('hook dismiss() without an id closes all toasts and removes them after the delay', () => {
    const { result } = renderHook(() => useToast());

    act(() => {
      result.current.toast({ title: 'one' });
      result.current.toast({ title: 'two' });
    });
    act(() => {
      result.current.dismiss();
    });

    expect(result.current.toasts.map((t) => t.open)).toEqual([false, false]);

    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(result.current.toasts).toHaveLength(0);
  });

  it('hook dismiss(id) closes only the matching toast', () => {
    const { result } = renderHook(() => useToast());

    let a!: ReturnType<typeof toast>;
    act(() => {
      a = result.current.toast({ title: 'keep' });
      result.current.toast({ title: 'other' });
    });
    act(() => {
      result.current.dismiss(a.id);
    });

    expect(result.current.toasts.find((t) => t.id === a.id)?.open).toBe(false);
    expect(result.current.toasts.find((t) => t.id !== a.id)?.open).toBe(true);
  });

  it("wires onOpenChange so Radix closing the toast dismisses it, and 'open' is a no-op", () => {
    const { result } = renderHook(() => useToast());

    act(() => {
      result.current.toast({ title: 'radix-managed' });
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

  it('stops notifying unmounted consumers but keeps others updated', () => {
    const first = renderHook(() => useToast());
    const second = renderHook(() => useToast());

    first.unmount();

    act(() => {
      second.result.current.toast({ title: 'after unmount' });
    });

    expect(second.result.current.toasts[0].title).toBe('after unmount');
  });

  it('module-level toast() works without any mounted hook', () => {
    let handle!: ReturnType<typeof toast>;
    act(() => {
      handle = toast({ title: 'standalone' });
    });

    const { result } = renderHook(() => useToast());
    expect(result.current.toasts[0]).toMatchObject({
      id: handle.id,
      title: 'standalone',
    });
  });
});
