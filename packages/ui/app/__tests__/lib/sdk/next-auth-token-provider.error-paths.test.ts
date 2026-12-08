/**
 * Complementary suite for lib/sdk/next-auth-token-provider.ts.
 * (Happy-path caching/dedup is covered by next-auth-token-provider.test.ts;
 * this file covers the workspace-store fallback, expiry buffer, onExpired,
 * and error paths.)
 *
 * Contract under test — NextAuthTokenProvider (implements TokenProvider):
 *
 * getToken():
 *   - Workspace resolution order: the injected getWorkspace() callback,
 *     then the zustand workspace store's activeWorkspaceId, then "system".
 *   - A cached token is reused ONLY while it has more than 5 minutes of
 *     life left; a token expiring sooner is treated as stale and a fresh
 *     exchange is performed.
 *   - POSTs to /warden/api/v1/token/sessions with credentials included.
 *   - Network failure (fetch rejects) => resolves null (never throws), and
 *     the failure is NOT cached — the next call retries the exchange.
 *   - Non-ok, non-401 response (e.g. 500) => resolves null, no redirect,
 *     no cache clearing of other workspaces' tokens.
 *   - 503 (warden failing closed because a dependency it needs is down)
 *     => the exchange is retried, bounded at 2 retries;
 *     a later success returns the token, a persistent 503 resolves null.
 *   - ok response missing access_token/expires_in => resolves null and
 *     caches nothing (next call re-fetches).
 *   - 401 response => clears the whole token cache and invokes onExpired().
 *   - 403 (not a member, or a role that allows none of the scopes; Warden
 *     already grants a viewer the read part of the request) => resolves
 *     null after the single exchange: no retry, no re-auth.
 *
 * onExpired():
 *   - Clears the token cache (subsequent getToken re-exchanges), then runs
 *     the injected onSessionExpired callback — the app's one session-expired
 *     flow (lib/auth/session-token, tested in session-token.test.ts). The
 *     provider itself writes no re-auth flags and does not navigate.
 */

import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import type { Workspace } from "@fangorn/core";

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

function tokenResponse(
  token: string,
  expiresInSeconds = 3600,
): Pick<Response, "ok" | "status" | "json"> {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      access_token: token,
      expires_in: expiresInSeconds,
    }),
  };
}

// jsdom 30 locks window.location; assigning href reports asynchronously via
// console.error ("Not implemented: navigation"). Spy to keep output clean.
let consoleErrorSpy: jest.SpyInstance;
let consoleDebugSpy: jest.SpyInstance;

beforeEach(() => {
  mockFetch.mockReset();
  window.localStorage.clear();
  window.sessionStorage.clear();
  useWorkspaceStore.setState({ activeWorkspaceId: null, activeWorkspace: null });
  consoleErrorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
  consoleDebugSpy = jest.spyOn(console, "debug").mockImplementation(() => {});
});

afterEach(() => {
  consoleErrorSpy.mockRestore();
  consoleDebugSpy.mockRestore();
});

describe("workspace resolution via the zustand store", () => {
  it("uses the store's activeWorkspaceId when no getWorkspace is injected", async () => {
    useWorkspaceStore.setState({
      activeWorkspaceId: "ws-from-store",
      activeWorkspace: { id: "ws-from-store", name: "Store WS" } as Workspace,
    });
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-store"));

    const provider = new NextAuthTokenProvider();
    const token = await provider.getToken();

    expect(token).toBe("tok-store");
    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-from-store");
  });

  it("falls back to 'system' when neither callback nor store has a workspace", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-sys"));

    const provider = new NextAuthTokenProvider();
    const token = await provider.getToken();

    expect(token).toBe("tok-sys");
    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("system");
  });

  it("prefers the injected getWorkspace over the store", async () => {
    useWorkspaceStore.setState({
      activeWorkspaceId: "ws-store",
      activeWorkspace: { id: "ws-store", name: "Store WS" } as Workspace,
    });
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-injected"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-injected",
    });
    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.workspace_id).toBe("ws-injected");
  });
});

