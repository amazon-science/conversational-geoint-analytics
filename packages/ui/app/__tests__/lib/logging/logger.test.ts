/**
 * CONTRACT under test (lib/logging/logger.ts):
 *
 * - LogLevel enum: DEBUG=0, INFO=1, WARN=2, ERROR=3.
 * - logger.debug/info/warn/error(category, message, data?, correlationId?)
 *   emit exactly one JSON string argument to the matching console method
 *   (console.debug/info/warn/error). The parsed JSON contains:
 *     { timestamp: ISO-8601 string, level: 'DEBUG'|'INFO'|'WARN'|'ERROR',
 *       category, message } plus, ONLY when provided,
 *     correlation_id (snake_case) and data.
 * - In a non-production build (jest, NODE_ENV=test), MIN_LOG_LEVEL is
 *   DEBUG so every level is emitted.
 * - logger.forMessageStream(chatId?, messageId?) returns a
 *   MessageStreamLogger whose category is 'MessageStream'.
 * - MessageStreamLogger correlation id:
 *     no context      -> 'connection'
 *     chatId only     -> 'chat:<id>'
 *     messageId only  -> 'msg:<id>'
 *     both            -> 'chat:<id>|msg:<id>'
 * - setContext(chatId?, messageId?) updates only the provided parts and
 *   returns this (chainable).
 * - startTimer()/getElapsedMs()/resetTimer(): getElapsedMs returns null
 *   before startTimer and after resetTimer, else rounded ms elapsed
 *   (from performance.now). startTimer/resetTimer return this.
 * - logStateChange(from, to, details?) logs INFO with message
 *   `State change: <from> -> <to>`, data.states = {from, to}, merges
 *   details, includes data.elapsedMs only when a timer is running.
 * - logStreamEvent(event, details?) logs `Stream <event>`; level is
 *   ERROR for event 'error', INFO otherwise; includes elapsedMs only
 *   when a timer is running.
 * - Instance debug/info/warn/error log at the matching level with the
 *   instance correlation id; all return this.
 * - logger.getLogHistory() returns [] (persistent logging disabled).
 * - Default export === named `logger` export; also re-exported via
 *   lib/logging/index.ts.
 */

import logger, {
  logger as namedLogger,
  LogLevel,
  MessageStreamLogger,
} from '@/lib/logging/logger';
import {
  logger as indexLogger,
  LogLevel as IndexLogLevel,
  MessageStreamLogger as IndexMessageStreamLogger,
} from '@/lib/logging';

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
    expect(logger).toBe(namedLogger);
  });

  it('lib/logging index re-exports the same logger, enum, and class', () => {
    expect(indexLogger).toBe(logger);
    expect(IndexLogLevel).toBe(LogLevel);
    expect(IndexMessageStreamLogger).toBe(MessageStreamLogger);
  });
});

describe('LogLevel enum', () => {
  it('has ascending numeric values DEBUG < INFO < WARN < ERROR', () => {
    expect(LogLevel.DEBUG).toBe(0);
    expect(LogLevel.INFO).toBe(1);
    expect(LogLevel.WARN).toBe(2);
    expect(LogLevel.ERROR).toBe(3);
  });
});

