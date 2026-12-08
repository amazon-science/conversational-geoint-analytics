import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";

// Mock fetch globally
const mockFetch = jest.fn();
global.fetch = mockFetch;

function makeTokenResponse(workspaceId: string) {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      access_token: `token-for-${workspaceId}`,
      expires_in: 3600,
      token_type: "Bearer",
      scope: "user",
    }),
  } as Response;
}

describe("NextAuthTokenProvider", () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  it("exchanges a token scoped to the current workspace", async () => {
    mockFetch.mockResolvedValueOnce(makeTokenResponse("ws-abc"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-abc",
    });

    const token = await provider.getToken();

    expect(token).toBe("token-for-ws-abc");
    expect(mockFetch).toHaveBeenCalledWith(
      "/warden/api/v1/token/sessions",
      expect.objectContaining({
        body: JSON.stringify({ workspace_id: "ws-abc", scope: ["user", "read", "write", "execute", "manage"] }),
      }),
    );
  });

  it("requests user, read, write, execute and manage scopes (warden trims to the role)", async () => {
    mockFetch.mockResolvedValueOnce(makeTokenResponse("ws-tools"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-tools",
    });

    await provider.getToken();

    const body = JSON.parse(mockFetch.mock.calls[0][1].body);
    expect(body.scope).toEqual(
      expect.arrayContaining(["user", "read", "write", "execute", "manage"]),
    );
    expect(body.scope).toHaveLength(5);
  });

  it("caches tokens per workspace — no re-fetch on same workspace", async () => {
    mockFetch.mockResolvedValueOnce(makeTokenResponse("ws-abc"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-abc",
    });

    await provider.getToken();
    const token2 = await provider.getToken();

    expect(token2).toBe("token-for-ws-abc");
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("fetches a new token when workspace changes", async () => {
    mockFetch
      .mockResolvedValueOnce(makeTokenResponse("ws-abc"))
      .mockResolvedValueOnce(makeTokenResponse("ws-xyz"));

    let activeWorkspace = "ws-abc";
    const provider = new NextAuthTokenProvider({
      getWorkspace: () => activeWorkspace,
    });

    const tokenA = await provider.getToken();
    expect(tokenA).toBe("token-for-ws-abc");

    // Simulate workspace switch
    activeWorkspace = "ws-xyz";

    const tokenB = await provider.getToken();
    expect(tokenB).toBe("token-for-ws-xyz");
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it("returns cached token for previously visited workspace without re-fetch", async () => {
    mockFetch
      .mockResolvedValueOnce(makeTokenResponse("ws-abc"))
      .mockResolvedValueOnce(makeTokenResponse("ws-xyz"));

    let activeWorkspace = "ws-abc";
    const provider = new NextAuthTokenProvider({
      getWorkspace: () => activeWorkspace,
    });

    await provider.getToken(); // caches ws-abc
    activeWorkspace = "ws-xyz";
    await provider.getToken(); // caches ws-xyz

    // Switch back to ws-abc — should use cache
    activeWorkspace = "ws-abc";
    const token = await provider.getToken();

    expect(token).toBe("token-for-ws-abc");
    expect(mockFetch).toHaveBeenCalledTimes(2); // no third fetch
  });

  it("deduplicates concurrent requests for the same workspace", async () => {
    let resolveToken: (v: Response) => void;
    const pending = new Promise<Response>((r) => { resolveToken = r; });
    mockFetch.mockReturnValueOnce(pending);

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => "ws-abc",
    });

    const p1 = provider.getToken();
    const p2 = provider.getToken();

    resolveToken!(makeTokenResponse("ws-abc"));

    const [t1, t2] = await Promise.all([p1, p2]);
    expect(t1).toBe("token-for-ws-abc");
    expect(t2).toBe("token-for-ws-abc");
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("falls back to 'system' when workspace getter returns null", async () => {
    mockFetch.mockResolvedValueOnce(makeTokenResponse("system"));

    const provider = new NextAuthTokenProvider({
      getWorkspace: () => null,
    });

    const token = await provider.getToken();

    expect(token).toBe("token-for-system");
    expect(mockFetch).toHaveBeenCalledWith(
      "/warden/api/v1/token/sessions",
      expect.objectContaining({
        body: JSON.stringify({ workspace_id: "system", scope: ["user", "read", "write", "execute", "manage"] }),
      }),
    );
  });

  it("clears all caches on 401", async () => {
    mockFetch.mockResolvedValueOnce(makeTokenResponse("ws-abc"));

    // Subclass to prevent window.location redirect in test
    class TestableProvider extends NextAuthTokenProvider {
      expired = false;
      async onExpired() { this.expired = true; }
    }

    const provider = new TestableProvider({
      getWorkspace: () => "ws-abc",
    });

    await provider.getToken();
    expect(mockFetch).toHaveBeenCalledTimes(1);

    // Simulate 401 on next fetch by clearing cache via time advancement
    jest.useFakeTimers();
    jest.advanceTimersByTime(3600 * 1000);

    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: "Invalid or expired session" }),
    } as Response);

    const token = await provider.getToken();
    expect(token).toBeNull();
    expect(provider.expired).toBe(true);

    jest.useRealTimers();
  });
});
