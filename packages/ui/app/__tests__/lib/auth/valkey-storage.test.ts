/**
 * CONTRACT under test: lib/auth/valkey-storage.ts
 *
 * Exports:
 *  - class ValkeySecondaryStorage(keyPrefix = 'better_auth:')
 *      initialize(): idempotent, single-flight (concurrent callers share one
 *        connection attempt); on failure the promise rejects and a later call
 *        retries from scratch.
 *      connection resolution: VALKEY_URL || VALKEY_HOST || 'valkey:6379';
 *        supports 'host:port' and 'proto://host[:port]' forms; port defaults
 *        to 6379; TLS enabled for rediss:// URLs and auto-enabled for hosts
 *        containing '.serverless.' or '.cache.amazonaws.com'.
 *      connection strategy: tries GlideClusterClient first; on failure falls
 *        back to GlideClient (single instance); if both fail, initialize
 *        rejects with the single-instance error.
 *      get(key): prefixes key, JSON-parses stored value when possible,
 *        returns null for missing keys.
 *      getAndDelete(key): prefixes key, atomically reads and deletes via
 *        GETDEL, JSON-parses the returned value; propagates client errors.
 *      set(key, value, ttl?): prefixes key; applies expire only when ttl > 0.
 *      delete(key): prefixes key, deletes.
 *      close(): closes and drops the client; subsequent ops on a closed
 *        instance reject with 'Valkey client not initialized'.
 *  - createValkeyStorage(keyPrefix?): async factory returning a
 *    SecondaryStorage-shaped { get, set, delete, getAndDelete, increment }
 *    bound to a module-level singleton ValkeySecondaryStorage (only one
 *    client connection is ever created regardless of how many times the
 *    factory is called).
 *
 * This file complements lib/auth/__tests__/valkey-session-invalidation.test.ts
 * which covers the happy-path get/set/delete prefixing; here we cover
 * initialization concurrency, fallback/error paths, close(), env parsing,
 * and the createValkeyStorage singleton factory.
 */

import {
  describe,
  expect,
  it,
  jest,
  beforeEach,
  afterEach,
} from '@jest/globals';

interface GlideMockHandles {
  clientMock: {
    get: jest.Mock;
    getdel: jest.Mock;
    set: jest.Mock;
    del: jest.Mock;
    expire: jest.Mock;
    incr: jest.Mock;
    close: jest.Mock;
  };
  clusterCreate: jest.Mock;
  singleCreate: jest.Mock;
}

/** Install a fresh @valkey/valkey-glide mock and return its handles. */
function installGlideMock(): GlideMockHandles {
  const clientMock = {
    get: jest.fn(),
    getdel: jest.fn(),
    set: jest.fn(),
    del: jest.fn(),
    expire: jest.fn(),
    incr: jest.fn(),
    close: jest.fn(),
  };
  const clusterCreate = jest.fn(async (_config: unknown) => clientMock);
  const singleCreate = jest.fn(async (_config: unknown) => clientMock);

  jest.doMock('@valkey/valkey-glide', () => ({
    GlideClusterClient: { createClient: clusterCreate },
    GlideClient: { createClient: singleCreate },
    ExpireOptions: { HasNoExpiry: 'NX' },
    Logger: { init: jest.fn() },
  }));

  return { clientMock, clusterCreate, singleCreate };
}

function loadModule() {

  return require('@/lib/auth/valkey-storage');
}