describe('logger level methods', () => {
  it.each([
    ['debug' as const, 'DEBUG'],
    ['info' as const, 'INFO'],
    ['warn' as const, 'WARN'],
    ['error' as const, 'ERROR'],
  ])(
    'logger.%s emits one JSON payload to console.%s with level label %s',
    (method, label) => {
      logger[method]('MyCategory', 'hello world');

      const parsed = lastJson(spies[method]);
      expect(parsed).toEqual({
        timestamp: expect.any(String),
        level: label,
        category: 'MyCategory',
        message: 'hello world',
      });
      // timestamp is a valid ISO-8601 date string
      expect(new Date(parsed.timestamp).toISOString()).toBe(parsed.timestamp);

      // no other console levels were used
      (Object.keys(spies) as ConsoleMethod[])
        .filter((k) => k !== method)
        .forEach((other) => expect(spies[other]).not.toHaveBeenCalled());
    },
  );

  it('omits data and correlation_id keys when not provided', () => {
    logger.info('Cat', 'no extras');
    const parsed = lastJson(spies.info);
    expect(parsed).not.toHaveProperty('data');
    expect(parsed).not.toHaveProperty('correlation_id');
  });

  it('includes data and snake_case correlation_id when provided', () => {
    logger.warn('Cat', 'with extras', { a: 1, nested: { b: 2 } }, 'corr-9');
    const parsed = lastJson(spies.warn);
    expect(parsed.data).toEqual({ a: 1, nested: { b: 2 } });
    expect(parsed.correlation_id).toBe('corr-9');
    expect(parsed).not.toHaveProperty('correlationId');
  });

  it('emits DEBUG logs in a non-production build', () => {
    logger.debug('Cat', 'debug visible');
    expect(spies.debug).toHaveBeenCalledTimes(1);
    expect(lastJson(spies.debug).level).toBe('DEBUG');
  });

  it('getLogHistory returns an empty array (persistence disabled)', () => {
    logger.info('Cat', 'msg');
    logger.error('Cat', 'msg2');
    expect(logger.getLogHistory()).toEqual([]);
  });

  it('forMessageStream returns a MessageStreamLogger with context', () => {
    const msl = logger.forMessageStream('chat-1', 'msg-1');
    expect(msl).toBeInstanceOf(MessageStreamLogger);
    msl.info('hi');
    const parsed = lastJson(spies.info);
    expect(parsed.category).toBe('MessageStream');
    expect(parsed.correlation_id).toBe('chat:chat-1|msg:msg-1');
  });
});

describe('MessageStreamLogger correlation id', () => {
  it("is 'connection' with no context", () => {
    new MessageStreamLogger().info('x');
    expect(lastJson(spies.info).correlation_id).toBe('connection');
  });

  it('is chat:<id> with only a chatId', () => {
    new MessageStreamLogger('c1').info('x');
    expect(lastJson(spies.info).correlation_id).toBe('chat:c1');
  });

  it('is msg:<id> with only a messageId', () => {
    new MessageStreamLogger(undefined, 'm1').info('x');
    expect(lastJson(spies.info).correlation_id).toBe('msg:m1');
  });

  it('joins chat and msg with a pipe when both are set', () => {
    new MessageStreamLogger('c1', 'm1').info('x');
    expect(lastJson(spies.info).correlation_id).toBe('chat:c1|msg:m1');
  });

  it('setContext updates only the provided parts and is chainable', () => {
    const msl = new MessageStreamLogger('c1', 'm1');
    expect(msl.setContext(undefined, 'm2')).toBe(msl);
    msl.info('x');
    expect(lastJson(spies.info).correlation_id).toBe('chat:c1|msg:m2');

    msl.setContext('c2');
    msl.info('y');
    expect(lastJson(spies.info).correlation_id).toBe('chat:c2|msg:m2');
  });
});

describe('MessageStreamLogger timer', () => {
  let nowSpy: jest.SpyInstance;

  beforeEach(() => {
    nowSpy = jest.spyOn(performance, 'now');
  });

  it('getElapsedMs is null before startTimer', () => {
    expect(new MessageStreamLogger().getElapsedMs()).toBeNull();
  });

  it('returns rounded elapsed ms after startTimer', () => {
    nowSpy.mockReturnValueOnce(1000); // startTimer
    nowSpy.mockReturnValueOnce(1250.6); // getElapsedMs
    const msl = new MessageStreamLogger();
    expect(msl.startTimer()).toBe(msl);
    expect(msl.getElapsedMs()).toBe(251);
  });

  it('resetTimer clears the timer and is chainable', () => {
    nowSpy.mockReturnValue(500);
    const msl = new MessageStreamLogger().startTimer();
    expect(msl.resetTimer()).toBe(msl);
    expect(msl.getElapsedMs()).toBeNull();
  });
});

