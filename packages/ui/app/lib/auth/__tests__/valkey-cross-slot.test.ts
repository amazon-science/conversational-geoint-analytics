/**
 * Cluster-mode safety of the UI's Valkey storage.
 *
 * Valkey in cluster mode (the local ValkeyCluster) and ElastiCache Serverless
 * reject any command, or batch/transaction, whose keys span hash slots
 * (CROSSSLOT). The storage must therefore issue only single-key commands and
 * never a multi-key one, an MGET/MSET, or an atomic batch over several keys.
 */

import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  jest,
} from '@jest/globals';

type Call = { command: string; args: unknown[] };

const MULTI_KEY_COMMANDS = new Set([
  'mget',
  'mset',
  'msetnx',
  'exec',
  'unlink',
  'rename',
  'sunion',
  'sinter',
  'sdiff',
]);

describe('ValkeySecondaryStorage cluster-mode key usage', () => {
  let calls: Call[];
  let ValkeySecondaryStorage: any;

  beforeEach(() => {
    jest.resetModules();
    calls = [];
    process.env.VALKEY_HOST = 'localhost:6379';

    // A client that records every command and its arguments.
    const recordingClient = () =>
      new Proxy(
        {},
        {
          get: (_target, prop: string) => {
            if (prop === 'then') return undefined;
            return (...args: unknown[]) => {
              calls.push({ command: prop, args });
              if (prop === 'incr') return Promise.resolve(1);
              if (prop === 'get' || prop === 'getdel') {
                return Promise.resolve('{"ok":true}');
              }
              return Promise.resolve('OK');
            };
          },
        },
      );

    jest.doMock('@valkey/valkey-glide', () => ({
      GlideClusterClient: {
        createClient: jest.fn(() => Promise.resolve(recordingClient())),
      },
      GlideClient: {
        createClient: jest.fn(() => Promise.resolve(recordingClient())),
      },
      ExpireOptions: { HasNoExpiry: 'NX' },
      Logger: { init: jest.fn() },
    }));

    ValkeySecondaryStorage =
      jest.requireActual<any>('../valkey-storage').ValkeySecondaryStorage;
  });

  afterEach(() => {
    jest.resetModules();
    delete process.env.VALKEY_HOST;
  });

  it('touches exactly one key per command across every operation', async () => {
    const storage = new ValkeySecondaryStorage('better_auth:');

    await storage.get('session:1');
    await storage.getAndDelete('verification:1');
    await storage.set('session:2', 'value', 60);
    await storage.delete('session:3');
    await storage.increment('rate:1', 10);
    await storage.close();

    const keyed = calls.filter((c) => c.command !== 'close');
    expect(keyed.map((c) => c.command)).toEqual([
      'get',
      'getdel',
      'set',
      'expire',
      'del',
      'incr',
      'expire',
    ]);
    for (const { command, args } of keyed) {
      expect(MULTI_KEY_COMMANDS.has(command)).toBe(false);
      const [keys] = args;
      const keyList = Array.isArray(keys) ? keys : [keys];
      expect({ command, keys: keyList.length }).toEqual({ command, keys: 1 });
      expect(String(keyList[0]).startsWith('better_auth:')).toBe(true);
    }
  });
});
