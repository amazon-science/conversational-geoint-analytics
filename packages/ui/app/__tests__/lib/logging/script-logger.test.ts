/**
 * CONTRACT under test (lib/logging/script-logger.ts):
 *
 * - scriptLogger.debug/info/warn/error(message, data?) each emit exactly
 *   one JSON string argument to the matching console method
 *   (console.debug/info/warn/error) — never to any other console level.
 * - The parsed JSON payload contains:
 *     { timestamp: valid ISO-8601 string,
 *       level: 'DEBUG'|'INFO'|'WARN'|'ERROR' matching the method,
 *       category: 'Script',
 *       message: <message passed in> }
 *   and a `data` key ONLY when a truthy data argument is provided.
 * - There is no level filtering: all four methods always emit.
 * - Default export === named `scriptLogger` export; also re-exported via
 *   lib/logging/index.ts.
 */

import scriptLogger, {
  scriptLogger as namedScriptLogger,
} from '@/lib/logging/script-logger';
import { scriptLogger as indexScriptLogger } from '@/lib/logging';

type ConsoleMethod = 'debug' | 'info' | 'warn' | 'error';

let spies: Record<ConsoleMethod, jest.SpyInstance>;

beforeEach(() => {
  spies = {
    debug: jest.spyOn(console, 'debug').mockImplementation(() => {}),
    info: jest.spyOn(console, 'info').mockImplementation(() => {}),
    warn: jest.spyOn(console, 'warn').mockImplementation(() => {}),
    error: jest.spyOn(console, 'error').mockImplementation(() => {}),
  };
});

afterEach(() => {
  jest.restoreAllMocks();
});

/** Parse the single JSON payload from the last call of a console spy. */
function lastJson(spy: jest.SpyInstance): Record<string, any> {
  expect(spy).toHaveBeenCalled();
  const call = spy.mock.calls[spy.mock.calls.length - 1];
  expect(call).toHaveLength(1);
  expect(typeof call[0]).toBe('string');
  return JSON.parse(call[0]);
}

describe('exports', () => {
  it('default export is the same object as the named export', () => {
    expect(scriptLogger).toBe(namedScriptLogger);
  });

  it('lib/logging index re-exports the same scriptLogger', () => {
    expect(indexScriptLogger).toBe(scriptLogger);
  });
});

describe('scriptLogger', () => {
  it.each([
    ['debug' as const, 'DEBUG'],
    ['info' as const, 'INFO'],
    ['warn' as const, 'WARN'],
    ['error' as const, 'ERROR'],
  ])(
    'scriptLogger.%s emits one JSON payload to console.%s with level %s',
    (method, label) => {
      scriptLogger[method]('hello script');

      const parsed = lastJson(spies[method]);
      expect(parsed).toEqual({
        timestamp: expect.any(String),
        level: label,
        category: 'Script',
        message: 'hello script',
      });
      // timestamp is a valid ISO-8601 date string
      expect(new Date(parsed.timestamp).toISOString()).toBe(parsed.timestamp);

      // exactly one call, and no other console levels were used
      expect(spies[method]).toHaveBeenCalledTimes(1);
      (Object.keys(spies) as ConsoleMethod[])
        .filter((k) => k !== method)
        .forEach((other) => expect(spies[other]).not.toHaveBeenCalled());
    },
  );

  it.each([
    ['debug' as const],
    ['info' as const],
    ['warn' as const],
    ['error' as const],
  ])('scriptLogger.%s includes data only when provided', (method) => {
    scriptLogger[method]('no data');
    expect(lastJson(spies[method])).not.toHaveProperty('data');

    scriptLogger[method]('with data', { a: 1, nested: { b: [2, 3] } });
    expect(lastJson(spies[method]).data).toEqual({
      a: 1,
      nested: { b: [2, 3] },
    });
  });

  it('preserves the exact message text in the payload', () => {
    const message = 'weird "quoted" message with \\ backslash and | pipe';
    scriptLogger.info(message);
    expect(lastJson(spies.info).message).toBe(message);
  });
});
