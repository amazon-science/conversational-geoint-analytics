import { useEffect } from 'react';

/**
 * Auto-triggers re-authentication when arriving at the landing page with
 * a `?reauth=<provider>` query parameter or a stored `reauthProvider` in
 * sessionStorage.
 *
 * Used by the landing page (`components/landing/landing-page.tsx`).
 */
export function useAutoReauth(
  isAuthenticated: boolean,
  signingIn: string | null,
  login: (provider?: string) => void,
  setSigningIn: (provider: string | null) => void,
): void {
  useEffect(() => {
    if (typeof window !== 'undefined') {
      const urlParams = new URLSearchParams(window.location.search);
      let reauthProvider = urlParams.get('reauth');

      // Check if we came here after logout due to OAuth account missing
      if (!reauthProvider && !isAuthenticated && !signingIn) {
        const storedReauthProvider =
          window.sessionStorage.getItem('reauthProvider');
        if (storedReauthProvider) {
          reauthProvider = storedReauthProvider;
          window.sessionStorage.removeItem('reauthProvider');
          // Add a small delay to ensure logout is complete
          setTimeout(() => {
            console.log(
              'Auto-initiating OAuth after logout due to missing OAuth account:',
              reauthProvider,
            );
            setSigningIn(reauthProvider);
            login(reauthProvider || undefined);
          }, 500);
          return;
        }
      }

      if (reauthProvider && !isAuthenticated && !signingIn) {
        const authExpired = window.sessionStorage.getItem('authExpired');
        if (authExpired === 'true') {
          window.sessionStorage.removeItem('authExpired');

          console.log(
            'Auto-initiating OAuth re-authentication for:',
            reauthProvider,
          );
          setSigningIn(reauthProvider);
          login(reauthProvider || undefined);
        }
      }
    }
  }, [isAuthenticated, login, signingIn, setSigningIn]);
}
