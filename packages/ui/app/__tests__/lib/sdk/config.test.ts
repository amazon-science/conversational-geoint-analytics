/**
 * Contract for lib/sdk/config.ts (createAppFangornConfig):
 *
 * - Returns a FangornConfig object whose `baseUrl` is the current
 *   window origin when running in a browser (jsdom counts), so all
 *   SDK requests route through the same Envoy Gateway origin.
 * - `auth` is the app's shared NextAuthTokenProvider (sessionTokenProvider),
 *   the same instance getHeaders() uses, so there is one token cache.
 * - `defaultWorkspace` passes through the optional workspaceId
 *   argument verbatim; it is undefined when no workspace is given.
 * - `onAuthExpired` is an async no-op callback (resolves without
 *   throwing; the token provider itself owns the redirect).
 */

import { createAppFangornConfig } from "@/lib/sdk/config";
import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";
import { sessionTokenProvider } from "@/lib/auth/session-token";

describe("createAppFangornConfig", () => {
  it("uses the current window origin as baseUrl in the browser", () => {
    const config = createAppFangornConfig();

    expect(config.baseUrl).toBe(window.location.origin);
    // jsdom default origin — guards against accidentally hardcoding
    // the SSR fallback in the browser path.
    expect(config.baseUrl).toBe("http://localhost");
  });

  it("provides a NextAuthTokenProvider as the auth provider", () => {
    const config = createAppFangornConfig();

    expect(config.auth).toBeInstanceOf(NextAuthTokenProvider);
    expect(typeof config.auth.getToken).toBe("function");
  });

  it("passes the workspaceId through as defaultWorkspace", () => {
    const config = createAppFangornConfig("ws-1234");

    expect(config.defaultWorkspace).toBe("ws-1234");
  });

  it("leaves defaultWorkspace undefined when no workspace is given", () => {
    const config = createAppFangornConfig();

    expect(config.defaultWorkspace).toBeUndefined();
  });

  it("exposes an onAuthExpired callback that resolves without throwing", async () => {
    const config = createAppFangornConfig();

    expect(typeof config.onAuthExpired).toBe("function");
    await expect(config.onAuthExpired!()).resolves.toBeUndefined();
  });

  it("shares the app's one session token provider across configs", () => {
    const a = createAppFangornConfig("ws-a");
    const b = createAppFangornConfig("ws-b");

    // The provider caches per workspace, so one instance serves every
    // config — and getHeaders() — without minting a token twice.
    expect(a.auth).toBe(sessionTokenProvider);
    expect(b.auth).toBe(sessionTokenProvider);
    expect(a.defaultWorkspace).toBe("ws-a");
    expect(b.defaultWorkspace).toBe("ws-b");
  });
});
