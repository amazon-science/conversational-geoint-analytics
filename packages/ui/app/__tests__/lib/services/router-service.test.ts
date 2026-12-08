/**
 * Contract under test: lib/services/router-service.ts
 *
 * The module exports `routerService`, a singleton that lets non-React code
 * drive Next.js navigation:
 *
 * - `initialize(router)`: binds a Next.js AppRouterInstance. Only the FIRST
 *   call takes effect; later calls are ignored (singleton stays bound to the
 *   first router).
 * - `isReady()`: false until initialize() has been called with a router,
 *   true afterwards.
 * - `navigate(url)`: uses router.push(url) when initialized. If the service
 *   is uninitialized it warns and falls back to setting window.location.href.
 *   If router.push throws, it warns and falls back to window.location.href.
 * - `replace(url)`: uses router.replace(url) when initialized; falls back to
 *   window.location.replace(url) when uninitialized or when router.replace
 *   throws (warning in the throw case).
 * - `refresh()`: uses router.refresh() when initialized; falls back to
 *   window.location.reload() when uninitialized or when router.refresh
 *   throws (warning in the throw case).
 * - None of the public methods propagate exceptions from the underlying
 *   router.
 *
 * Because the module holds singleton state (initialized flag + bound router),
 * each test loads a FRESH copy of the module via jest.resetModules() +
 * jest.isolateModules().
 *
 * jsdom cannot actually perform full-page navigation: assigning
 * window.location.href or calling window.location.replace()/reload() with a
 * non-hash URL emits "Error: Not implemented: navigation (except hash
 * changes)" through console.error. We use that emission as the signal that a
 * browser-level (fallback) navigation was attempted where the URL itself
 * doesn't matter (e.g. proving NO fallback ran, or that reload() ran).
 *
 * jsdom DOES apply hash-only navigations, and they are distinguishable:
 * - `window.location.href = '#x'` updates location.hash AND pushes a history
 *   entry (history.length increases by 1)
 * - `window.location.replace('#x')` updates location.hash WITHOUT pushing a
 *   history entry
 * The fallback tests exploit this: they pass unique '#...' URLs so they can
 * assert the exact URL that reached window.location and which method
 * (href assignment vs replace) was used — not merely that "something
 * navigated". window.location cannot be stubbed here (its own properties are
 * non-configurable in this jsdom), so this is the strongest observable signal
 * available.
 */

