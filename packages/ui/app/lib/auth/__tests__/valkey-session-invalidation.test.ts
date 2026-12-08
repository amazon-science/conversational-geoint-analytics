import {
  describe,
  expect,
  it,
  jest,
  beforeEach,
  afterEach,
} from '@jest/globals';

describe('Valkey Session Cache Invalidation', () => {
  // Mock functions that will be used across tests
  const mockDelete = jest.fn();
  const mockSet = jest.fn();
  const mockGet = jest.fn();
  const mockExpire = jest.fn();
  const mockClose = jest.fn();

  let ValkeySecondaryStorage: any;

  beforeEach(() => {
    jest.clearAllMocks();

    // Reset modules to ensure clean state
    jest.resetModules();

    // Set required environment variables
    process.env.VALKEY_HOST = 'localhost:6379';
    process.env.NODE_ENV = 'test';

    // Mock the Valkey/Glide module before importing anything
    jest.doMock('@valkey/valkey-glide', () => ({
      GlideClusterClient: {
        createClient: jest.fn().mockResolvedValue({
          get: mockGet,
          set: mockSet,
          del: mockDelete,
          expire: mockExpire,
          close: mockClose,
        }),
      },
      GlideClient: {
        createClient: jest.fn().mockResolvedValue({
          get: mockGet,
          set: mockSet,
          del: mockDelete,
          expire: mockExpire,
          close: mockClose,
        }),
      },
      Logger: {
        init: jest.fn(),
      },
    }));

    // Now import the module
    const valkeyModule = jest.requireActual('../valkey-storage');
    ValkeySecondaryStorage = valkeyModule.ValkeySecondaryStorage;
  });

  afterEach(() => {
    jest.resetModules();
    jest.restoreAllMocks();
    delete process.env.VALKEY_HOST;
    delete process.env.NODE_ENV;
  });

  describe('ValkeySecondaryStorage Core Functionality', () => {
    it('should initialize with correct prefix and handle get operations', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      // Set up mock response
      mockGet.mockResolvedValue('test-value');

      const result = await storage.get('session:123');

      expect(mockGet).toHaveBeenCalledWith('auth:session:123');
      expect(result).toBe('test-value');
    });

    it('should handle JSON values in get operations', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      // Test JSON parsing
      mockGet.mockResolvedValue('{"userId":"123","role":"admin"}');
      const jsonResult = await storage.get('session:token');
      expect(jsonResult).toEqual({ userId: '123', role: 'admin' });

      // Test plain string
      mockGet.mockResolvedValue('plain-string');
      const stringResult = await storage.get('key');
      expect(stringResult).toBe('plain-string');

      // Test null value
      mockGet.mockResolvedValue(null);
      const nullResult = await storage.get('missing');
      expect(nullResult).toBeNull();

      // Test Buffer to string conversion
      mockGet.mockResolvedValue(Buffer.from('buffer-value'));
      const bufferResult = await storage.get('buffer-key');
      expect(bufferResult).toBe('buffer-value');
    });

    it('should set values with TTL', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockSet.mockResolvedValue('OK');
      mockExpire.mockResolvedValue(1);

      await storage.set('session:123', 'session-data', 3600);

      expect(mockSet).toHaveBeenCalledWith('auth:session:123', 'session-data');
      expect(mockExpire).toHaveBeenCalledWith('auth:session:123', 3600);
    });

    it('should set values without TTL', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockSet.mockResolvedValue('OK');

      await storage.set('permanent:key', 'permanent-value');

      expect(mockSet).toHaveBeenCalledWith(
        'auth:permanent:key',
        'permanent-value',
      );
      expect(mockExpire).not.toHaveBeenCalled();
    });

    it('should delete keys with prefix', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockDelete.mockResolvedValue(1);

      await storage.delete('session:token-123');

      expect(mockDelete).toHaveBeenCalledWith(['auth:session:token-123']);
    });

    it('should handle errors gracefully', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

      // Test get error
      mockGet.mockRejectedValueOnce(new Error('Connection failed'));
      await expect(storage.get('test-key')).rejects.toThrow(
        'Connection failed',
      );

      // Test set error
      mockSet.mockRejectedValueOnce(new Error('Write failed'));
      await expect(storage.set('test-key', 'value')).rejects.toThrow(
        'Write failed',
      );

      // Test delete error
      mockDelete.mockRejectedValueOnce(new Error('Delete failed'));
      await expect(storage.delete('test-key')).rejects.toThrow('Delete failed');

      expect(consoleErrorSpy).toHaveBeenCalled();
      consoleErrorSpy.mockRestore();
    });

    it('should stringify objects when setting values', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockSet.mockResolvedValue('OK');

      const objectValue = { userId: '123', role: 'admin' };
      await storage.set('session:123', objectValue as any);

      expect(mockSet).toHaveBeenCalledWith(
        'auth:session:123',
        JSON.stringify(objectValue),
      );
    });
  });

  describe('Session Cache Invalidation Patterns', () => {
    it('should delete multiple session-related keys as done in logout', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockDelete.mockResolvedValue(1);

      // Simulate what the session delete hook would do
      const sessionToken = 'test-session-token';
      const userId = 'user-123';

      // These are the keys that would be deleted in the actual hook
      const keysToDelete = [
        `session:${sessionToken}`,
        `auth:session:${sessionToken}`,
        `better_auth:session:${sessionToken}`,
        `auth:user:${userId}`,
        `better_auth:user:${userId}`,
      ];

      for (const key of keysToDelete) {
        await storage.delete(key);
      }

      // Verify all keys were deleted with correct prefix
      expect(mockDelete).toHaveBeenCalledTimes(5);
      expect(mockDelete).toHaveBeenNthCalledWith(1, [
        'auth:session:test-session-token',
      ]);
      expect(mockDelete).toHaveBeenNthCalledWith(2, [
        'auth:auth:session:test-session-token',
      ]);
      expect(mockDelete).toHaveBeenNthCalledWith(3, [
        'auth:better_auth:session:test-session-token',
      ]);
      expect(mockDelete).toHaveBeenNthCalledWith(4, [
        'auth:auth:user:user-123',
      ]);
      expect(mockDelete).toHaveBeenNthCalledWith(5, [
        'auth:better_auth:user:user-123',
      ]);
    });

    it('should handle partial failures when deleting multiple keys', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      const consoleErrorSpy = jest.spyOn(console, 'error').mockImplementation();

      // Some deletes succeed, some fail
      mockDelete
        .mockResolvedValueOnce(1) // First key succeeds
        .mockRejectedValueOnce(new Error('Connection lost')) // Second key fails
        .mockResolvedValueOnce(1); // Third key succeeds

      const keysToDelete = ['key1', 'key2', 'key3'];
      const results = [];

      for (const key of keysToDelete) {
        try {
          await storage.delete(key);
          results.push({ key, success: true });
        } catch (error) {
          results.push({ key, success: false, error });
        }
      }

      expect(results).toEqual([
        { key: 'key1', success: true },
        { key: 'key2', success: false, error: expect.any(Error) },
        { key: 'key3', success: true },
      ]);

      consoleErrorSpy.mockRestore();
    });

    it('should simulate session update cache invalidation', async () => {
      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();

      mockDelete.mockResolvedValue(1);

      // Simulate what happens when a session is updated (e.g., role change)
      const sessionToken = 'update-session-token';
      await storage.delete(`session:${sessionToken}`);

      expect(mockDelete).toHaveBeenCalledWith([
        'auth:session:update-session-token',
      ]);

      // Verify the pattern would work with the actual hook
      const sessionData = {
        token: sessionToken,
        userId: 'user-456',
        role: 'admin', // Role was updated
      };

      // Clear the cache as the update hook would
      mockDelete.mockClear();
      await storage.delete(`session:${sessionData.token}`);

      expect(mockDelete).toHaveBeenCalledWith([
        'auth:session:update-session-token',
      ]);
    });
  });

  describe('ElastiCache Configuration', () => {
    it('should detect ElastiCache Serverless endpoints and enable TLS', async () => {
      // Reset module to test with different env
      jest.resetModules();
      process.env.VALKEY_HOST =
        'my-cache.serverless.use1.cache.amazonaws.com:6379';

      // Re-mock
      jest.doMock('@valkey/valkey-glide', () => ({
        GlideClusterClient: {
          createClient: jest.fn().mockImplementation((config) => {
            // Verify TLS is enabled for ElastiCache
            expect(config.useTLS).toBe(true);
            return Promise.resolve({
              get: mockGet,
              set: mockSet,
              del: mockDelete,
              expire: mockExpire,
              close: mockClose,
            });
          }),
        },
        GlideClient: {
          createClient: jest.fn().mockResolvedValue({
            get: mockGet,
            set: mockSet,
            del: mockDelete,
            expire: mockExpire,
            close: mockClose,
          }),
        },
        Logger: {
          init: jest.fn(),
        },
      }));

      const valkeyModule = jest.requireActual('../valkey-storage');
      const ValkeySecondaryStorage = valkeyModule.ValkeySecondaryStorage;

      const consoleSpy = jest.spyOn(console, 'log').mockImplementation();
      const storage = new ValkeySecondaryStorage('auth:');

      await storage.initialize();

      // Check that TLS was enabled in the log
      expect(consoleSpy).toHaveBeenCalledWith(
        expect.stringContaining('TLS: true'),
      );

      consoleSpy.mockRestore();
    });

    it('should handle rediss:// protocol for TLS', async () => {
      jest.resetModules();
      process.env.VALKEY_HOST = 'rediss://secure-cache.example.com:6380';

      jest.doMock('@valkey/valkey-glide', () => ({
        GlideClusterClient: {
          createClient: jest.fn().mockImplementation((config) => {
            expect(config.useTLS).toBe(true);
            expect(config.addresses[0].port).toBe(6380);
            return Promise.resolve({
              get: mockGet,
              set: mockSet,
              del: mockDelete,
              expire: mockExpire,
              close: mockClose,
            });
          }),
        },
        GlideClient: {
          createClient: jest.fn().mockResolvedValue({
            get: mockGet,
            set: mockSet,
            del: mockDelete,
            expire: mockExpire,
            close: mockClose,
          }),
        },
        Logger: {
          init: jest.fn(),
        },
      }));

      const valkeyModule = jest.requireActual('../valkey-storage');
      const ValkeySecondaryStorage = valkeyModule.ValkeySecondaryStorage;

      const storage = new ValkeySecondaryStorage('auth:');
      await storage.initialize();
    });
  });

  describe('Secondary Storage Interface', () => {
    it('should provide a compatible interface for Better Auth', async () => {
      const storage = new ValkeySecondaryStorage('auth:');

      // Initialize storage
      await storage.initialize();

      // Mock successful operations
      mockGet.mockResolvedValue('{"sessionData":"test"}');
      mockSet.mockResolvedValue('OK');
      mockDelete.mockResolvedValue(1);
      mockExpire.mockResolvedValue(1);

      // Test that it matches the SecondaryStorage interface
      expect(typeof storage.get).toBe('function');
      expect(typeof storage.set).toBe('function');
      expect(typeof storage.delete).toBe('function');

      // Test usage as secondary storage
      const testKey = 'rate-limit:user-123';
      const testValue = JSON.stringify({ count: 5, window: Date.now() });

      await storage.set(testKey, testValue, 60);
      expect(mockSet).toHaveBeenCalledWith(`auth:${testKey}`, testValue);

      await storage.get(testKey);
      expect(mockGet).toHaveBeenCalledWith(`auth:${testKey}`);

      await storage.delete(testKey);
      expect(mockDelete).toHaveBeenCalledWith([`auth:${testKey}`]);
    });
  });
});
