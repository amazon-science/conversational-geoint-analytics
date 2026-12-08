import { describe, it, expect, vi, afterEach } from "vitest";
import React from "react";
import { render, renderHook } from "@testing-library/react";
import { FangornProvider } from "../../src/provider/fangorn-provider.js";
import { useFangorn } from "../../src/hooks/use-fangorn.js";
import { FangornClient } from "@fangorn/core";

// Stub fetch for FangornClient constructor
vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: vi.fn().mockResolvedValue({}),
}));

afterEach(() => {
    vi.restoreAllMocks();
});

const baseConfig = {
    baseUrl: "http://localhost:3000",
    auth: { token: "test-token" },
};

describe("FangornProvider", () => {
    it("renders children and provides client", () => {
        const { getByText } = render(
            <FangornProvider config={baseConfig}>
                <div>Hello</div>
            </FangornProvider>,
        );
        expect(getByText("Hello")).toBeDefined();
    });

    it("provides a FangornClient via context", () => {
        const wrapper = ({ children }: { children: React.ReactNode }) => (
            <FangornProvider config={baseConfig}>{children}</FangornProvider>
        );
        const { result } = renderHook(() => useFangorn(), { wrapper });
        expect(result.current).toBeInstanceOf(FangornClient);
    });

    it("uses external client when provided", () => {
        const externalClient = new FangornClient(baseConfig);
        const wrapper = ({ children }: { children: React.ReactNode }) => (
            <FangornProvider config={baseConfig} client={externalClient}>
                {children}
            </FangornProvider>
        );
        const { result } = renderHook(() => useFangorn(), { wrapper });
        expect(result.current).toBe(externalClient);
    });

    it("syncs defaultWorkspace to client.workspace", () => {
        const wrapper = ({ children }: { children: React.ReactNode }) => (
            <FangornProvider config={{ ...baseConfig, defaultWorkspace: "ws-sync" }}>
                {children}
            </FangornProvider>
        );
        const { result } = renderHook(() => useFangorn(), { wrapper });
        expect(result.current.workspace).toBe("ws-sync");
    });
});

describe("useFangorn", () => {
    it("throws when used outside FangornProvider", () => {
        expect(() => {
            renderHook(() => useFangorn());
        }).toThrow("must be used within a <FangornProvider>");
    });
});
