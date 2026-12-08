import { describe, it, expect, vi, afterEach } from "vitest";
import { generateUUID } from "../../src/utils/uuid.js";

const UUID_V4 =
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("generateUUID", () => {
    it("returns a v4 UUID in a secure context (crypto.randomUUID available)", () => {
        expect(typeof crypto.randomUUID).toBe("function");
        expect(generateUUID()).toMatch(UUID_V4);
    });

    it("delegates to crypto.randomUUID when available", () => {
        const spy = vi
            .spyOn(crypto, "randomUUID")
            .mockReturnValue("11111111-2222-4333-8444-555555555555");
        expect(generateUUID()).toBe("11111111-2222-4333-8444-555555555555");
        expect(spy).toHaveBeenCalledOnce();
        spy.mockRestore();
    });

    it("returns a v4 UUID in an insecure context (randomUUID undefined)", () => {
        // Browsers on plain-HTTP non-localhost origins (e.g. the review-env
        // ELB URL) expose `crypto` without `randomUUID`. getRandomValues
        // remains available there.
        vi.stubGlobal("crypto", {
            getRandomValues: crypto.getRandomValues.bind(crypto),
        });
        expect((crypto as Partial<Crypto>).randomUUID).toBeUndefined();
        expect(generateUUID()).toMatch(UUID_V4);
    });

    it("fallback produces unique values", () => {
        vi.stubGlobal("crypto", {
            getRandomValues: crypto.getRandomValues.bind(crypto),
        });
        const seen = new Set(Array.from({ length: 1000 }, () => generateUUID()));
        expect(seen.size).toBe(1000);
    });

    it("fallback sets RFC 4122 version and variant bits for any byte input", () => {
        vi.stubGlobal("crypto", {
            // All-0xff bytes would produce version f / variant f if the
            // masking were wrong — the strictest input for the bit logic.
            getRandomValues: (arr: Uint8Array) => {
                arr.fill(0xff);
                return arr;
            },
        });
        expect(generateUUID()).toBe("ffffffff-ffff-4fff-bfff-ffffffffffff");
    });
});
