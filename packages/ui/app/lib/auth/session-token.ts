/**
 * The app's one session token cache and one session-expired flow.
 *
 * Every token consumer — the SDK client and the legacy `getHeaders()` path —
 * shares `sessionTokenProvider`, so a workspace's token is minted once and a
 * Warden 503 is retried the same way everywhere. Every 401 handler (token
 * exchange, SDK requests, React Query, Better-Auth) funnels into
 * `handleSessionExpired`, so the re-auth flags are written once and nothing
 * wipes them afterwards.
 */

import { NextAuthTokenProvider } from "@/lib/sdk/next-auth-token-provider";

/** Set once the flow has started; a real expiry ends in a full page load. */
let isHandlingExpiry = false;

export const sessionTokenProvider = new NextAuthTokenProvider({
    onSessionExpired: () => handleSessionExpired(),
});

/**
 * Handle an expired session: clear the token cache, record where to return
 * to, sign out, and navigate to the landing page's automatic re-auth.
 *
 * Signing out first guarantees the landing page sees no session, so its
 * `?reauth=<provider>` handling (useAutoReauth) starts a fresh login rather
 * than redirecting back into the app with a dead Warden session. Repeat
 * calls while the flow runs (e.g. the sign-out's own 401) are no-ops. On the
 * landing page itself only the cache is cleared — there is nothing to
 * return to, and navigating would loop.
 */
export async function handleSessionExpired(): Promise<void> {
    sessionTokenProvider.clearCache();
    if (typeof window === "undefined" || isHandlingExpiry) return;
    if (window.location.pathname === "/") return;
    isHandlingExpiry = true;

    let provider = "keycloak";
    try {
        provider = window.localStorage.getItem("lastOAuthProvider") || provider;
        window.sessionStorage.setItem("returnUrl", window.location.pathname);
        window.sessionStorage.setItem("authExpired", "true");
    } catch {
        // Storage denied: re-auth still works, it just won't return here.
    }

    try {
        const { authClient } = await import("@/lib/auth/better-auth-client");
        await authClient.signOut();
    } catch (error) {
        console.debug("Sign-out during session expiry failed:", error);
    }

    window.location.href = `/?reauth=${encodeURIComponent(provider)}`;
}

/** Re-arm the flow between tests (jsdom never completes the navigation). */
export function resetSessionExpiredForTesting(): void {
    isHandlingExpiry = false;
}
