/**
 * Auth utilities — token management, header construction, SSR guard.
 * Domain API calls have moved to @fangorn/core SDK clients.
 */

import { sessionTokenProvider } from '@/lib/auth/session-token';

export const isServer = () => typeof window === 'undefined';

export const getHeaders = async (contentType = 'application/json') => {
  const headers: Record<string, string> = {
    'Content-Type': contentType,
  };

  try {
    const token = await getOrRefreshToken();
    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }
  } catch (error) {
    console.debug('Error getting access token:', error);
  }

  // Include active workspace for downstream service context
  try {
    const { useWorkspaceStore } = await import('@/lib/store/workspace-slice');
    const workspaceId = useWorkspaceStore.getState().activeWorkspaceId;
    if (workspaceId) {
      headers['X-Fangorn-Workspace'] = workspaceId;
    }
  } catch {
    // Workspace store may not be available in all contexts
  }

  return headers;
};

/**
 * Warden execution token for the active workspace.
 *
 * Shares the SDK's token cache, 503 retry and session-expired flow
 * (lib/auth/session-token), so both paths mint each token once.
 */
export function getOrRefreshToken(): Promise<string | null> {
  return sessionTokenProvider.getToken();
}

export const clearTokenCache = () => {
  sessionTokenProvider.clearCache();
};