describe('MessageStreamLogger.logStateChange', () => {
  it('logs INFO with a "State change" message and states data', () => {
    const msl = new MessageStreamLogger('c1');
    expect(msl.logStateChange('idle', 'streaming', { reason: 'go' })).toBe(
      msl,
    );

    const parsed = lastJson(spies.info);
    expect(parsed.level).toBe('INFO');
    expect(parsed.category).toBe('MessageStream');
    expect(parsed.message).toBe('State change: idle -> streaming');
    expect(parsed.correlation_id).toBe('chat:c1');
    expect(parsed.data.states).toEqual({ from: 'idle', to: 'streaming' });
    expect(parsed.data.reason).toBe('go');
    expect(parsed.data).not.toHaveProperty('elapsedMs');
  });

  it('includes elapsedMs when a timer is running', () => {
    const nowSpy = jest.spyOn(performance, 'now');
    nowSpy.mockReturnValueOnce(0).mockReturnValueOnce(42);
    new MessageStreamLogger().startTimer().logStateChange('a', 'b');

    expect(lastJson(spies.info).data.elapsedMs).toBe(42);
  });
});

describe('MessageStreamLogger.logStreamEvent', () => {
  it.each(['start', 'update', 'complete'] as const)(
    "logs INFO 'Stream %s' for non-error events",
    (event) => {
      const msl = new MessageStreamLogger('c1', 'm1');
      expect(msl.logStreamEvent(event, { tokens: 3 })).toBe(msl);

      const parsed = lastJson(spies.info);
      expect(parsed.level).toBe('INFO');
      expect(parsed.message).toBe(`Stream ${event}`);
      expect(parsed.data).toEqual({ tokens: 3 });
      expect(spies.error).not.toHaveBeenCalled();
    },
  );

  it("logs ERROR to console.error for the 'error' event", () => {
    new MessageStreamLogger().logStreamEvent('error', { code: 500 });

    const parsed = lastJson(spies.error);
    expect(parsed.level).toBe('ERROR');
    expect(parsed.message).toBe('Stream error');
    expect(parsed.data).toEqual({ code: 500 });
    expect(spies.info).not.toHaveBeenCalled();
  });

  it('includes elapsedMs in event data when timing', () => {
    const nowSpy = jest.spyOn(performance, 'now');
    nowSpy.mockReturnValueOnce(100).mockReturnValueOnce(175);
    new MessageStreamLogger().startTimer().logStreamEvent('complete');

    expect(lastJson(spies.info).data.elapsedMs).toBe(75);
  });
});

describe('production log level filtering', () => {
  afterEach(() => {
    jest.dontMock('@/lib/env');
  });

  it('suppresses DEBUG but still emits INFO+ when isProductionBuild', () => {
    jest.isolateModules(() => {
      jest.doMock('@/lib/env', () => ({ env: { isProductionBuild: true } }));
      const prodLogger = require('@/lib/logging/logger').default;

      prodLogger.debug('Cat', 'hidden in prod');
      expect(spies.debug).not.toHaveBeenCalled();

      prodLogger.info('Cat', 'shown in prod');
      expect(spies.info).toHaveBeenCalledTimes(1);
      expect(lastJson(spies.info).message).toBe('shown in prod');

      prodLogger.warn('Cat', 'warn shown');
      expect(spies.warn).toHaveBeenCalledTimes(1);
      prodLogger.error('Cat', 'error shown');
      expect(spies.error).toHaveBeenCalledTimes(1);
    });
  });
});

describe('MessageStreamLogger level methods', () => {
  it.each([
    ['debug' as const, 'DEBUG'],
    ['info' as const, 'INFO'],
    ['warn' as const, 'WARN'],
    ['error' as const, 'ERROR'],
  ])(
    '%s logs at %s with the instance correlation id and returns this',
    (method, label) => {
      const msl = new MessageStreamLogger('cX');
      expect(msl[method]('the message', { k: 'v' })).toBe(msl);

      const parsed = lastJson(spies[method]);
      expect(parsed.level).toBe(label);
      expect(parsed.category).toBe('MessageStream');
      expect(parsed.message).toBe('the message');
      expect(parsed.data).toEqual({ k: 'v' });
      expect(parsed.correlation_id).toBe('chat:cX');
    },
  );
});
