import { QueryClient, QueryCache, MutationCache } from '@tanstack/react-query';
import { ApiError } from '@fangorn/core';
import { handleSessionExpired } from '@/lib/auth/session-token';

/**
 * Global handler for 401 errors from React Query data-fetching.
 *
 * Catches 401s from SDK/API calls that flow through React Query hooks
 * (useQuery, useMutation) so users are not left in a stale-auth state. Runs
 * the app's one session-expired flow, shared with the token exchange and
 * Better-Auth (lib/auth/session-token).
 */
function handleGlobal401(error: unknown): void {
  if (httpStatus(error) === 401) {
    void handleSessionExpired();
  }
}

/**
 * HTTP status off a thrown error, whichever shape the thrower used: the SDK's
 * ApiError puts it on `.status`, axios-style clients nest it under `.response`.
 */
export function httpStatus(error: unknown): number | undefined {
  const e = error as
    | { status?: unknown; response?: { status?: unknown } }
    | null
    | undefined;
  const raw = e?.status ?? e?.response?.status;
  return typeof raw === 'number' ? raw : undefined;
}

export const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: handleGlobal401,
  }),
  mutationCache: new MutationCache({
    onError: handleGlobal401,
  }),
  defaultOptions: {
    queries: {
      // Default stale time of 5 minutes
      staleTime: 5 * 60 * 1000,
      // Default cache time of 10 minutes
      gcTime: 10 * 60 * 1000,
      // Retry failed queries 3 times — but never a "gone" one: re-asking for a
      // row the server says is not there cannot produce a different answer.
      retry: (failureCount: number, error: unknown) =>
        !isGone(error) && failureCount < 3,
      // Don't refetch on window focus by default
      refetchOnWindowFocus: false,
    },
  },
});

/**
 * True when a request failed because the row it names is not there — a 404, or
 * the client's NotFoundError. This is the ONE spelling of "gone"; call it
 * rather than re-reading a status.
 */
export function isGone(error: unknown): boolean {
  if (httpStatus(error) === 404) return true;
  return (error as { name?: unknown } | null | undefined)?.name === 'NotFoundError';
}

/** How often a pane re-checks a row that looks gone. */
export const GONE_RECHECK_MS = 5 * 60 * 1000;

/**
 * `refetchInterval` for a pane polling one row by id.
 *
 * A 404 is not proof of permanent absence — a route flap during a service
 * restart or a workspace-switch race produces one too — so a gone row backs off
 * to a slow re-check instead of stopping dead, which would leave the pane
 * bricked until it is remounted.
 */
export function pollUnlessGone(
  intervalMs: number,
): (query: { state: { error: unknown } }) => number {
  return (query) => (isGone(query.state.error) ? GONE_RECHECK_MS : intervalMs);
}

/**
 * True when a revisioned admin write failed the optimistic-concurrency check.
 * Every such 409 carries `current_revision` in its detail, which tells it
 * apart from the other 409s (a name clash, a built-in delete).
 */
export function isRevisionConflict(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.status !== 409) return false;
  const detail = parseDetail(error.message);
  return typeof detail === 'object' && detail !== null && 'current_revision' in detail;
}

/**
 * A readable message for any write error; the HTTP client JSON-encodes a
 * structured `detail` (a validation list, the conflict object) into it.
 */
export function apiErrorMessage(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  const detail = parseDetail(message);
  if (Array.isArray(detail)) {
    return detail
      .map((item) =>
        typeof item === 'object' && item !== null && 'msg' in item ? String(item.msg) : String(item),
      )
      .join('; ');
  }
  if (typeof detail === 'object' && detail !== null && 'message' in detail) {
    return String(detail.message);
  }
  return message;
}

function parseDetail(message: string): unknown {
  try {
    return JSON.parse(message);
  } catch {
    return message;
  }
}
