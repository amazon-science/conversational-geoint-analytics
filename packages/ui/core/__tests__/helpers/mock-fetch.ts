import { vi } from "vitest";

/**
 * Create a mock Response object.
 */
export function mockResponse(
    body: unknown,
    init: { status?: number; statusText?: string; headers?: Record<string, string> } = {},
): Response {
    const status = init.status ?? 200;
    const ok = status >= 200 && status < 300;
    const json = typeof body === "string" ? body : JSON.stringify(body);
    // Parse string bodies for the default json() mock, but tolerate non-JSON
    // strings (e.g. "" or plain text) so construction never throws — tests that
    // exercise the "body is not JSON" path override json() with mockRejectedValue.
    let parsedJson: unknown = body;
    if (typeof body === "string") {
        try {
            parsedJson = JSON.parse(body);
        } catch {
            parsedJson = undefined;
        }
    }
    return {
        ok,
        status,
        statusText: init.statusText ?? (ok ? "OK" : "Error"),
        headers: new Headers(init.headers),
        json: vi.fn().mockResolvedValue(parsedJson),
        text: vi.fn().mockResolvedValue(json),
        blob: vi.fn().mockResolvedValue(new Blob([json])),
        arrayBuffer: vi.fn().mockResolvedValue(new TextEncoder().encode(json).buffer),
        body: null,
        bodyUsed: false,
        clone: vi.fn(),
        formData: vi.fn(),
        redirected: false,
        type: "basic" as ResponseType,
        url: "",
    } as unknown as Response;
}

/**
 * Install a global fetch mock and return it.
 * Call `fetchMock.mockResolvedValue(mockResponse(...))` in each test.
 */
export function installFetchMock(): ReturnType<typeof vi.fn> {
    const mock = vi.fn();
    vi.stubGlobal("fetch", mock);
    return mock;
}
