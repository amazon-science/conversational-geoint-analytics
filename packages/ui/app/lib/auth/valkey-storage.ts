import 'server-only';
import {
  GlideClusterClient,
  GlideClusterClientConfiguration,
  GlideClient,
  GlideClientConfiguration,
  ExpireOptions,
  Logger,
  type GlideString,
} from '@valkey/valkey-glide';

/**
 * Valkey secondary storage implementation for Better Auth
 * Uses Valkey Glide client for high-performance session and rate limiting storage
 */
export class ValkeySecondaryStorage {
  private client: GlideClusterClient | GlideClient | null = null;
  private keyPrefix: string;
  private initPromise: Promise<void> | null = null;
  private isInitialized = false;
  private isClusterMode = false;

  constructor(keyPrefix = 'better_auth:') {
    this.keyPrefix = keyPrefix;
  }

  /**
   * Initialize the Valkey client connection (singleton pattern)
   */
  async initialize(): Promise<void> {
    if (this.isInitialized && this.client) {
      return;
    }

    // If initialization is in progress, wait for it
    if (this.initPromise) {
      return this.initPromise;
    }

    this.initPromise = this._doInitialize();

    try {
      await this.initPromise;
      this.isInitialized = true;
    } catch (error) {
      this.initPromise = null; // Reset so we can retry
      throw error;
    }
  }

  private async _doInitialize(): Promise<void> {
    // Set logger to ERROR level to reduce noise
    Logger.init('ERROR' as any);

    const valkeyHost = process.env.VALKEY_URL || process.env.VALKEY_HOST || 'valkey:6379';

    // Parse host and port from the connection string (format: "host:port" or "redis://host:port")
    let host: string;
    let port: number;
    let useTLS = false;

    if (valkeyHost.includes('://')) {
      const url = new URL(valkeyHost);
      host = url.hostname || 'valkey';
      port = parseInt(url.port || '6379', 10);
      useTLS = url.protocol === 'rediss:';
    } else {
      const [hostPart, portPart] = valkeyHost.split(':');
      host = hostPart || 'valkey';
      port = parseInt(portPart || '6379', 10);
    }

    // Auto-detect TLS for ElastiCache Serverless endpoints
    // ElastiCache Serverless endpoints contain '.serverless.' in the hostname
    if (
      host.includes('.serverless.') ||
      host.includes('.cache.amazonaws.com')
    ) {
      useTLS = true;
    }

    // Try cluster mode first (for production ElastiCache Serverless)
    try {
      console.log(
        `Connecting to Valkey cluster at ${host}:${port} (TLS: ${useTLS})...`,
      );

      const clusterConfig: GlideClusterClientConfiguration = {
        addresses: [
          {
            host,
            port,
          },
        ],
        clientName: 'better-auth-client',
        useTLS: useTLS,
      };

      this.client = await GlideClusterClient.createClient(clusterConfig);
      this.isClusterMode = true;
      console.log(
        'Valkey secondary storage initialized successfully (cluster mode)',
      );
      return;
    } catch (clusterError) {
      console.log(
        'Cluster connection failed, trying single instance mode:',
        clusterError instanceof Error
          ? clusterError.message
          : String(clusterError),
      );

      // Fall back to single instance mode (for local development)
      try {
        console.log(
          `Connecting to Valkey single instance at ${host}:${port} (TLS: ${useTLS})...`,
        );

        const singleConfig: GlideClientConfiguration = {
          addresses: [
            {
              host,
              port,
            },
          ],
          clientName: 'better-auth-client',
          useTLS: useTLS,
        };

        this.client = await GlideClient.createClient(singleConfig);
        this.isClusterMode = false;
        console.log(
          'Valkey secondary storage initialized successfully (single instance mode)',
        );
        return;
      } catch (singleError) {
        console.error(
          'Failed to initialize Valkey client in both cluster and single modes:',
        );
        console.error(
          'Cluster error:',
          clusterError instanceof Error
            ? clusterError.message
            : String(clusterError),
        );
        console.error(
          'Single instance error:',
          singleError instanceof Error
            ? singleError.message
            : String(singleError),
        );
        throw singleError;
      }
    }
  }

