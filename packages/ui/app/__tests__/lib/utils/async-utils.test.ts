/**
 * Contract under test (lib/utils/async-utils.ts):
 *
 * - runOffMainThread(task): returns a Promise that resolves with the task's
 *   resolved value / rejects with its rejection, and does NOT invoke the task
 *   synchronously (it yields via setTimeout(0) first).
 *
 * - runDuringIdleTime(task, timeout?): returns a Promise resolving to task()'s
 *   return value. Schedules via window.requestIdleCallback (passing the given
 *   timeout, default 1000) when available; otherwise falls back to setTimeout.
 *
 * - processInChunks(items, processItem, chunkSize?): maps processItem over all
 *   items preserving order, processing in chunks of chunkSize (default 10) and
 *   yielding to the event loop between chunks (but not after the last chunk).
 *
 * - debounce(fn, wait): returns a function that invokes fn once with the LAST
 *   call's args, only after `wait` ms have elapsed since the most recent call;
 *   intermediate calls reset the timer. After firing, a new call schedules again.
 *
 * - throttle(fn, limit): returns a function that invokes fn immediately on the
 *   first call, then suppresses subsequent calls until `limit` ms have passed
 *   since the last accepted call.
 *
 * - throttleLatest(fn, limit): like throttle, but never drops the last call:
 *   the first call runs at once, later calls run at most once per `limit` ms
 *   with the latest args, and a lone call is not run again when its period ends.
 *
 * - memoize(fn, keyGenerator?, cacheKey?): returns a function that caches
 *   results by key (default: JSON.stringify(args)); repeat calls with the same
 *   key do not re-invoke fn and return the cached value. Distinct cacheKeys
 *   isolate caches; the same cacheKey shares one.
 *
 * - deferEventHandler(handler?): with no handler returns a no-op. Otherwise
 *   returns a wrapper that asynchronously invokes handler with a lightweight
 *   event copy preserving key fields (KeyboardEvent: key/code/modifiers/target
 *   value+selection; MouseEvent: clientX/clientY/target.id; submit and generic
 *   events: type + inert preventDefault/stopPropagation). Errors thrown by the
 *   handler are caught and logged, never propagated.
 */

import {
  runOffMainThread,
  runDuringIdleTime,
  processInChunks,
  debounce,
  throttle,
  throttleLatest,
  memoize,
  deferEventHandler,
} from '@/lib/utils/async-utils';

describe('runOffMainThread', () => {
  it('resolves with the task result and does not run the task synchronously', async () => {
    let started = false;
    const promise = runOffMainThread(async () => {
      started = true;
      return 42;
    });
    // The task must not have started before we yield.
    expect(started).toBe(false);
    await expect(promise).resolves.toBe(42);
    expect(started).toBe(true);
  });

  it('rejects when the task rejects', async () => {
    const boom = new Error('boom');
    await expect(runOffMainThread(() => Promise.reject(boom))).rejects.toBe(
      boom,
    );
  });
});

describe('runDuringIdleTime', () => {
  const originalRIC = (window as any).requestIdleCallback;

  afterEach(() => {
    if (originalRIC === undefined) {
      delete (window as any).requestIdleCallback;
    } else {
      (window as any).requestIdleCallback = originalRIC;
    }
  });

  it('uses requestIdleCallback when available, passing the timeout option', async () => {
    const ricCalls: Array<{ timeout?: number }> = [];
    (window as any).requestIdleCallback = (
      cb: () => void,
      opts: { timeout?: number },
    ) => {
      ricCalls.push(opts);
      cb();
      return 1;
    };

    const result = await runDuringIdleTime(() => 'idle-result', 250);
    expect(result).toBe('idle-result');
    expect(ricCalls).toEqual([{ timeout: 250 }]);
  });

  it('defaults the idle timeout to 1000ms', async () => {
    const ricCalls: Array<{ timeout?: number }> = [];
    (window as any).requestIdleCallback = (
      cb: () => void,
      opts: { timeout?: number },
    ) => {
      ricCalls.push(opts);
      cb();
      return 1;
    };

    await runDuringIdleTime(() => 'x');
    expect(ricCalls).toEqual([{ timeout: 1000 }]);
  });

  it('falls back to setTimeout when requestIdleCallback is unavailable', async () => {
    delete (window as any).requestIdleCallback;
    const result = await runDuringIdleTime(() => 7);
    expect(result).toBe(7);
  });
});

