/**
 * Contract for lib/store/message/debug-logs/debug-utils.ts (derived from its
 * exports and call sites before reading internals):
 *
 * - printDiagnostics(): reads the live handler/store/listener registries and
 *   returns a summary object:
 *     { hasDuplicates, handlerCount, storeCount, listenerCount }
 *   where each count mirrors the corresponding registry counter and
 *   hasDuplicates is true iff ANY of the three counters exceeds 1
 *   (i.e. some component was initialized/registered more than once).
 *
 * - monitorForDuplicateEvents(): SSE transport has no event monitoring, so it
 *   returns an inert monitor handle:
 *     { unsubscribe(): void, getStats(): { totalTrackedEvents: 0, duplicateEvents: [] } }
 *   and warns on the console that monitoring is not implemented.
 *
 * - Module import side effect (browser only): exposes
 *   window.messageStoreDebug = { printDiagnostics, monitorForDuplicateEvents,
 *   registryInfo } so the utilities are reachable from the devtools console.
 */

type LoadedModules = {
  debugUtils: typeof import('@/lib/store/message/debug-logs/debug-utils');
  registry: typeof import('@/lib/store/core-registry');
};

/**
 * Load a fresh copy of the module under test together with a fresh
 * core-registry so each test starts from zero registration counts.
 */
function loadFresh(): LoadedModules {
  let debugUtils: LoadedModules['debugUtils'];
  let registry: LoadedModules['registry'];
  jest.isolateModules(() => {
    registry = require('@/lib/store/core-registry');
    debugUtils = require('@/lib/store/message/debug-logs/debug-utils');
  });
  return { debugUtils: debugUtils!, registry: registry! };
}

describe('debug-utils', () => {
  let logSpy: jest.SpyInstance;

  beforeEach(() => {
    // Silence the (intentionally chatty) console output of the module and
    // capture it for assertions.
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    jest.spyOn(console, 'warn').mockImplementation(() => {});
    jest.spyOn(console, 'debug').mockImplementation(() => {});
    jest.spyOn(console, 'groupEnd').mockImplementation(() => {});
    delete (window as any).messageStoreDebug;
  });

  afterEach(() => {
    jest.restoreAllMocks();
    delete (window as any).messageStoreDebug;
  });

  describe('printDiagnostics', () => {
    it('reports zero counts and no duplicates on a pristine registry', () => {
      const { debugUtils } = loadFresh();

      expect(debugUtils.printDiagnostics()).toEqual({
        hasDuplicates: false,
        handlerCount: 0,
        storeCount: 0,
        listenerCount: 0,
      });
    });

    it('reports no duplicates when each registry was used exactly once', () => {
      const { debugUtils, registry } = loadFresh();
      registry.handlerRegistry.markInitialized();
      registry.storeRegistry.registerStoreInstance({});
      registry.listenerRegistry.registerAuthLogoutListener();

      expect(debugUtils.printDiagnostics()).toEqual({
        hasDuplicates: false,
        handlerCount: 1,
        storeCount: 1,
        listenerCount: 1,
      });
    });

    it('flags duplicates when handlers were initialized more than once', () => {
      const { debugUtils, registry } = loadFresh();
      registry.handlerRegistry.markInitialized();
      registry.handlerRegistry.markInitialized();

      const result = debugUtils.printDiagnostics();
      expect(result.hasDuplicates).toBe(true);
      expect(result.handlerCount).toBe(2);
      expect(result.storeCount).toBe(0);
      expect(result.listenerCount).toBe(0);
    });

    it('flags duplicates when the store was created more than once', () => {
      const { debugUtils, registry } = loadFresh();
      registry.storeRegistry.registerStoreInstance({});
      registry.storeRegistry.registerStoreInstance({});

      const result = debugUtils.printDiagnostics();
      expect(result.hasDuplicates).toBe(true);
      expect(result.storeCount).toBe(2);
      expect(result.handlerCount).toBe(0);
    });

    it('flags duplicates when the auth logout listener was registered twice', () => {
      const { debugUtils, registry } = loadFresh();
      registry.listenerRegistry.registerAuthLogoutListener();
      registry.listenerRegistry.registerAuthLogoutListener();

      const result = debugUtils.printDiagnostics();
      expect(result.hasDuplicates).toBe(true);
      expect(result.listenerCount).toBe(2);
    });

    it('prints one ISO timestamp line per handler initialization', () => {
      const { debugUtils, registry } = loadFresh();
      registry.handlerRegistry.markInitialized();
      registry.handlerRegistry.markInitialized();
      logSpy.mockClear();

      debugUtils.printDiagnostics();

      const lines = logSpy.mock.calls.map((args) => args.join(' '));
      expect(lines).toContainEqual(
        expect.stringContaining('Handler Initialization Timestamps'),
      );
      const timestampLines = lines.filter((l) =>
        /^\s+\d+\. \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/.test(l),
      );
      expect(timestampLines).toHaveLength(2);
      expect(timestampLines[0]).toMatch(/^\s+1\./);
      expect(timestampLines[1]).toMatch(/^\s+2\./);
    });

    it('omits the timestamp section when no handler was ever initialized', () => {
      const { debugUtils } = loadFresh();
      logSpy.mockClear();

      debugUtils.printDiagnostics();

      const lines = logSpy.mock.calls.map((args) => args.join(' '));
      expect(lines).not.toContainEqual(
        expect.stringContaining('Handler Initialization Timestamps'),
      );
    });
  });

  describe('monitorForDuplicateEvents', () => {
    it('returns an inert monitor whose stats report zero tracked events', () => {
      const { debugUtils } = loadFresh();

      const monitor = debugUtils.monitorForDuplicateEvents();

      expect(monitor.getStats()).toEqual({
        totalTrackedEvents: 0,
        duplicateEvents: [],
      });
      // unsubscribe must be safely callable (no-op).
      expect(() => monitor.unsubscribe()).not.toThrow();
      // Stats stay zeroed after unsubscribe.
      expect(monitor.getStats()).toEqual({
        totalTrackedEvents: 0,
        duplicateEvents: [],
      });
    });
  });

  describe('import side effects (browser)', () => {
    it('exposes the utilities on window.messageStoreDebug', () => {
      const { debugUtils } = loadFresh();

      const exposed = (window as any).messageStoreDebug;
      expect(exposed).toBeDefined();
      expect(exposed.printDiagnostics).toBe(debugUtils.printDiagnostics);
      expect(exposed.monitorForDuplicateEvents).toBe(
        debugUtils.monitorForDuplicateEvents,
      );
      // registryInfo is the registry's getDebugInfo accessor and must return
      // the live counters.
      const info = exposed.registryInfo();
      expect(info).toMatchObject({
        handlersInitialized: expect.any(Boolean),
        handlerInitCount: expect.any(Number),
        storeCreationCount: expect.any(Number),
        authLogoutListenerCount: expect.any(Number),
      });
    });
  });
});