  async get(key: string): Promise<unknown> {
    await this.initialize();

    if (!this.client) {
      throw new Error('Valkey client not initialized');
    }

    try {
      const fullKey = `${this.keyPrefix}${key}`;
      const value = await this.client.get(fullKey);
      return this.decode(value);
    } catch (error) {
      console.error(`Failed to get key ${key} from Valkey:`, error);
      throw error;
    }
  }

  private decode(value: GlideString | null): unknown {
    if (value === null) {
      return null;
    }

    const stringValue = typeof value === 'string' ? value : value.toString();

    try {
      return JSON.parse(stringValue);
    } catch {
      return stringValue;
    }
  }

  async getAndDelete(key: string): Promise<unknown> {
    await this.initialize();

    if (!this.client) {
      throw new Error('Valkey client not initialized');
    }

    try {
      const fullKey = `${this.keyPrefix}${key}`;
      const value = await this.client.getdel(fullKey);
      return this.decode(value);
    } catch (error) {
      console.error(`Failed to get-and-delete key ${key} from Valkey:`, error);
      throw error;
    }
  }

  async set(key: string, value: string, ttl?: number): Promise<void> {
    await this.initialize();

    if (!this.client) {
      throw new Error('Valkey client not initialized');
    }

    try {
      const fullKey = `${this.keyPrefix}${key}`;

      const stringValue =
        typeof value === 'object' ? JSON.stringify(value) : value;

      await this.client.set(fullKey, stringValue);

      // If TTL is specified, set expiration separately
      if (ttl && ttl > 0) {
        await this.client.expire(fullKey, ttl);
      }
    } catch (error) {
      console.error(`Failed to set key ${key} in Valkey:`, error);
      throw error;
    }
  }

  async delete(key: string): Promise<void> {
    await this.initialize();

    if (!this.client) {
      throw new Error('Valkey client not initialized');
    }

    try {
      const fullKey = `${this.keyPrefix}${key}`;
      await this.client.del([fullKey]);
    } catch (error) {
      console.error(`Failed to delete key ${key} from Valkey:`, error);
      throw error;
    }
  }

  /**
   * Atomically increment a counter key and set its TTL (window in seconds).
   * Returns the new counter value after incrementing.
   *
   * Required by better-auth v1.7+ for secondary-storage rate limiting.
   * The rate limiter calls `increment(key, window)` on every request and
   * compares the returned count against the configured max.
   */
  async increment(key: string, window: number): Promise<number> {
    await this.initialize();

    if (!this.client) {
      throw new Error('Valkey client not initialized');
    }

    try {
      const fullKey = `${this.keyPrefix}${key}`;
      // INCR is atomic — creates the key with value 1 if it doesn't exist
      const count = await this.client.incr(fullKey);
      // Set TTL only if the key has none (NX) — starts the window on first hit
      // and self-heals any counter that lost its expiry (crash between incr/expire)
      if (window > 0) {
        await this.client.expire(fullKey, window, {
          expireOption: ExpireOptions.HasNoExpiry,
        });
      }
      return count;
    } catch (error) {
      console.error(`Failed to increment key ${key} in Valkey:`, error);
      throw error;
    }
  }

  async close(): Promise<void> {
    if (this.client) {
      this.client.close();
      this.client = null;
    }
  }
}

let singletonStorage: ValkeySecondaryStorage | null = null;

function getValkeyStorageInstance(keyPrefix?: string): ValkeySecondaryStorage {
  if (!singletonStorage) {
    singletonStorage = new ValkeySecondaryStorage(keyPrefix);
  }
  return singletonStorage;
}

export async function createValkeyStorage(keyPrefix?: string) {
  const storage = getValkeyStorageInstance(keyPrefix);

  await storage.initialize();

  // Each method ensures initialization before operation
  return {
    get: async (key: string) => {
      await storage.initialize();
      return storage.get(key);
    },
    set: async (key: string, value: string, ttl?: number) => {
      await storage.initialize();
      return storage.set(key, value, ttl);
    },
    delete: async (key: string) => {
      await storage.initialize();
      return storage.delete(key);
    },
    getAndDelete: async (key: string) => {
      await storage.initialize();
      return storage.getAndDelete(key);
    },
    increment: async (key: string, window: number) => {
      await storage.initialize();
      return storage.increment(key, window);
    },
  };
}