describe('processInChunks', () => {
  it('returns an empty array for empty input', async () => {
    await expect(processInChunks([], (x: number) => x * 2)).resolves.toEqual(
      [],
    );
  });

  it('processes every item in order with the default chunk size', async () => {
    const items = Array.from({ length: 25 }, (_, i) => i);
    const results = await processInChunks(items, (n) => n * 2);
    expect(results).toEqual(items.map((n) => n * 2));
  });

  it('respects a custom chunk size and yields between chunks but not after the last', async () => {
    const items = [1, 2, 3, 4, 5];
    const processed: number[] = [];
    let firstChunkSyncCount = 0;

    const promise = processInChunks(
      items,
      (n) => {
        processed.push(n);
        return n;
      },
      2,
    );
    // First chunk is processed synchronously before the first yield.
    firstChunkSyncCount = processed.length;
    const results = await promise;

    expect(firstChunkSyncCount).toBe(2);
    expect(processed).toEqual([1, 2, 3, 4, 5]);
    expect(results).toEqual([1, 2, 3, 4, 5]);
  });

  it('yields exactly between chunks and never after the final chunk', async () => {
    jest.useFakeTimers();
    try {
      // Single chunk: no yield may be scheduled at all.
      const single = processInChunks([1, 2, 3], (n) => n * 2, 3);
      expect(jest.getTimerCount()).toBe(0);
      await expect(single).resolves.toEqual([2, 4, 6]);

      // Two chunks: exactly one yield (between them), none after the last.
      const multi = processInChunks([1, 2, 3, 4], (n) => n * 2, 2);
      expect(jest.getTimerCount()).toBe(1);
      jest.runAllTimers();
      // If a trailing yield were scheduled after the last chunk, this await
      // would hang under fake timers and the test would time out.
      await expect(multi).resolves.toEqual([2, 4, 6, 8]);
      expect(jest.getTimerCount()).toBe(0);
    } finally {
      jest.useRealTimers();
    }
  });

  it('handles chunk size larger than the array (single synchronous chunk)', async () => {
    const processed: string[] = [];
    const promise = processInChunks(
      ['a', 'b'],
      (s) => {
        processed.push(s);
        return s.toUpperCase();
      },
      10,
    );
    // Whole array fits in one chunk, so processing completes synchronously.
    expect(processed).toEqual(['a', 'b']);
    await expect(promise).resolves.toEqual(['A', 'B']);
  });
});

describe('debounce', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('invokes only once with the last args after the wait elapses', () => {
    const calls: number[][] = [];
    const debounced = debounce((...args: number[]) => calls.push(args), 100);

    debounced(1);
    debounced(2);
    debounced(3);
    expect(calls).toEqual([]);

    jest.advanceTimersByTime(99);
    expect(calls).toEqual([]);

    jest.advanceTimersByTime(1);
    expect(calls).toEqual([[3]]);
  });

  it('resets the timer on each call', () => {
    const calls: string[] = [];
    const debounced = debounce((s: string) => calls.push(s), 100);

    debounced('a');
    jest.advanceTimersByTime(60);
    debounced('b');
    jest.advanceTimersByTime(60);
    // 120ms since first call but only 60ms since last — must not have fired.
    expect(calls).toEqual([]);

    jest.advanceTimersByTime(40);
    expect(calls).toEqual(['b']);
  });

  it('can fire again after a previous invocation completed', () => {
    const calls: string[] = [];
    const debounced = debounce((s: string) => calls.push(s), 50);

    debounced('first');
    jest.advanceTimersByTime(50);
    debounced('second');
    jest.advanceTimersByTime(50);

    expect(calls).toEqual(['first', 'second']);
  });
});

