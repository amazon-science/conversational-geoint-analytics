/**
 * Pluggable token management for FangornClient.
 *
 * The core SDK never knows *how* tokens are obtained — that's the job of a
 * TokenProvider supplied by the consumer (Next.js app, CLI tool, test harness).
 */

/**
 * Implement this interface to supply authentication tokens.
 *
 * Examples:
 *  - NextAuthTokenProvider: exchanges session cookie for access token via /api/auth/exchange-token
 *  - StaticTokenProvider: returns a fixed token (CLI, tests)
 *  - OAuthTokenProvider: manages OAuth refresh flow
 */
export interface TokenProvider {
    /** Return a valid access token, or null if unauthenticated. */
    getToken(): Promise<string | null>;

    /** Called when a 401 is received. Provider should clear caches and re-auth. */
    onExpired?(): Promise<void>;
}

/**
 * Simple static token for scripts, CLIs, and tests.
 */
export class StaticTokenProvider implements TokenProvider {
    constructor(private readonly token: string) {}

    async getToken(): Promise<string> {
        return this.token;
    }
}

/**
 * Caching wrapper around any TokenProvider. Avoids redundant token exchanges
 * by caching the token with a configurable buffer before expiry.
 */
export class CachingTokenProvider implements TokenProvider {
    private cachedToken: string | null = null;
    private expiresAt = 0;
    private refreshPromise: Promise<string | null> | null = null;

    constructor(
        private readonly inner: TokenProvider,
        /** How long to keep the cached token, in ms. Default: 55 minutes. */
        private readonly ttlMs: number = 55 * 60 * 1000,
    ) {}

    async getToken(): Promise<string | null> {
        const now = Date.now();

        if (this.cachedToken && this.expiresAt > now) {
            return this.cachedToken;
        }

        // Deduplicate concurrent refresh calls
        if (this.refreshPromise) {
            return this.refreshPromise;
        }

        this.refreshPromise = this.inner.getToken().then(
            (token) => {
                this.cachedToken = token;
                this.expiresAt = Date.now() + this.ttlMs;
                this.refreshPromise = null;
                return token;
            },
            (err) => {
                this.refreshPromise = null;
                throw err;
            },
        );

        return this.refreshPromise;
    }

    async onExpired(): Promise<void> {
        this.cachedToken = null;
        this.expiresAt = 0;
        this.refreshPromise = null;
        await this.inner.onExpired?.();
    }
}
