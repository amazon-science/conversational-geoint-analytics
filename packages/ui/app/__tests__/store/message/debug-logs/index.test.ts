/**
 * Contract for lib/store/message/debug-logs/index.ts (derived from its
 * exports and call sites before reading internals):
 *
 * - Re-exports everything from './debug-utils' (printDiagnostics,
 *   monitorForDuplicateEvents).
 *
 * - toggleDuplicateEventMonitoring(enable = true): manages a single
 *   module-level duplicate-event monitor and returns whether monitoring is
 *   active AFTER the call:
 *     - enable=true with no active monitor  -> starts one, returns true
 *     - enable=true with an active monitor  -> keeps it, returns true
 *     - enable=false with an active monitor -> unsubscribes it, logs its
 *       final stats, clears it, returns false
 *     - enable=false with no active monitor -> no-op, returns false
 *     - calling with no argument defaults to enabling
 *
 * - Import side effects (browser): runs printDiagnostics once and exposes
 *   window.toggleDuplicateEventMonitoring for devtools console access.
 */

type IndexModule = typeof import('@/lib/store/message/debug-logs/index');

function loadFresh(): IndexModule {
  let mod: IndexModule;
  jest.isolateModules(() => {
    mod = require('@/lib/store/message/debug-logs/index');
  });
  return mod!;
}

describe('debug-logs index', () => {
  let logSpy: jest.SpyInstance;

  beforeEach(() => {
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    jest.spyOn(console, 'warn').mockImplementation(() => {});
    jest.spyOn(console, 'debug').mockImplementation(() => {});
    jest.spyOn(console, 'groupEnd').mockImplementation(() => {});
    delete (window as any).toggleDuplicateEventMonitoring;
    delete (window as any).messageStoreDebug;
  });

  afterEach(() => {
    jest.restoreAllMocks();
    delete (window as any).toggleDuplicateEventMonitoring;
    delete (window as any).messageStoreDebug;
  });

  describe('re-exports', () => {
    it('re-exports the debug-utils API', () => {
      const mod = loadFresh();
      expect(typeof mod.printDiagnostics).toBe('function');
      expect(typeof mod.monitorForDuplicateEvents).toBe('function');
      // The re-exported functions behave per the debug-utils contract.
      expect(mod.printDiagnostics()).toMatchObject({
        hasDuplicates: expect.any(Boolean),
        handlerCount: expect.any(Number),
      });
    });
  });

  describe('toggleDuplicateEventMonitoring', () => {
    it('starts monitoring and reports active when enabled from idle', () => {
      const mod = loadFresh();
      expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    });

    it('defaults to enabling when called without an argument', () => {
      const mod = loadFresh();
      expect(mod.toggleDuplicateEventMonitoring()).toBe(true);
    });

    it('stays active (idempotent) when enabled twice', () => {
      const mod = loadFresh();
      mod.toggleDuplicateEventMonitoring(true);
      expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
      // Still stoppable afterwards — proves only one logical monitor exists.
      expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);
    });

    it('stops an active monitor, logging its final stats, and reports inactive', () => {
      const mod = loadFresh();
      mod.toggleDuplicateEventMonitoring(true);
      logSpy.mockClear();

      expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);

      // The final stats of the (SSE no-op) monitor are surfaced on stop.
      const statsCall = logSpy.mock.calls.find(
        (args) => args[0] === 'Final monitoring stats:',
      );
      expect(statsCall).toBeDefined();
      expect(statsCall![1]).toEqual({
        totalTrackedEvents: 0,
        duplicateEvents: [],
      });
    });

    it('is a no-op returning inactive when disabled while already idle', () => {
      const mod = loadFresh();
      logSpy.mockClear();

      expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);

      // No stats are logged because nothing was running.
      const statsCall = logSpy.mock.calls.find(
        (args) => args[0] === 'Final monitoring stats:',
      );
      expect(statsCall).toBeUndefined();
    });

    it('fully releases the monitor on stop: a second disable is a pure no-op', () => {
      const mod = loadFresh();
      mod.toggleDuplicateEventMonitoring(true);
      mod.toggleDuplicateEventMonitoring(false);
      logSpy.mockClear();

      // The monitor was released, so disabling again must not tear down
      // (or log stats for) an already-stopped monitor.
      expect(mod.toggleDuplicateEventMonitoring(false)).toBe(false);
      const statsCall = logSpy.mock.calls.find(
        (args) => args[0] === 'Final monitoring stats:',
      );
      expect(statsCall).toBeUndefined();
    });

    it('can be restarted after being stopped', () => {
      const mod = loadFresh();
      mod.toggleDuplicateEventMonitoring(true);
      mod.toggleDuplicateEventMonitoring(false);
      expect(mod.toggleDuplicateEventMonitoring(true)).toBe(true);
    });
  });

  describe('import side effects (browser)', () => {
    it('exposes toggleDuplicateEventMonitoring on window', () => {
      const mod = loadFresh();
      expect((window as any).toggleDuplicateEventMonitoring).toBe(
        mod.toggleDuplicateEventMonitoring,
      );
    });

    it('runs initial diagnostics on import (window.messageStoreDebug ready)', () => {
      loadFresh();
      // debug-utils is imported (and its window hook installed) as part of
      // loading the index module.
      expect((window as any).messageStoreDebug).toBeDefined();
      const readyBanner = logSpy.mock.calls
        .map((args) => String(args[0]))
        .find((msg) => msg.includes('Message Store Debug Utilities Ready'));
      expect(readyBanner).toBeDefined();
    });
  });
});