describe('throttle', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('invokes immediately on the first call, then suppresses until the limit passes', () => {
    const calls: number[] = [];
    const throttled = throttle((n: number) => calls.push(n), 100);

    throttled(1);
    expect(calls).toEqual([1]);

    throttled(2);
    throttled(3);
    expect(calls).toEqual([1]);

    jest.advanceTimersByTime(100);
    throttled(4);
    expect(calls).toEqual([1, 4]);
  });

  it('does not fire a call made just before the limit boundary', () => {
    const calls: number[] = [];
    const throttled = throttle((n: number) => calls.push(n), 100);

    throttled(1);
    jest.advanceTimersByTime(99);
    throttled(2);
    expect(calls).toEqual([1]);
  });
});

describe('throttleLatest', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('runs the first call at once', () => {
    const calls: number[] = [];
    const throttled = throttleLatest((n: number) => calls.push(n), 100);

    throttled(1);
    expect(calls).toEqual([1]);
  });

  it('collapses calls within the period to the latest, run when it ends', () => {
    const calls: number[] = [];
    const throttled = throttleLatest((n: number) => calls.push(n), 100);

    throttled(1);
    jest.advanceTimersByTime(10);
    throttled(2);
    throttled(3);
    expect(calls).toEqual([1]);

    jest.advanceTimersByTime(89);
    expect(calls).toEqual([1]);

    jest.advanceTimersByTime(1);
    expect(calls).toEqual([1, 3]);
  });

  it('does not run a single call a second time when the period ends', () => {
    const calls: number[] = [];
    const throttled = throttleLatest((n: number) => calls.push(n), 100);

    throttled(1);
    jest.advanceTimersByTime(500);
    expect(calls).toEqual([1]);
  });

  it('runs at most once per period under a steady stream of calls', () => {
    const start = Date.now();
    const calls: number[] = [];
    const runAt: number[] = [];
    const throttled = throttleLatest((n: number) => {
      calls.push(n);
      runAt.push(Date.now() - start);
    }, 100);

    for (let t = 0; t < 500; t += 50) {
      throttled(t);
      jest.advanceTimersByTime(50);
    }
    // One run per 100 ms, each with the latest call made before it.
    expect(runAt).toEqual([0, 100, 200, 300, 400, 500]);
    expect(calls).toEqual([0, 50, 150, 250, 350, 450]);
  });
});

describe('memoize', () => {
  it('caches results by argument key and does not recompute', () => {
    let computeCount = 0;
    const square = memoize(
      (n: number) => {
        computeCount += 1;
        return n * n;
      },
      undefined,
      'memo-test-square',
    );

    expect(square(3)).toBe(9);
    expect(square(3)).toBe(9);
    expect(computeCount).toBe(1);

    expect(square(4)).toBe(16);
    expect(computeCount).toBe(2);
  });

  it('uses a custom key generator when provided', () => {
    let computeCount = 0;
    const fn = memoize(
      (obj: { id: number; noise: string }) => {
        computeCount += 1;
        return obj.id * 10;
      },
      (obj) => String(obj.id),
      'memo-test-keygen',
    );

    expect(fn({ id: 1, noise: 'a' })).toBe(10);
    // Different object, same key — must be served from cache (stale by design).
    expect(fn({ id: 1, noise: 'b' })).toBe(10);
    expect(computeCount).toBe(1);
  });

  it('shares a cache across memoized functions with the same cacheKey', () => {
    let secondComputed = false;
    const first = memoize((n: number) => n + 1, undefined, 'memo-test-shared');
    const second = memoize(
      (n: number) => {
        secondComputed = true;
        return n + 100;
      },
      undefined,
      'memo-test-shared',
    );

    expect(first(5)).toBe(6);
    // Same cacheKey and same args key → second returns first's cached value.
    expect(second(5)).toBe(6);
    expect(secondComputed).toBe(false);
  });

  it('isolates caches across different cacheKeys', () => {
    const a = memoize((n: number) => n + 1, undefined, 'memo-test-iso-a');
    const b = memoize((n: number) => n + 100, undefined, 'memo-test-iso-b');

    expect(a(5)).toBe(6);
    expect(b(5)).toBe(105);
  });
});

