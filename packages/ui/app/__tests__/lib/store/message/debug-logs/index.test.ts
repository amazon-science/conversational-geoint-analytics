/**
 * Contract under test (lib/store/message/debug-logs/index.ts):
 *
 * - Re-exports everything from ./debug-utils (printDiagnostics,
 *   monitorForDuplicateEvents).
 *
 * - Import side effects (browser): runs printDiagnostics() once, logs a
 *   "Debug Utilities Ready" banner, and exposes
 *   window.toggleDuplicateEventMonitoring for console use.
 *
 * - toggleDuplicateEventMonitoring(enable = true) manages a single
 *   module-level monitor:
 *     - enable=true with no active monitor  -> starts one, returns true
 *     - enable=true with an active monitor  -> no-op, returns true
 *       (returns !!monitor, i.e. still enabled)
 *     - enable=false with an active monitor -> unsubscribes, logs final
 *       stats, clears it, returns false
 *     - enable=false with no active monitor -> no-op, returns false
 *     - default argument is enable=true
 *
 * The monitor object comes from monitorForDuplicateEvents() in the sibling
 * debug-utils module (same layer — NOT mocked); for SSE it is an inert
 * { unsubscribe, getStats } pair, so toggling off is observable via the
 * "Final monitoring stats" console.log payload.
 *
 * Module state is global, so each test loads a fresh copy via
 * jest.isolateModules.
 */

type DebugIndexModule = typeof import('@/lib/store/message/debug-logs');

function loadFresh(): DebugIndexModule {
  let mod: DebugIndexModule;
  jest.isolateModules(() => {

    mod = require('@/lib/store/message/debug-logs');
  });
  return mod!;
}

let logSpy: jest.SpyInstance;
let warnSpy: jest.SpyInstance;
let debugSpy: jest.SpyInstance;
let groupEndSpy: jest.SpyInstance;

beforeEach(() => {
  logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
  debugSpy = jest.spyOn(console, 'debug').mockImplementation(() => {});
  groupEndSpy = jest.spyOn(console, 'groupEnd').mockImplementation(() => {});
  delete (window as any).toggleDuplicateEventMonitoring;
  delete (window as any).messageStoreDebug;
});

afterEach(() => {
  logSpy.mockRestore();
  warnSpy.mockRestore();
  debugSpy.mockRestore();
  groupEndSpy.mockRestore();
});

describe('module import side effects', () => {
  it('re-exports the debug utilities from debug-utils', () => {
    const mod = loadFresh();

    expect(typeof mod.printDiagnostics).toBe('function');
    expect(typeof mod.monitorForDuplicateEvents).toBe('function');
    expect(typeof mod.toggleDuplicateEventMonitoring).toBe('function');
    // The re-export is the same function object as the sibling module's.
    expect((window as any).messageStoreDebug.printDiagnostics).toBe(
      mod.printDiagnostics,
    );
  });

  it('logs the ready banner and exposes the toggle on window', () => {
    const mod = loadFresh();

    const logged = logSpy.mock.calls.map((c) => String(c[0]));
    expect(
      logged.some((l) => l.includes('Message Store Debug Utilities Ready')),
    ).toBe(true);
    expect((window as any).toggleDuplicateEventMonitoring).toBe(
      mod.toggleDuplicateEventMonitoring,
    );
  });

  it('runs an initial diagnostics pass on import (Transport: SSE line)', () => {
    loadFresh();

    const logged = logSpy.mock.calls.map((c) => String(c[0]));
    expect(logged.some((l) => l === 'Transport: SSE')).toBe(true);
  });
});

describe('toggleDuplicateEventMonitoring', () => {
  it('starts monitoring and returns true when enabled from idle', () => {
    const mod = loadFresh();

    expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
  });

  it('defaults to enable=true when called with no argument', () => {
    const mod = loadFresh();

    expect(mod.toggleDuplicateEventMonitoring()).toBe(true);
    // A monitor is now active: disabling must go through the stop branch.
    expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);
  });

  it('is idempotent: enabling twice keeps a single active monitor', () => {
    const mod = loadFresh();

    expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    warnSpy.mockClear(); // monitorForDuplicateEvents warns when it creates one

    // Second enable must NOT create a new monitor.
    expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    const warnings = warnSpy.mock.calls.map((c) => String(c[0]));
    expect(warnings.some((w) => w.includes('not implemented'))).toBe(false);
  });

  it('stops an active monitor: logs final stats and returns false', () => {
    const mod = loadFresh();
    mod.toggleDuplicateEventMonitoring(true);
    logSpy.mockClear();

    expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);

    const statsCall = logSpy.mock.calls.find((c) =>
      String(c[0]).includes('Final monitoring stats'),
    );
    expect(statsCall).toBeDefined();
    expect(statsCall![1]).toEqual({
      totalTrackedEvents: 0,
      duplicateEvents: [],
    });
  });

  it('disabling when idle is a no-op returning false', () => {
    const mod = loadFresh();
    logSpy.mockClear();

    expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);

    const logged = logSpy.mock.calls.map((c) => String(c[0]));
    expect(logged.some((l) => l.includes('Final monitoring stats'))).toBe(
      false,
    );
  });

  it('can restart monitoring after a stop', () => {
    const mod = loadFresh();

    expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);
    warnSpy.mockClear();

    // Restart creates a brand-new monitor (warns again).
    expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    const warnings = warnSpy.mock.calls.map((c) => String(c[0]));
    expect(warnings.some((w) => w.includes('not implemented'))).toBe(true);
  });
});
