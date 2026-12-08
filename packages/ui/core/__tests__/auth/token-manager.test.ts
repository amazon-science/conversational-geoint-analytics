import { describe, it, expect, vi, beforeEach } from "vitest";
import {
    StaticTokenProvider,
    CachingTokenProvider,
    type TokenProvider,
} from "../../src/auth/token-manager.js";

describe("StaticTokenProvider", () => {
    it("returns the fixed token", async () => {
        const provider = new StaticTokenProvider("my-token");
        expect(await provider.getToken()).toBe("my-token");
    });

    it("returns the same token on subsequent calls", async () => {
        const provider = new StaticTokenProvider("abc");
        expect(await provider.getToken()).toBe("abc");
        expect(await provider.getToken()).toBe("abc");
    });
});

describe("CachingTokenProvider", () => {
    let inner: TokenProvider & { getToken: ReturnType<typeof vi.fn>; onExpired: ReturnType<typeof vi.fn> };

    beforeEach(() => {
        inner = {
            getToken: vi.fn().mockResolvedValue("token-1"),
            onExpired: vi.fn().mockResolvedValue(undefined),
        };
    });

    it("calls inner.getToken on first fetch", async () => {
        const caching = new CachingTokenProvider(inner);
        const token = await caching.getToken();
        expect(token).toBe("token-1");
        expect(inner.getToken).toHaveBeenCalledOnce();
    });

    it("returns cached token within TTL", async () => {
        const caching = new CachingTokenProvider(inner, 60_000);
        await caching.getToken();
        await caching.getToken();
        await caching.getToken();
        expect(inner.getToken).toHaveBeenCalledOnce();
    });

    it("refreshes after TTL expires", async () => {
        vi.useFakeTimers();
        try {
            const caching = new CachingTokenProvider(inner, 1000);
            await caching.getToken();
            expect(inner.getToken).toHaveBeenCalledTimes(1);

            vi.advanceTimersByTime(1001);
            inner.getToken.mockResolvedValue("token-2");
            const token = await caching.getToken();
            expect(token).toBe("token-2");
            expect(inner.getToken).toHaveBeenCalledTimes(2);
        } finally {
            vi.useRealTimers();
        }
    });

    it("deduplicates concurrent refresh calls", async () => {
        let resolveToken: (v: string) => void;
        inner.getToken.mockReturnValue(
            new Promise<string>((r) => { resolveToken = r; }),
        );

        const caching = new CachingTokenProvider(inner);
        const p1 = caching.getToken();
        const p2 = caching.getToken();
        const p3 = caching.getToken();

        resolveToken!("shared-token");
        const [t1, t2, t3] = await Promise.all([p1, p2, p3]);

        expect(t1).toBe("shared-token");
        expect(t2).toBe("shared-token");
        expect(t3).toBe("shared-token");
        expect(inner.getToken).toHaveBeenCalledOnce();
    });

    it("onExpired clears cache", async () => {
        const caching = new CachingTokenProvider(inner, 60_000);
        await caching.getToken();
        expect(inner.getToken).toHaveBeenCalledTimes(1);

        await caching.onExpired();
        inner.getToken.mockResolvedValue("token-refreshed");
        const token = await caching.getToken();
        expect(token).toBe("token-refreshed");
        expect(inner.getToken).toHaveBeenCalledTimes(2);
    });

    it("onExpired chains to inner.onExpired", async () => {
        const caching = new CachingTokenProvider(inner);
        await caching.onExpired();
        expect(inner.onExpired).toHaveBeenCalledOnce();
    });

    it("onExpired tolerates missing inner.onExpired", async () => {
        const noExpired: TokenProvider = {
            getToken: vi.fn().mockResolvedValue("t"),
        };
        const caching = new CachingTokenProvider(noExpired);
        await expect(caching.onExpired()).resolves.toBeUndefined();
    });

    it("re-fetches after onExpired + getToken cycle", async () => {
        const caching = new CachingTokenProvider(inner, 60_000);

        const t1 = await caching.getToken();
        expect(t1).toBe("token-1");

        await caching.onExpired();
        inner.getToken.mockResolvedValue("token-after-expire");
        const t2 = await caching.getToken();
        expect(t2).toBe("token-after-expire");
    });

    it("propagates inner errors and clears refreshPromise", async () => {
        inner.getToken.mockRejectedValue(new Error("auth-failed"));

        const caching = new CachingTokenProvider(inner);
        await expect(caching.getToken()).rejects.toThrow("auth-failed");

        // Should retry on next call (refreshPromise was cleared)
        inner.getToken.mockResolvedValue("recovered-token");
        const token = await caching.getToken();
        expect(token).toBe("recovered-token");
    });
});