describe("expiry buffer", () => {
  it("re-exchanges when the cached token has less than 5 minutes left", async () => {
    // First token lives only 4 minutes — inside the 5-minute buffer, so the
    // cache entry is immediately considered stale.
    mockFetch
      .mockResolvedValueOnce(tokenResponse("short-lived", 4 * 60))
      .mockResolvedValueOnce(tokenResponse("fresh", 3600));

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    expect(await provider.getToken()).toBe("short-lived");
    expect(await provider.getToken()).toBe("fresh");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("reuses a cached token that has comfortably more than 5 minutes left", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("long-lived", 60 * 60));

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    expect(await provider.getToken()).toBe("long-lived");
    expect(await provider.getToken()).toBe("long-lived");
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

describe("exchange error paths", () => {
  it("resolves null (does not throw) when fetch rejects, and retries next call", async () => {
    mockFetch
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(tokenResponse("recovered"));

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await expect(provider.getToken()).resolves.toBeNull();
    // The failure must not be cached — the next call re-attempts and succeeds.
    await expect(provider.getToken()).resolves.toBe("recovered");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("resolves null on a non-401 error response without triggering re-auth", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({ detail: "boom" }),
    } as Response);

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await expect(provider.getToken()).resolves.toBeNull();
    // No redirect/re-auth side-effects for server errors.
    expect(window.sessionStorage.getItem("authExpired")).toBeNull();
  });

  it("resolves null and caches nothing when the response body lacks a token", async () => {
    mockFetch
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ token_type: "Bearer" }), // no access_token
      } as Response)
      .mockResolvedValueOnce(tokenResponse("later"));

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await expect(provider.getToken()).resolves.toBeNull();
    await expect(provider.getToken()).resolves.toBe("later");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("retries a 503 and succeeds, since warden fails closed rather than degrading", async () => {
    // Warden returns 503 when it cannot reach a dependency. Proceeding without
    // a token is wrong; the exchange must be retried.
    mockFetch
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
        json: async () => ({ detail: "retry the exchange" }),
      } as Response)
      .mockResolvedValueOnce(tokenResponse("tok-after-retry"));

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await expect(provider.getToken()).resolves.toBe("tok-after-retry");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("gives up on a persistent 503 with a bounded number of attempts", async () => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({ detail: "retry the exchange" }),
    } as Response);

    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await expect(provider.getToken()).resolves.toBeNull();
    // Initial attempt + 2 retries — bounded, never an unbounded retry loop.
    expect(mockFetch).toHaveBeenCalledTimes(3);
    // A server-side fault is not an auth expiry: no re-auth redirect.
    expect(window.sessionStorage.getItem("authExpired")).toBeNull();
  });

  it.each([
    "Not a member of workspace: ws-a",
    "Role 'viewer' cannot request scopes: ['execute', 'write']",
  ])("does not retry a 403 (%s) — it resolves null without re-auth", async (detail) => {
    mockFetch.mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail }),
    } as Response);
    const onSessionExpired = jest.fn();

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-a",
      onSessionExpired,
    });

    await expect(provider.getToken()).resolves.toBeNull();
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(onSessionExpired).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem("authExpired")).toBeNull();
  });

  it("a 500 for one workspace leaves another workspace's cached token intact", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-a"));
    let active = "ws-a";
    const provider = new NextAuthTokenProvider({ getWorkspace: () => active });

    await provider.getToken(); // cache ws-a

    active = "ws-b";
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({}),
    } as Response);
    await expect(provider.getToken()).resolves.toBeNull();

    // ws-a token still cached — no third fetch.
    active = "ws-a";
    await expect(provider.getToken()).resolves.toBe("tok-a");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });
});

describe("onExpired", () => {
  it("runs the injected session-expired flow after clearing the cache", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-1", 3600));
    let cacheClearedFirst: boolean | null = null;
    const provider: NextAuthTokenProvider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-a",
      onSessionExpired: async () => {
        // The next getToken must re-exchange: the cache is already empty.
        mockFetch.mockResolvedValueOnce(tokenResponse("tok-2", 3600));
        cacheClearedFirst = (await provider.getToken()) === "tok-2";
      },
    });
    await provider.getToken();

    await provider.onExpired();

    expect(cacheClearedFirst).toBe(true);
  });

  it("clears the token cache so the next getToken re-exchanges", async () => {
    mockFetch.mockResolvedValueOnce(tokenResponse("tok-1", 3600));
    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await provider.getToken();
    expect(mockFetch).toHaveBeenCalledTimes(1);

    await provider.onExpired();

    mockFetch.mockResolvedValueOnce(tokenResponse("tok-2", 3600));
    await expect(provider.getToken()).resolves.toBe("tok-2");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("writes no re-auth flags itself — the injected flow owns them", async () => {
    const provider = new NextAuthTokenProvider({ getWorkspace: () => "ws-a" });

    await provider.onExpired();

    expect(window.sessionStorage.getItem("authExpired")).toBeNull();
    expect(window.sessionStorage.getItem("returnUrl")).toBeNull();
  });

  it("a 401 exchange response funnels through the session-expired flow", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: "expired" }),
    } as Response);
    const onSessionExpired = jest.fn();

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-a",
      onSessionExpired,
    });

    await expect(provider.getToken()).resolves.toBeNull();
    expect(onSessionExpired).toHaveBeenCalledTimes(1);
  });
});
