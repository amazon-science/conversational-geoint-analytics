/**
 * Contract under test (lib/store/message/debug-logs/debug-utils.ts):
 *
 * - printDiagnostics(): reads handlerRegistry.getDebugInfo() and returns a
 *   summary object:
 *     {
 *       hasDuplicates: boolean,  // true iff handlerInitCount > 1 OR
 *                                //          storeCreationCount > 1 OR
 *                                //          authLogoutListenerCount > 1
 *       handlerCount:  number,   // = handlerInitCount
 *       storeCount:    number,   // = storeCreationCount
 *       listenerCount: number,   // = authLogoutListenerCount
 *     }
 *   It also logs a "Handler Initialization Timestamps" section, but ONLY
 *   when at least one handler init has been recorded.
 *
 * - monitorForDuplicateEvents(): SSE transport has no event monitoring, so
 *   this warns and returns an inert monitor:
 *     { unsubscribe: () => void,
 *       getStats: () => { totalTrackedEvents: 0, duplicateEvents: [] } }
 *
 * - Module import side effect (browser only): exposes
 *   window.messageStoreDebug = { printDiagnostics, monitorForDuplicateEvents,
 *   registryInfo } for console debugging.
 *
 * The module shares mutable state with lib/store/core-registry, so each test
 * loads a fresh pair via jest.isolateModules and drives counts through the
 * real registry API (markInitialized / registerStoreInstance /
 * registerAuthLogoutListener) rather than mocking a sibling lib module.
 */

type DebugUtilsModule = typeof import('@/lib/store/message/debug-logs/debug-utils');
type CoreRegistryModule = typeof import('@/lib/store/core-registry');

function loadFresh(): { mod: DebugUtilsModule; registry: CoreRegistryModule } {
  let mod: DebugUtilsModule;
  let registry: CoreRegistryModule;
  jest.isolateModules(() => {

    registry = require('@/lib/store/core-registry');
    mod = require('@/lib/store/message/debug-logs/debug-utils');

  });
  return { mod: mod!, registry: registry! };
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
  delete (window as any).messageStoreDebug;
});

afterEach(() => {
  logSpy.mockRestore();
  warnSpy.mockRestore();
  debugSpy.mockRestore();
  groupEndSpy.mockRestore();
});

describe('printDiagnostics', () => {
  it('reports zero counts and no duplicates on a pristine registry', () => {
    const { mod } = loadFresh();

    expect(mod.printDiagnostics()).toEqual({
      hasDuplicates: false,
      handlerCount: 0,
      storeCount: 0,
      listenerCount: 0,
    });
  });

  it('does not flag duplicates when each count is exactly 1', () => {
    const { mod, registry } = loadFresh();
    registry.handlerRegistry.markInitialized();
    registry.storeRegistry.registerStoreInstance({});
    registry.listenerRegistry.registerAuthLogoutListener();

    expect(mod.printDiagnostics()).toEqual({
      hasDuplicates: false,
      handlerCount: 1,
      storeCount: 1,
      listenerCount: 1,
    });
  });

  it('flags duplicates when handlers were initialized more than once', () => {
    const { mod, registry } = loadFresh();
    registry.handlerRegistry.markInitialized();
    registry.handlerRegistry.markInitialized();

    const result = mod.printDiagnostics();
    expect(result.hasDuplicates).toBe(true);
    expect(result.handlerCount).toBe(2);
    expect(result.storeCount).toBe(0);
    expect(result.listenerCount).toBe(0);
  });

  it('flags duplicates when only the store was created more than once', () => {
    const { mod, registry } = loadFresh();
    registry.storeRegistry.registerStoreInstance({});
    registry.storeRegistry.registerStoreInstance({});

    const result = mod.printDiagnostics();
    expect(result.hasDuplicates).toBe(true);
    expect(result.storeCount).toBe(2);
    expect(result.handlerCount).toBe(0);
  });

  it('flags duplicates when only auth logout listeners were registered more than once', () => {
    const { mod, registry } = loadFresh();
    registry.listenerRegistry.registerAuthLogoutListener();
    registry.listenerRegistry.registerAuthLogoutListener();

    const result = mod.printDiagnostics();
    expect(result.hasDuplicates).toBe(true);
    expect(result.listenerCount).toBe(2);
  });

  it('skips the timestamp section when no handler init has been recorded', () => {
    const { mod } = loadFresh();
    logSpy.mockClear();

    mod.printDiagnostics();

    const logged = logSpy.mock.calls.map((c) => String(c[0]));
    expect(logged.some((l) => l.includes('Initialization Timestamps'))).toBe(
      false,
    );
  });

  it('logs one ISO timestamp line per recorded handler initialization', () => {
    const { mod, registry } = loadFresh();
    registry.handlerRegistry.markInitialized();
    registry.handlerRegistry.markInitialized();
    logSpy.mockClear();

    mod.printDiagnostics();

    const logged = logSpy.mock.calls.map((c) => String(c[0]));
    expect(logged.some((l) => l.includes('Initialization Timestamps'))).toBe(
      true,
    );
    const isoLines = logged.filter((l) =>
      /^\s+\d+\. \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/.test(l),
    );
    expect(isoLines).toHaveLength(2);
    expect(isoLines[0]).toMatch(/^\s+1\. /);
    expect(isoLines[1]).toMatch(/^\s+2\. /);
  });
});

describe('monitorForDuplicateEvents', () => {
  it('returns an inert monitor whose stats are always empty', () => {
    const { mod } = loadFresh();

    const monitor = mod.monitorForDuplicateEvents();

    expect(monitor.getStats()).toEqual({
      totalTrackedEvents: 0,
      duplicateEvents: [],
    });
    // unsubscribe is a safe no-op
    expect(monitor.unsubscribe()).toBeUndefined();
    // stats remain empty after unsubscribe
    expect(monitor.getStats()).toEqual({
      totalTrackedEvents: 0,
      duplicateEvents: [],
    });
  });

  it('warns that monitoring is not implemented for SSE', () => {
    const { mod } = loadFresh();
    warnSpy.mockClear();

    const monitor = mod.monitorForDuplicateEvents();

    const warnings = warnSpy.mock.calls.map((c) => String(c[0]));
    expect(warnings.some((w) => w.includes('not implemented'))).toBe(true);
    expect(typeof monitor.unsubscribe).toBe('function');
  });
});

describe('module import side effects', () => {
  it('exposes debug utilities on window.messageStoreDebug', () => {
    const { mod } = loadFresh();

    const exposed = (window as any).messageStoreDebug;
    expect(exposed).toBeDefined();
    expect(exposed.printDiagnostics).toBe(mod.printDiagnostics);
    expect(exposed.monitorForDuplicateEvents).toBe(
      mod.monitorForDuplicateEvents,
    );
    // registryInfo is the live registry debug accessor
    expect(exposed.registryInfo()).toMatchObject({
      handlersInitialized: false,
      handlerInitCount: 0,
    });
  });

  it('window.messageStoreDebug.registryInfo reflects later registry changes', () => {
    const { registry } = loadFresh();
    registry.handlerRegistry.markInitialized();

    const exposed = (window as any).messageStoreDebug;
    expect(exposed.registryInfo().handlerInitCount).toBe(1);
    expect(exposed.registryInfo().handlersInitialized).toBe(true);
  });
});
