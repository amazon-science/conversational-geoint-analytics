/**
 * Utility functions for asynchronous operations and performance optimization
 * Helps prevent UI blocking during expensive operations
 */

/**
 * Helper function to run expensive operations off the main thread.
 * Uses a short setTimeout to ensure the browser can process UI updates before
 * starting heavy computational work.
 */
export function runOffMainThread<T>(task: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    setTimeout(() => {
      task().then(resolve).catch(reject);
    }, 0);
  });
}

/**
 * Runs a task during browser idle time when available
 * Falls back to setTimeout if requestIdleCallback is not available
 */
export function runDuringIdleTime<T>(
  task: () => T,
  timeout = 1000,
): Promise<T> {
  return new Promise<T>((resolve) => {
    const runTask = () => {
      const result = task();
      resolve(result);
    };

    if (typeof window !== 'undefined' && 'requestIdleCallback' in window) {
      window.requestIdleCallback(runTask, { timeout });
    } else {
      setTimeout(runTask, 0);
    }
  });
}

/**
 * Process array items in small chunks to avoid blocking the main thread
 * Ideal for handling large arrays of data
 */
export async function processInChunks<T, R>(
  items: T[],
  processItem: (item: T) => R,
  chunkSize = 10,
): Promise<R[]> {
  const results: R[] = [];

  for (let i = 0; i < items.length; i += chunkSize) {
    const chunk = items.slice(i, i + chunkSize);

    const chunkResults = chunk.map(processItem);
    results.push(...chunkResults);

    // Yield to main thread between chunks
    if (i + chunkSize < items.length) {
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
  }

  return results;
}

/**
 * Creates a debounced version of a function that delays invoking the function
 * until after the specified wait time has elapsed since the last invocation
 */
export function debounce<T extends (...args: any[]) => any>(
  func: T,
  wait: number,
): (...args: Parameters<T>) => void {
  let timeoutId: ReturnType<typeof setTimeout> | null = null;

  return function (...args: Parameters<T>): void {
    const later = () => {
      timeoutId = null;
      func(...args);
    };

    if (timeoutId) {
      clearTimeout(timeoutId);
    }

    timeoutId = setTimeout(later, wait);
  };
}

/**
 * Creates a throttled version of a function that only invokes the function
 * at most once per every specified period
 */
export function throttle<T extends (...args: any[]) => any>(
  func: T,
  limit: number,
): (...args: Parameters<T>) => void {
  let lastCallTime = 0;

  return function (...args: Parameters<T>): void {
    const now = Date.now();

    if (now - lastCallTime >= limit) {
      lastCallTime = now;
      func(...args);
    }
  };
}

/**
 * Throttle that never drops the last call: the first call runs at once, later
 * calls run at most once per `limit` ms, and the most recent arguments always
 * run when the period ends. Use it when the final value matters (a slider or
 * playback position), where `throttle` would lose it and `debounce` would wait
 * for the calls to stop.
 */
export function throttleLatest<T extends (...args: any[]) => any>(
  func: T,
  limit: number,
): (...args: Parameters<T>) => void {
  let lastRun = 0;
  let timeoutId: ReturnType<typeof setTimeout> | null = null;
  let pending: Parameters<T> | null = null;

  const run = (args: Parameters<T>) => {
    lastRun = Date.now();
    func(...args);
  };

  return function (...args: Parameters<T>): void {
    const wait = limit - (Date.now() - lastRun);
    if (wait <= 0 && !timeoutId) {
      run(args);
      return;
    }
    pending = args;
    if (!timeoutId) {
      timeoutId = setTimeout(() => {
        timeoutId = null;
        if (pending) {
          const latest = pending;
          pending = null;
          run(latest);
        }
      }, Math.max(wait, 0));
    }
  };
}

const memoCache = new Map<string, any>();

export function memoize<T extends (...args: any[]) => any>(
  func: T,
  keyGenerator: (...args: Parameters<T>) => string = (...args) =>
    JSON.stringify(args),
  cacheKey: string = func.name || 'default',
): (...args: Parameters<T>) => ReturnType<T> {
  if (!memoCache.has(cacheKey)) {
    memoCache.set(cacheKey, new Map<string, ReturnType<T>>());
  }
  const cache = memoCache.get(cacheKey) as Map<string, ReturnType<T>>;

  return function (...args: Parameters<T>): ReturnType<T> {
    const key = keyGenerator(...args);

    if (cache.has(key)) {
      return cache.get(key) as ReturnType<T>;
    }

    const result = func(...args);
    cache.set(key, result);
    return result;
  };
}

/**
 * Creates a function that defers event handling to the next tick
 * Particularly useful for keyboard event handlers that may be expensive
 */
export function deferEventHandler<E extends Event>(
  handler?: (e: E) => void,
): (e: E) => void {
  if (!handler) return () => {};

  return (e: E) => {
    // Create a lightweight copy of the event to preserve it across async boundaries
    const eventCopy = createEventCopy(e);

    setTimeout(() => {
      try {
        handler(eventCopy as E);
      } catch (error) {
        console.error('Error in deferred event handler:', error);
      }
    }, 0);
  };
}

/**
 * Creates a lightweight copy of an event with just the essential properties
 * This prevents the full event object from being retained in memory
 */
function createEventCopy<E extends Event>(event: E): any {
  if (event instanceof KeyboardEvent) {
    return {
      key: event.key,
      code: event.code,
      keyCode: event.keyCode,
      shiftKey: event.shiftKey,
      ctrlKey: event.ctrlKey,
      altKey: event.altKey,
      metaKey: event.metaKey,
      target: {
        value: (event.target as any)?.value,
        selectionStart: (event.target as any)?.selectionStart,
        selectionEnd: (event.target as any)?.selectionEnd,
      },
      preventDefault: () => {},
      stopPropagation: () => {},
      type: event.type,
    };
  }

  if (event instanceof MouseEvent) {
    return {
      clientX: event.clientX,
      clientY: event.clientY,
      target: {
        id: (event.target as any)?.id,
      },
      preventDefault: () => {},
      stopPropagation: () => {},
      type: event.type,
    };
  }

  if (event.type === 'submit') {
    return {
      preventDefault: () => {},
      stopPropagation: () => {},
      type: event.type,
    };
  }

  return {
    preventDefault: () => {},
    stopPropagation: () => {},
    type: event.type,
  };
}