import type { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime';

type RouterServiceModule =
  typeof import('@/lib/services/router-service');

function loadFreshService(): RouterServiceModule['routerService'] {
  let svc: RouterServiceModule['routerService'] | undefined;
  jest.isolateModules(() => {

    svc = (require('@/lib/services/router-service') as RouterServiceModule)
      .routerService;
  });
  if (!svc) throw new Error('failed to load router-service module');
  return svc;
}

function makeFakeRouter(
  overrides: Partial<AppRouterInstance> = {},
): AppRouterInstance {
  return {
    push: jest.fn(),
    replace: jest.fn(),
    refresh: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    prefetch: jest.fn(),
    ...overrides,
  } as unknown as AppRouterInstance;
}

let warnSpy: jest.SpyInstance;
let errorSpy: jest.SpyInstance;
let logSpy: jest.SpyInstance;

/** True iff jsdom reported a browser-level navigation attempt. */
function browserNavigationAttempted(): boolean {
  return errorSpy.mock.calls.some((call) =>
    call.map(String).join(' ').includes('Not implemented: navigation'),
  );
}

function warnedWith(fragment: string): boolean {
  return warnSpy.mock.calls.some((call) =>
    call.map(String).join(' ').includes(fragment),
  );
}

beforeEach(() => {
  jest.resetModules();
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
});

afterEach(() => {
  warnSpy.mockRestore();
  errorSpy.mockRestore();
  logSpy.mockRestore();
});

describe('routerService before initialization', () => {
  it('reports not ready', () => {
    const svc = loadFreshService();
    expect(svc.isReady()).toBe(false);
  });

  it('navigate falls back to assigning the exact URL to window.location.href with a warning', () => {
    const svc = loadFreshService();
    const historyBefore = window.history.length;

    svc.navigate('#nav-uninit');

    expect(warnedWith('RouterService not initialized')).toBe(true);
    // The URL passed in must reach window.location unchanged...
    expect(window.location.hash).toBe('#nav-uninit');
    // ...via href assignment (pushes a history entry), NOT location.replace.
    expect(window.history.length).toBe(historyBefore + 1);
    // Still not ready afterwards — falling back does not initialize anything.
    expect(svc.isReady()).toBe(false);
  });

  it('replace falls back to window.location.replace with the exact URL', () => {
    const svc = loadFreshService();
    // Establish a fresh entry so the hash assertion below cannot pass by
    // accident from a previous test's leftover hash.
    window.location.href = '#repl-uninit-before';
    const historyBefore = window.history.length;

    svc.replace('#repl-uninit');

    // The URL passed in must reach window.location unchanged...
    expect(window.location.hash).toBe('#repl-uninit');
    // ...via location.replace (does NOT push a history entry).
    expect(window.history.length).toBe(historyBefore);
    expect(svc.isReady()).toBe(false);
  });

  it('refresh falls back to window.location.reload', () => {
    const svc = loadFreshService();

    svc.refresh();

    expect(browserNavigationAttempted()).toBe(true);
    expect(svc.isReady()).toBe(false);
  });
});

describe('routerService after initialization', () => {
  it('becomes ready and navigate delegates to router.push (no fallback)', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter();

    svc.initialize(router);

    expect(svc.isReady()).toBe(true);

    svc.navigate('/chat/abc');

    expect(router.push).toHaveBeenCalledTimes(1);
    expect(router.push).toHaveBeenCalledWith('/chat/abc');
    // Client-side navigation only: no browser-level navigation, no warnings.
    expect(browserNavigationAttempted()).toBe(false);
    expect(warnSpy).not.toHaveBeenCalled();
  });

  it('replace delegates to router.replace (no fallback)', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter();
    svc.initialize(router);

    svc.replace('/settings');

    expect(router.replace).toHaveBeenCalledTimes(1);
    expect(router.replace).toHaveBeenCalledWith('/settings');
    expect(router.push).not.toHaveBeenCalled();
    expect(browserNavigationAttempted()).toBe(false);
  });

  it('refresh delegates to router.refresh (no fallback)', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter();
    svc.initialize(router);

    svc.refresh();

    expect(router.refresh).toHaveBeenCalledTimes(1);
    expect(browserNavigationAttempted()).toBe(false);
  });

  it('ignores a second initialize call and keeps using the first router', () => {
    const svc = loadFreshService();
    const first = makeFakeRouter();
    const second = makeFakeRouter();

    svc.initialize(first);
    svc.initialize(second);

    svc.navigate('/dashboard');

    expect(first.push).toHaveBeenCalledWith('/dashboard');
    expect(second.push).not.toHaveBeenCalled();
    expect(svc.isReady()).toBe(true);
  });
});

describe('routerService fallback when the Next.js router throws', () => {
  it('navigate warns and falls back to window.location.href without throwing', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter({
      push: jest.fn(() => {
        throw new Error('router exploded');
      }) as unknown as AppRouterInstance['push'],
    });
    svc.initialize(router);
    const historyBefore = window.history.length;

    expect(() => svc.navigate('#nav-throw')).not.toThrow();

    expect(router.push).toHaveBeenCalledWith('#nav-throw');
    expect(warnedWith('failed to navigate')).toBe(true);
    // Fallback delivered the exact URL via href assignment (history push).
    expect(window.location.hash).toBe('#nav-throw');
    expect(window.history.length).toBe(historyBefore + 1);
  });

  it('replace warns and falls back to window.location.replace without throwing', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter({
      replace: jest.fn(() => {
        throw new Error('router exploded');
      }) as unknown as AppRouterInstance['replace'],
    });
    svc.initialize(router);
    window.location.href = '#repl-throw-before';
    const historyBefore = window.history.length;

    expect(() => svc.replace('#repl-throw')).not.toThrow();

    expect(router.replace).toHaveBeenCalledWith('#repl-throw');
    expect(warnedWith('failed to replace')).toBe(true);
    // Fallback delivered the exact URL via location.replace (no history push).
    expect(window.location.hash).toBe('#repl-throw');
    expect(window.history.length).toBe(historyBefore);
  });

  it('refresh warns and falls back to window.location.reload without throwing', () => {
    const svc = loadFreshService();
    const router = makeFakeRouter({
      refresh: jest.fn(() => {
        throw new Error('router exploded');
      }) as unknown as AppRouterInstance['refresh'],
    });
    svc.initialize(router);

    expect(() => svc.refresh()).not.toThrow();

    expect(warnedWith('failed to refresh')).toBe(true);
    expect(browserNavigationAttempted()).toBe(true);
  });
});
