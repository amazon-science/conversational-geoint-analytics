import { betterAuth } from 'better-auth';
import { nextCookies } from 'better-auth/next-js';
import { genericOAuth, admin } from 'better-auth/plugins';
import { nanoid } from 'nanoid';
import { wardenAuthAdapter } from './warden-auth-adapter';
import { getServiceToken } from './service-token';
import {
  getNativeProvidersConfig,
  getOidcProvidersConfig,
  getAvailableProviders,
} from './providers';
import { ValkeySecondaryStorage } from './valkey-storage';
import { env } from '@/lib/env';
import {
  SESSION_COOKIE_NAME,
  SESSION_DATA_COOKIE_NAME,
  sessionCookieAttributes,
} from './cookie-constants';

// Warden base URL for server-side role resolution (internal cluster routing)


let authInstance: ReturnType<typeof betterAuth> | null = null;

/**
 * Get or create the Better Auth instance.
 * This is lazy-loaded to avoid requiring environment variables at build time.
 */
function getAuthInstance(): ReturnType<typeof betterAuth> {
  if (authInstance) {
    return authInstance;
  }

  // Optional KMS key for token encryption (for production security)
  const tokenEncryptionKeyArn = process.env.TOKEN_ENCRYPTION_KEY_ARN;

  if (typeof window === 'undefined' && process.env.NODE_ENV !== 'test') {
    if (tokenEncryptionKeyArn) {
      console.log(
        'Token encryption enabled with KMS key:',
        tokenEncryptionKeyArn,
      );
    } else if (process.env.NODE_ENV === 'development') {
      console.warn('WARNING: TOKEN_ENCRYPTION_KEY_ARN not configured');
      console.warn(
        'WARNING: OAuth tokens will be stored in PLAINTEXT in PostgreSQL',
      );
      console.warn(
        'WARNING: This is OK for local development but NOT for production',
      );
    }
  }

  const baseURL =
    process.env.NEXT_PUBLIC_APP_URL ||
    process.env.BETTER_AUTH_URL ||
    (env.requireSecureTransport ? undefined : 'http://localhost:3000');

  const availableProviders = getAvailableProviders();
  const nativeProviders = getNativeProvidersConfig();
  const oidcProviders = getOidcProvidersConfig();

  const trustedOrigins = (() => {
    const origins = new Set<string>();

    if (process.env.BETTER_AUTH_TRUSTED_ORIGINS) {
      process.env.BETTER_AUTH_TRUSTED_ORIGINS.split(',').forEach((o) => {
        origins.add(o);
        origins.add(o.toLowerCase());
      });
    }

    if (process.env.NEXT_PUBLIC_APP_URL) {
      const url = process.env.NEXT_PUBLIC_APP_URL;
      origins.add(url);
      origins.add(url.toLowerCase());
      origins.add(url + '/');
      origins.add(url.toLowerCase() + '/');

      // Extract hostname and add internal ELB variants for AWS deployments
      // ALB health checks and internal routing use the internal ELB hostname
      try {
        const urlObj = new URL(url);
        const hostname = urlObj.hostname;
        const hostnameLower = hostname.toLowerCase();

        // If this looks like an ELB hostname, add both HTTP and HTTPS variants
        // Add both original case and lowercase since DNS is case-insensitive
        // but Origin headers may preserve the original case from the request
        if (
          hostname.includes('.elb.amazonaws.com') ||
          hostnameLower.includes('.elb.amazonaws.com')
        ) {
          origins.add(`https://${hostname}`);
          origins.add(`https://${hostname}/`);
          origins.add(`http://${hostname}`);
          origins.add(`http://${hostname}/`);

          origins.add(`https://${hostnameLower}`);
          origins.add(`https://${hostnameLower}/`);
          origins.add(`http://${hostnameLower}`);
          origins.add(`http://${hostnameLower}/`);
        }
      } catch (_e) {
        // Ignore URL parsing errors
      }
    }

    if (!env.requireSecureTransport) {
      origins.add('http://localhost:3000');
      origins.add('http://localhost:3000/');
    }

    return Array.from(origins).filter(Boolean);
  })();

  if (typeof window === 'undefined') {
    console.log('[AUTH CONFIG] Server-side Better Auth configuration:', {
      providersCount: availableProviders.length,
      nativeProviders: Object.keys(nativeProviders),
      oidcProviders: oidcProviders.length,
      baseURL: baseURL || 'not set (will be auto-detected)',
      appUrl: process.env.NEXT_PUBLIC_APP_URL || 'not set',
      nodeEnv: process.env.NODE_ENV,
      trustedOrigins: trustedOrigins,
    });
  }

  // Initialize Valkey storage for secondary storage (rate limiting, etc.)
  const valkeyStorage = new ValkeySecondaryStorage('auth:');

  authInstance = betterAuth({
    // Explicitly set base URL to ensure correct callback URLs in production
    ...(baseURL ? { baseURL } : {}),

    // All auth models route through Warden API (user, session, account, verification)
    database: wardenAuthAdapter({
      wardenUrl: process.env.WARDEN_URL!,
      getServiceToken,
    }),

    // Account configuration - allow automatic account creation and linking
    account: {
      accountLinking: {
        enabled: true, // Enable account linking
        trustedProviders: ['cognito', 'keycloak'], // Auto-link these providers
      },
    },

    // Secondary storage using Valkey/ElastiCache for rate limiting and caching
    secondaryStorage: {
      get: async (key: string) => {
        // Initialize on first use to avoid startup race conditions
        return await valkeyStorage.get(key);
      },
      getAndDelete: async (key: string) => {
        return await valkeyStorage.getAndDelete(key);
      },
      set: async (key: string, value: string, ttl?: number) => {
        return await valkeyStorage.set(key, value, ttl);
      },
      delete: async (key: string) => {
        return await valkeyStorage.delete(key);
      },
      // Required by better-auth v1.7+ for secondary-storage rate limiting.
      // Atomically increments a counter and returns the new value.
      increment: async (key: string, window: number) => {
        return await valkeyStorage.increment(key, window);
      },
    },

    session: {
      expiresIn: 60 * 60 * 24 * 7, // 7 days in seconds
      updateAge: 60 * 60 * 24, // Update session if older than 1 day
      storeSessionInDatabase: true,
      cookieCache: {
        enabled: true,
        maxAge: 5 * 60,
        strategy: 'jwe',
      },
      additionalFields: {
        accessToken: {
          type: 'string',
          required: false,
          returned: false,
        },
        idToken: {
          type: 'string',
          required: false,
          returned: false,
        },
      },
    },

    // Use JWT secret from environment - required
    // Production deployments use AWS Secrets Manager (provisioned by CDK)
    secret: (() => {
      const secret = process.env.JWT_SECRET;
      if (!secret) {
        throw new Error('JWT_SECRET must be configured');
      }
      // Block known development secrets in real production
      if (
        env.requireSecureTransport &&
        (secret.includes('dev-secret') ||
          secret.includes('do-not-use-in-production') ||
          secret.length < 32)
      ) {
        throw new Error(
          'Production requires a secure JWT_SECRET from AWS Secrets Manager',
        );
      }
      return secret;
    })(),

    // Configure cookies for Next.js and OAuth providers
    plugins: [
      nextCookies(),
      // Admin plugin for role-based access control
      admin({
        defaultRole: 'user',
        adminRoles: ['admin'],
      }),
      // Generic OAuth plugin for OIDC providers (Keycloak, custom OIDC, etc.)
      ...(oidcProviders.length > 0
        ? [
            genericOAuth({
              config: oidcProviders,
            }),
          ]
        : []),
    ],

    // Role resolution happens as a side-effect of account create/update in Warden.
    // No hook needed — Better-Auth's adapter calls POST /account on every OAuth
    // callback, and Warden resolves the role from the ID token automatically.

    // Native providers (Cognito, Microsoft, etc.) configured from registry
    socialProviders: nativeProviders,

    // Configure trusted origins - accept both runtime domain and localhost
    // Note: DNS is case-insensitive but Better-Auth does exact string matching
    trustedOrigins: trustedOrigins.length > 0 ? trustedOrigins : undefined,

    advanced: {
      // In dev/review envs, disable CSRF origin checking — NLB IPs are dynamic
      ...(env.allowInsecureTransport && { disableCSRFCheck: true }),
      database: {
        generateId: () => {
          // Use nanoid with alphanumeric characters, consistent with backend
          return nanoid(21);
        },
      },
      // Handle IP addresses correctly when behind CloudFront/ALB
      ipAddress: {
        // CloudFront sets X-Forwarded-For header
        ipAddressHeaders: ['x-forwarded-for', 'cf-connecting-ip'],
      },
      cookiePrefix: 'fangorn',
      // Use __Secure- prefix in production for enhanced security
      useSecureCookies: env.requireSecureTransport,
      crossSubDomainCookies: {
        enabled: false,
      },
      cookies: {
        session_token: {
          name: SESSION_COOKIE_NAME,
          attributes: sessionCookieAttributes(),
        },
        session_data: {
          name: SESSION_DATA_COOKIE_NAME,
          attributes: sessionCookieAttributes(),
        },
      },
    },

    emailAndPassword: {
      enabled: false, // Disable since we're using OAuth
    },

    // Rate limiting with stricter controls for auth endpoints
    rateLimit: {
      enabled: true,
      window: 60, // 1 minute window
      max: 100, // General rate limit
      storage: 'secondary-storage', // Use Valkey/ElastiCache via secondary storage
      customRules: {
        // Sign-in attempts: 5 per minute per IP (as per security requirements).
        // Relaxed in test-helper environments: the E2E suite's parallel
        // workers each drive an unauthenticated sign-in redirect and would
        // trip the shared-IP limit (the counter persists in Valkey).
        '/sign-in/*': {
          window: 60,
          max: env.enableTestHelpers ? 60 : 5,
        },
        // OAuth callbacks: 20 per minute per IP
        '/callback/*': {
          window: 60,
          max: 20,
        },
        // More permissive for session checks
        '/get-session': {
          window: 60,
          max: 200,
        },
      },
    },
  }) as unknown as ReturnType<typeof betterAuth>;

  if (process.env.NODE_ENV === 'development' && typeof window === 'undefined') {
    console.log('Better-Auth instance created successfully:', {
      providersCount: availableProviders.length,
      nativeProvidersCount: Object.keys(nativeProviders).length,
      oidcProvidersCount: oidcProviders.length,
      adapter: 'warden',
      tokenEncryptionEnabled: !!tokenEncryptionKeyArn,
    });
  }

  return authInstance;
}

/**
 * Export a proxy that lazy-loads the auth instance.
 * This ensures environment variables are only validated at runtime.
 */
export const auth = new Proxy({} as ReturnType<typeof betterAuth>, {
  get(_target, prop) {
    const instance = getAuthInstance();
    return Reflect.get(instance, prop);
  },
  has(_target, prop) {
    const instance = getAuthInstance();
    return Reflect.has(instance, prop);
  },
  ownKeys(_target) {
    const instance = getAuthInstance();
    return Reflect.ownKeys(instance);
  },
  getOwnPropertyDescriptor(_target, prop) {
    const instance = getAuthInstance();
    return Reflect.getOwnPropertyDescriptor(instance, prop);
  },
});

export type Auth = ReturnType<typeof betterAuth>;
