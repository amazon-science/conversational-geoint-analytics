/**
 * Contract under test: NextAuthTokenProvider (TokenProvider implementation)
 * — refresh/error paths not covered by next-auth-token-provider.test.ts.
 *
 * Observable contract, derived from the TokenProvider interface and the
 * SDK config call site:
 * - getToken() resolves the workspace in priority order:
 *   constructor getWorkspace() → useWorkspaceStore.activeWorkspaceId →
 *   "system"; the resolved workspace id is sent as `workspace_id` in the
 *   POST body to /warden/api/v1/token/sessions.
 * - A cached token is reused only while it has MORE than 5 minutes of
 *   life left; tokens expiring within the 5-minute margin are refreshed
 *   on the next getToken() call.
 * - Network failures resolve to null (never throw) and do not poison the
 *   provider: a subsequent getToken() retries the exchange.
 * - A 2xx response missing access_token/expires_in resolves to null and
 *   is not cached.
 * - Non-401 HTTP errors (e.g. 500) resolve to null WITHOUT triggering
 *   the onExpired() re-auth flow.
 */

import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";

const mockFetch = jest.fn();
global.fetch = mockFetch;

function tokenResponse(token: string, expiresIn: number): Response {
  return {
    ok: true,
    status: 200,
    json: async () => ({ access_token: token, expires_in: expiresIn }),
  } as Response;
}

/** Subclass that records onExpired instead of redirecting. */
class TestableProvider extends NextAuthTokenProvider {
  expiredCalls = 0;
  async onExpired() {
    this.expiredCalls += 1;
  }
}

describe("NextAuthTokenProvider workspace resolution via store", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    useWorkspaceStore.getState().clearActiveWorkspace();
  });

  afterEach(() => {
    useWorkspaceStore.getState().clearActiveWorkspace();
  });

  it("falls back to the workspace store when no getter is provided", async () => {
    useWorkspaceStore
      .getState()
      .setActiveWorkspace("ws-from-store", {
        id: "ws-from-store",
        name: "Store WS",
      } as never);
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-store", 3600));

    const provider = new NextAuthTokenProvider();
    const token = await provider.getToken();

    expect(token).toBe("tok-store");
    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-from-store");
  });

  it("uses 'system' when neither getter nor store has a workspace", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-sys", 3600));

    const provider = new NextAuthTokenProvider();
    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("system");
  });

  it("prefers the constructor getter over the store", async () => {
    useWorkspaceStore
      .getState()
      .setActiveWorkspace("ws-from-store", {
        id: "ws-from-store",
        name: "Store WS",
      } as never);
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-getter", 3600));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-from-getter",
    });
    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-from-getter");
  });
});

describe("NextAuthTokenProvider refresh margin", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    useWorkspaceStore.getState().clearActiveWorkspace();
  });

  it("refreshes a token that expires within the 5-minute margin", async () => {
    // 200s lifetime < 5-minute margin: cache entry must not be reused.
    mockFetch
      .mockResolvedValueOnce(tokenResponse("short-1", 200))
      .mockResolvedValueOnce(tokenResponse("short-2", 200));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-short",
    });

    expect(await provider.getToken()).toBe("short-1");
    expect(await provider.getToken()).toBe("short-2");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("reuses a token with comfortably more than 5 minutes left", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("long-1", 3600));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-long",
    });

    expect(await provider.getToken()).toBe("long-1");
    expect(await provider.getToken()).toBe("long-1");
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

describe("NextAuthTokenProvider error handling", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    useWorkspaceStore.getState().clearActiveWorkspace();
  });

  it("resolves to null on network failure and retries next call", async () => {
    mockFetch
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(tokenResponse("tok-after-retry", 3600));

    const provider = new TestableProvider({ getWorkspace: () => "ws-net" });

    await expect(provider.getToken()).resolves.toBeNull();
    // The failure must not be cached or leave a stuck in-flight promise.
    await expect(provider.getToken()).resolves.toBe("tok-after-retry");
    expect(provider.expiredCalls).toBe(0);
  });

  it("resolves to null when the response body lacks token fields", async () => {
    mockFetch
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ detail: "no token here" }),
      } as Response)
      .mockResolvedValueOnce(tokenResponse("tok-good", 3600));

    const provider = new TestableProvider({ getWorkspace: () => "ws-bad" });

    await expect(provider.getToken()).resolves.toBeNull();
    // Malformed response must not be cached as a token.
    await expect(provider.getToken()).resolves.toBe("tok-good");
  });

  it("resolves to null on a non-401 HTTP error without re-auth", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({ detail: "boom" }),
    } as Response);

    const provider = new TestableProvider({ getWorkspace: () => "ws-500" });

    await expect(provider.getToken()).resolves.toBeNull();
    expect(provider.expiredCalls).toBe(0);
  });

  it("triggers the re-auth flow only on 401", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: "expired" }),
    } as Response);

    const provider = new TestableProvider({ getWorkspace: () => "ws-401" });

    await expect(provider.getToken()).resolves.toBeNull();
    expect(provider.expiredCalls).toBe(1);
  });
});