describe('ValkeySecondaryStorage (init, fallback, close, env parsing)', () => {
  const savedEnv = { ...process.env };
  let logSpy: jest.SpiedFunction<typeof console.log>;
  let errorSpy: jest.SpiedFunction<typeof console.error>;

  beforeEach(() => {
    jest.resetModules();
    delete process.env.VALKEY_URL;
    delete process.env.VALKEY_HOST;
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    process.env = { ...savedEnv };
    logSpy.mockRestore();
    errorSpy.mockRestore();
    jest.resetModules();
  });

  describe('initialization concurrency and retry', () => {
    it('shares a single in-flight connection between concurrent initialize calls', async () => {
      const { clusterCreate, clientMock } = installGlideMock();
      // Delay resolution so the second initialize observes the in-flight promise
      let release!: () => void;
      clusterCreate.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            release = () => resolve(clientMock);
          }),
      );
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage();

      const p1 = storage.initialize();
      const p2 = storage.initialize();
      release();
      await Promise.all([p1, p2]);

      expect(clusterCreate).toHaveBeenCalledTimes(1);

      // A third call after success is a no-op (still one connection)
      await storage.initialize();
      expect(clusterCreate).toHaveBeenCalledTimes(1);
    });

    it('falls back to single-instance mode when cluster connection fails', async () => {
      const { clusterCreate, singleCreate, clientMock } = installGlideMock();
      clusterCreate.mockRejectedValueOnce(new Error('cluster refused'));
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      await storage.initialize();

      expect(singleCreate).toHaveBeenCalledTimes(1);
      const config = singleCreate.mock.calls[0][0] as any;
      expect(config.addresses).toEqual([{ host: 'valkey', port: 6379 }]);
      expect(config.useTLS).toBe(false);

      // The fallback client actually serves operations
      clientMock.get.mockResolvedValue('42');
      await expect(storage.get('answer')).resolves.toBe(42);
      expect(clientMock.get).toHaveBeenCalledWith('p:answer');
    });

    it('rejects with the single-instance error when both modes fail, then retries cleanly', async () => {
      const { clusterCreate, singleCreate, clientMock } = installGlideMock();
      clusterCreate.mockRejectedValueOnce(new Error('cluster down'));
      singleCreate.mockRejectedValueOnce(new Error('single down'));
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      await expect(storage.initialize()).rejects.toThrow('single down');

      // Failure must reset state so a retry attempts a fresh connection
      await storage.initialize();
      expect(clusterCreate).toHaveBeenCalledTimes(2);

      clientMock.get.mockResolvedValue(null);
      await expect(storage.get('anything')).resolves.toBeNull();
    });

    it('operations trigger lazy initialization when not initialized yet', async () => {
      const { clusterCreate, clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.set.mockResolvedValue('OK');
      clientMock.expire.mockResolvedValue(true);
      await storage.set('k', 'v', 10);

      expect(clusterCreate).toHaveBeenCalledTimes(1);
      expect(clientMock.set).toHaveBeenCalledWith('p:k', 'v');
      expect(clientMock.expire).toHaveBeenCalledWith('p:k', 10);
    });

    it('does not apply an expiration when ttl is 0 or omitted', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');
      clientMock.set.mockResolvedValue('OK');

      await storage.set('no-ttl', 'v');
      await storage.set('zero-ttl', 'v', 0);

      expect(clientMock.expire).not.toHaveBeenCalled();
    });
  });

  describe('getAndDelete()', () => {
    it('atomically reads and deletes a key, JSON-parsing the value', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.getdel.mockResolvedValue('{"u":"1"}');
      await expect(storage.getAndDelete('sess')).resolves.toEqual({ u: '1' });
      expect(clientMock.getdel).toHaveBeenCalledWith('p:sess');
    });

    it('logs and rethrows when the getdel command rejects', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.getdel.mockRejectedValue(new Error('GETDEL failed'));

      await expect(storage.getAndDelete('sess')).rejects.toThrow(
        'GETDEL failed',
      );
      expect(errorSpy).toHaveBeenCalledWith(
        'Failed to get-and-delete key sess from Valkey:',
        expect.any(Error),
      );
    });

    it('fails with "not initialized" when client is closed', async () => {
      const { clientMock: _clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');
      await storage.initialize();
      await storage.close();

      await expect(storage.getAndDelete('k')).rejects.toThrow(
        'Valkey client not initialized',
      );
    });
  });

  describe('close()', () => {
    it('closes the underlying client and makes further ops fail', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');
      await storage.initialize();

      await storage.close();
      expect(clientMock.close).toHaveBeenCalledTimes(1);

      await expect(storage.get('k')).rejects.toThrow(
        'Valkey client not initialized',
      );
      await expect(storage.set('k', 'v')).rejects.toThrow(
        'Valkey client not initialized',
      );
      await expect(storage.delete('k')).rejects.toThrow(
        'Valkey client not initialized',
      );
    });

    it('is a no-op when never initialized', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage();

      await expect(storage.close()).resolves.toBeUndefined();
      expect(clientMock.close).not.toHaveBeenCalled();
    });
  });

  describe('connection string parsing', () => {
    async function initAndGetConfig(): Promise<any> {
      const { clusterCreate } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage();
      await storage.initialize();
      return clusterCreate.mock.calls[0][0];
    }

    it('defaults to valkey:6379 without TLS when no env is set', async () => {
      const config = await initAndGetConfig();
      expect(config.addresses).toEqual([{ host: 'valkey', port: 6379 }]);
      expect(config.useTLS).toBe(false);
      expect(config.clientName).toBe('better-auth-client');
    });

    it('prefers VALKEY_URL over VALKEY_HOST and parses redis:// without TLS', async () => {
      process.env.VALKEY_URL = 'redis://primary.example.com:7000';
      process.env.VALKEY_HOST = 'ignored.example.com:9999';
      const config = await initAndGetConfig();
      expect(config.addresses).toEqual([
        { host: 'primary.example.com', port: 7000 },
      ]);
      expect(config.useTLS).toBe(false);
    });

    it('defaults the port to 6379 when a URL omits it', async () => {
      process.env.VALKEY_URL = 'redis://noport.example.com';
      const config = await initAndGetConfig();
      expect(config.addresses).toEqual([
        { host: 'noport.example.com', port: 6379 },
      ]);
    });

    it('auto-enables TLS for .cache.amazonaws.com hosts in host:port form', async () => {
      process.env.VALKEY_HOST =
        'my-cluster.abc123.use1.cache.amazonaws.com:6379';
      const config = await initAndGetConfig();
      expect(config.useTLS).toBe(true);
      expect(config.addresses[0].host).toBe(
        'my-cluster.abc123.use1.cache.amazonaws.com',
      );
    });
  });

  describe('createValkeyStorage factory (module-level singleton)', () => {
    it('returns a SecondaryStorage interface that delegates with the default prefix', async () => {
      const { clientMock, clusterCreate } = installGlideMock();
      const { createValkeyStorage } = loadModule();

      const iface = await createValkeyStorage();

      clientMock.set.mockResolvedValue('OK');
      clientMock.expire.mockResolvedValue(true);
      await iface.set('sess', '{"u":"1"}', 60);
      expect(clientMock.set).toHaveBeenCalledWith('better_auth:sess', '{"u":"1"}');
      expect(clientMock.expire).toHaveBeenCalledWith('better_auth:sess', 60);

      clientMock.get.mockResolvedValue('{"u":"1"}');
      await expect(iface.get('sess')).resolves.toEqual({ u: '1' });
      expect(clientMock.get).toHaveBeenCalledWith('better_auth:sess');

      clientMock.del.mockResolvedValue(1);
      await iface.delete('sess');
      expect(clientMock.del).toHaveBeenCalledWith(['better_auth:sess']);

      expect(clusterCreate).toHaveBeenCalledTimes(1);
    });

    it('reuses the same underlying instance (and connection) across factory calls', async () => {
      const { clientMock, clusterCreate } = installGlideMock();
      const { createValkeyStorage } = loadModule();

      const a = await createValkeyStorage('first:');
      // Second call passes a different prefix, but the singleton keeps the first
      const b = await createValkeyStorage('second:');

      expect(clusterCreate).toHaveBeenCalledTimes(1);

      clientMock.get.mockResolvedValue('x');
      await a.get('k');
      await b.get('k');
      expect(clientMock.get).toHaveBeenNthCalledWith(1, 'first:k');
      expect(clientMock.get).toHaveBeenNthCalledWith(2, 'first:k');
    });

    it('exposes getAndDelete method that delegates to the underlying storage', async () => {
      const { clientMock } = installGlideMock();
      const { createValkeyStorage } = loadModule();

      const iface = await createValkeyStorage();

      clientMock.getdel.mockResolvedValue('{"u":"1"}');
      await expect(iface.getAndDelete('sess')).resolves.toEqual({ u: '1' });
      expect(clientMock.getdel).toHaveBeenCalledWith('better_auth:sess');
    });

    it('exposes increment method that delegates to the underlying storage', async () => {
      const { clientMock } = installGlideMock();
      const { createValkeyStorage } = loadModule();

      const iface = await createValkeyStorage();

      clientMock.incr = jest.fn().mockResolvedValue(1);
      clientMock.expire.mockResolvedValue(true);
      const count = await iface.increment('rl:key', 60);
      expect(count).toBe(1);
      expect(clientMock.incr).toHaveBeenCalledWith('better_auth:rl:key');
      expect(clientMock.expire).toHaveBeenCalledWith('better_auth:rl:key', 60, {
        expireOption: 'NX',
      });
    });
  });

  describe('increment (rate limiting)', () => {
    it('atomically increments a key and sets TTL with NX on first call', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.incr = jest.fn().mockResolvedValue(1);
      clientMock.expire.mockResolvedValue(true);

      const count = await storage.increment('rate:ip:1.2.3.4', 60);

      expect(count).toBe(1);
      expect(clientMock.incr).toHaveBeenCalledWith('p:rate:ip:1.2.3.4');
      expect(clientMock.expire).toHaveBeenCalledWith('p:rate:ip:1.2.3.4', 60, {
        expireOption: 'NX',
      });
    });

    it('calls expire with NX on subsequent increments (self-healing)', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.incr = jest.fn().mockResolvedValue(5);
      clientMock.expire.mockResolvedValue(false); // NX returns false when TTL exists

      const count = await storage.increment('rate:ip:1.2.3.4', 60);

      expect(count).toBe(5);
      expect(clientMock.incr).toHaveBeenCalledWith('p:rate:ip:1.2.3.4');
      // Expire called with NX — no-op if key already has TTL, self-heals if not
      expect(clientMock.expire).toHaveBeenCalledWith('p:rate:ip:1.2.3.4', 60, {
        expireOption: 'NX',
      });
    });

    it('does not set TTL when window is 0', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.incr = jest.fn().mockResolvedValue(1);
      clientMock.expire.mockResolvedValue(true);

      await storage.increment('rate:ip:1.2.3.4', 0);

      expect(clientMock.expire).not.toHaveBeenCalled();
    });

    it('propagates errors from the incr command', async () => {
      const { clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');

      clientMock.incr = jest.fn().mockRejectedValue(new Error('NOSCRIPT'));

      await expect(storage.increment('key', 10)).rejects.toThrow('NOSCRIPT');
    });

    it('fails with "not initialized" when client is closed', async () => {
      const { clientMock: _clientMock } = installGlideMock();
      const { ValkeySecondaryStorage } = loadModule();
      const storage = new ValkeySecondaryStorage('p:');
      await storage.initialize();
      await storage.close();

      await expect(storage.increment('k', 10)).rejects.toThrow(
        'Valkey client not initialized',
      );
    });
  });
});
