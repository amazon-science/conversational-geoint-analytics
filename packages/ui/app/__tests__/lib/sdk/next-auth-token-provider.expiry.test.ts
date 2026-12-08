/**
 * Contract under test: NextAuthTokenProvider — the onExpired() re-auth
 * flow and the refresh/error paths not covered by
 * next-auth-token-provider.test.ts.
 *
 * Observable contract (from the TokenProvider interface and call sites):
 * - getToken() resolves the workspace in priority order:
 *   constructor getWorkspace() → useWorkspaceStore.activeWorkspaceId →
 *   "system"; the resolved id is sent as `workspace_id` in the POST body
 *   to /warden/api/v1/token/sessions.
 * - A cached token is reused only while it has MORE than 5 minutes of
 *   life left; tokens expiring within that margin are re-exchanged.
 * - Failures never throw and never poison the provider:
 *   - network errors resolve to null and the next call retries;
 *   - a 2xx response missing access_token/expires_in resolves to null
 *     and is not cached;
 *   - non-401 HTTP errors resolve to null WITHOUT triggering re-auth.
 * - A 401 triggers the full onExpired() flow.
 * - onExpired():
 *   - clears all cached tokens (next getToken() re-exchanges),
 *   - then runs the injected onSessionExpired callback (the app's
 *     session-expired flow — flags and navigation are tested in
 *     __tests__/lib/auth/session-token.test.ts).
 */

import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";

const mockFetch = jest.fn();
global.fetch = mockFetch;

function tokenResponse(token: string, expiresIn = 3600): Response {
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

beforeEach(() => {
  mockFetch.mockReset();
  useWorkspaceStore.getState().clearActiveWorkspace();
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState({}, "", "/");
});

describe("workspace resolution via store fallback", () => {
  it("falls back to the workspace store when no getter is provided", async () => {
    useWorkspaceStore.getState().setActiveWorkspace("ws-from-store", {
      id: "ws-from-store",
      name: "Store WS",
    } as never);
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-store"));

    const provider = new NextAuthTokenProvider();
    const token = await provider.getToken();

    expect(token).toBe("tok-store");
    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-from-store");
  });

  it("uses 'system' when neither getter nor store has a workspace", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-sys"));

    const provider = new NextAuthTokenProvider();
    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("system");
  });

  it("prefers the constructor getter over the store", async () => {
    useWorkspaceStore.getState().setActiveWorkspace("ws-from-store", {
      id: "ws-from-store",
      name: "Store WS",
    } as never);
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-getter"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-from-getter",
    });
    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-from-getter");
  });
});

describe("refresh margin", () => {
  it("re-exchanges a token that expires within the 5-minute margin", async () => {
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

describe("error handling", () => {
  it("resolves to null on network failure and retries on the next call", async () => {
    mockFetch
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(tokenResponse("tok-after-retry"));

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
      .mockResolvedValueOnce(tokenResponse("tok-good"));

    const provider = new TestableProvider({ getWorkspace: () => "ws-bad" });

    await expect(provider.getToken()).resolves.toBeNull();
    // The malformed response must not have been cached as a token.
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

  it("triggers the re-auth flow exactly once on a 401", async () => {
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

describe("onExpired re-auth flow (real implementation)", () => {
  let consoleError: jest.SpyInstance;

  beforeEach(() => {
    // jsdom logs "Not implemented: navigation" when the redirect fires;
    // silence it so test output stays clean.
    consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    consoleError.mockRestore();
  });

  it("runs the injected session-expired flow", async () => {
    const onSessionExpired = jest.fn();
    const provider = new NextAuthTokenProvider({ onSessionExpired });

    await provider.onExpired();

    expect(onSessionExpired).toHaveBeenCalledTimes(1);
  });

  it("clears the token cache so the next getToken re-exchanges", async () => {
    mockFetch
      .mockResolvedValueOnce(tokenResponse("tok-1"))
      .mockResolvedValueOnce(tokenResponse("tok-2"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-1",
    });

    expect(await provider.getToken()).toBe("tok-1");
    // Cached: no extra fetch.
    expect(await provider.getToken()).toBe("tok-1");
    expect(mockFetch).toHaveBeenCalledTimes(1);

    await provider.onExpired();

    expect(await provider.getToken()).toBe("tok-2");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("clears caches for ALL workspaces, not just the active one", async () => {
    mockFetch
      .mockResolvedValueOnce(tokenResponse("a-1"))
      .mockResolvedValueOnce(tokenResponse("b-1"))
      .mockResolvedValueOnce(tokenResponse("a-2"))
      .mockResolvedValueOnce(tokenResponse("b-2"));

    let active = "ws-a";
    const provider = new NextAuthTokenProvider({
      getWorkspace: () => active,
    });

    expect(await provider.getToken()).toBe("a-1");
    active = "ws-b";
    expect(await provider.getToken()).toBe("b-1");

    await provider.onExpired();

    active = "ws-a";
    expect(await provider.getToken()).toBe("a-2");
    active = "ws-b";
    expect(await provider.getToken()).toBe("b-2");
    expect(mockFetch).toHaveBeenCalledTimes(4);
  });

  it("runs the full onExpired flow when the exchange returns 401", async () => {
    window.history.pushState({}, "", "/deep/link");
    window.localStorage.setItem("lastOAuthProvider", "cognito");
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: "expired" }),
    } as Response);

    const onSessionExpired = jest.fn();
    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-401",
      onSessionExpired,
    });

    await expect(provider.getToken()).resolves.toBeNull();

    expect(onSessionExpired).toHaveBeenCalledTimes(1);
  });
});
