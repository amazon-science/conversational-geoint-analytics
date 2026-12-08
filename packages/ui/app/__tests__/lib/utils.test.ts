/**
 * Contract under test — lib/utils.ts:
 *
 * cn(...inputs)
 *   - Combines class values like clsx: strings, conditional expressions,
 *     arrays and object maps; falsy entries are dropped.
 *   - Resolves Tailwind utility conflicts like tailwind-merge: when two
 *     classes target the same utility slot, the LAST one wins; unrelated
 *     classes are all preserved.
 *
 * throttle(func, limit)
 *   - Returns a void wrapper around func.
 *   - Leading edge: a call outside a throttle window invokes func
 *     synchronously with the given args (and preserves `this`).
 *   - Calls made while a window is open do NOT invoke func immediately;
 *     they are coalesced.
 *   - Trailing edge: when the window closes (after `limit` ms), func is
 *     invoked once more with the LATEST args seen during the window.
 *   - After the window closes, the next call is again a leading-edge
 *     (synchronous) invocation.
 *   - The trailing invocation never fires before `limit` ms have elapsed.
 */
import { cn, throttle } from '@/lib/utils';

describe('cn', () => {
  it('joins plain class strings', () => {
    expect(cn('foo', 'bar')).toBe('foo bar');
  });

  it('drops falsy conditional values', () => {
    const isActive = false;
    expect(cn('base', isActive && 'active', null, undefined, '')).toBe('base');
  });

  it('keeps truthy conditional values, arrays and object maps', () => {
    expect(cn('base', ['extra', { on: true, off: false }])).toBe(
      'base extra on',
    );
  });

  it('lets the last conflicting Tailwind class win', () => {
    expect(cn('px-2 py-1', 'px-4')).toBe('py-1 px-4');
  });

  it('merges conflicts across shorthand/longhand utilities', () => {
    // p-4 sets all paddings; a later px-8 overrides only the x axis
    expect(cn('p-4', 'px-8')).toBe('p-4 px-8');
    // a later p-2 supersedes the earlier px-8 entirely
    expect(cn('px-8', 'p-2')).toBe('p-2');
  });

  it('preserves unrelated classes when resolving conflicts', () => {
    expect(cn('text-sm font-bold', 'text-lg')).toBe('font-bold text-lg');
  });

  it('returns an empty string for no inputs', () => {
    expect(cn()).toBe('');
  });
});

describe('throttle', () => {
  beforeEach(() => {
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it('invokes the function synchronously on the leading edge with its args', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 100);

    throttled('a', 1);

    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0]).toEqual(['a', 1]);
  });

  it('suppresses immediate invocation for calls inside the window', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 100);

    throttled('first');
    throttled('second');
    throttled('third');

    // Only the leading call has run so far
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0]).toEqual(['first']);
  });

  it('fires a trailing invocation with the latest args when the window closes', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 100);

    throttled('first');
    throttled('second');
    throttled('third');

    jest.advanceTimersByTime(100);

    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1]).toEqual(['third']);
  });

  it('does not fire the trailing invocation before the limit elapses', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 100);

    throttled('first');
    throttled('second');

    jest.advanceTimersByTime(99);
    expect(spy).toHaveBeenCalledTimes(1);

    jest.advanceTimersByTime(1);
    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1]).toEqual(['second']);
  });

  it('re-opens for a leading-edge call after the window closes', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 100);

    throttled('first');
    throttled('second');
    jest.advanceTimersByTime(100); // trailing 'second' fires, window closes

    throttled('fourth');

    // 'fourth' is a fresh leading-edge call — synchronous
    expect(spy).toHaveBeenCalledTimes(3);
    expect(spy.mock.calls[2]).toEqual(['fourth']);
  });

  it('coalesces many rapid calls into leading + one trailing per window', () => {
    const spy = jest.fn();
    const throttled = throttle(spy, 50);

    for (let i = 0; i < 10; i++) {
      throttled(i);
    }
    jest.advanceTimersByTime(50);

    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[0]).toEqual([0]);
    expect(spy.mock.calls[1]).toEqual([9]);
  });

  it('preserves the `this` binding of the call site', () => {
    const seen: unknown[] = [];
    function record(this: unknown) {
      seen.push(this);
    }
    const obj = {
      value: 42,
      method: throttle(record, 100),
    };

    obj.method();

    expect(seen).toHaveLength(1);
    expect(seen[0]).toBe(obj);
  });

  it('returns undefined from the wrapper (fire-and-forget)', () => {
    const throttled = throttle(() => 'result', 100);
    expect(throttled()).toBeUndefined();
  });
});
