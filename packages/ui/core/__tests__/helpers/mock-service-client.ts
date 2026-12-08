import { vi } from "vitest";
import type { ServiceClient } from "../../src/client/http.js";

/**
 * Create a mock ServiceClient where every method is a vi.fn().
 * Use `.mockResolvedValue()` / `.mockRejectedValue()` on each method
 * to configure per-test behavior.
 */
export function createMockServiceClient(): {
    [K in keyof ServiceClient]: ServiceClient[K] & ReturnType<typeof vi.fn>;
} {
    return {
        get: vi.fn(),
        post: vi.fn(),
        put: vi.fn(),
        patch: vi.fn(),
        delete: vi.fn(),
        fetch: vi.fn(),
    };
}