describe('deferEventHandler', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('returns a no-op function when no handler is given', () => {
    const noop = deferEventHandler(undefined);
    expect(() => noop(new Event('click'))).not.toThrow();
    jest.runAllTimers();
  });

  it('defers invocation and passes a keyboard event copy with key fields and target selection', () => {
    const received: any[] = [];
    const wrapped = deferEventHandler<KeyboardEvent>((e) => received.push(e));

    const input = document.createElement('input');
    input.value = 'hello';
    input.selectionStart = 1;
    input.selectionEnd = 3;
    const event = new KeyboardEvent('keydown', {
      key: 'Enter',
      code: 'Enter',
      shiftKey: true,
      ctrlKey: false,
      altKey: true,
      metaKey: false,
    });
    Object.defineProperty(event, 'target', { value: input });

    wrapped(event);
    // Handler must not run synchronously.
    expect(received).toHaveLength(0);

    jest.runAllTimers();
    expect(received).toHaveLength(1);
    const copy = received[0];
    expect(copy).toMatchObject({
      key: 'Enter',
      code: 'Enter',
      shiftKey: true,
      ctrlKey: false,
      altKey: true,
      metaKey: false,
      type: 'keydown',
      target: { value: 'hello', selectionStart: 1, selectionEnd: 3 },
    });
    expect(() => copy.preventDefault()).not.toThrow();
    expect(() => copy.stopPropagation()).not.toThrow();
  });

  it('copies mouse events with coordinates and target id', () => {
    const received: any[] = [];
    const wrapped = deferEventHandler<MouseEvent>((e) => received.push(e));

    const div = document.createElement('div');
    div.id = 'target-div';
    const event = new MouseEvent('click', { clientX: 12, clientY: 34 });
    Object.defineProperty(event, 'target', { value: div });

    wrapped(event);
    jest.runAllTimers();

    expect(received[0]).toMatchObject({
      clientX: 12,
      clientY: 34,
      type: 'click',
      target: { id: 'target-div' },
    });
  });

  it('copies submit events with just type and inert methods', () => {
    const received: any[] = [];
    const wrapped = deferEventHandler((e) => received.push(e));

    wrapped(new Event('submit'));
    jest.runAllTimers();

    expect(received).toHaveLength(1);
    expect(received[0].type).toBe('submit');
    expect(received[0].clientX).toBeUndefined();
    expect(received[0].key).toBeUndefined();
    expect(() => received[0].preventDefault()).not.toThrow();
  });

  it('copies other event types minimally', () => {
    const received: any[] = [];
    const wrapped = deferEventHandler((e) => received.push(e));

    wrapped(new Event('custom-thing'));
    jest.runAllTimers();

    expect(received[0].type).toBe('custom-thing');
    expect(received[0].key).toBeUndefined();
    expect(received[0].clientX).toBeUndefined();
  });

  it('catches and logs errors thrown by the handler instead of propagating', () => {
    const consoleSpy = jest
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    const wrapped = deferEventHandler(() => {
      throw new Error('handler blew up');
    });

    wrapped(new Event('custom-thing'));
    expect(() => jest.runAllTimers()).not.toThrow();
    expect(consoleSpy).toHaveBeenCalledWith(
      'Error in deferred event handler:',
      expect.any(Error),
    );
    consoleSpy.mockRestore();
  });
});
