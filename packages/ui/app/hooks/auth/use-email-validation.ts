import { useEffect } from 'react';

/**
 * Debounced email validation that detects authentication conflicts when
 * the entered email differs from the current session.
 *
 * Used by the landing page (`components/landing/landing-page.tsx`).
 */
export function useEmailValidation(
  email: string,
  isAuthenticated: boolean,
  user: { email?: string } | null | undefined,
  setAuthConflict: (conflict: boolean) => void,
  setAttemptedEmail: (email: string) => void,
): void {
  useEffect(() => {
    // Only check after user has finished typing (debounce)
    const timeoutId = setTimeout(() => {
      if (email && email.includes('@') && email.length > 5) {
        if (isAuthenticated && user?.email) {
          const normalizedEmail = email.toLowerCase();
          const normalizedUserEmail = user.email.toLowerCase();

          if (normalizedEmail !== normalizedUserEmail) {
            setAuthConflict(true);
            setAttemptedEmail(email);
          } else {
            setAuthConflict(false);
          }
        } else if (email.includes('@') && email.split('@')[1]?.includes('.')) {
          // Only check session if email looks complete (has domain)
          // This catches cases where OIDC cookie exists but app session doesn't
          fetch('/api/auth/get-session', { credentials: 'include' })
            .then((res) => (res.ok ? res.json() : null))
            .then((data) => {
              if (data?.user?.email) {
                const normalizedEmail = email.toLowerCase();
                const normalizedSessionEmail = data.user.email.toLowerCase();

                if (normalizedEmail !== normalizedSessionEmail) {
                  console.log('Session conflict detected:', {
                    entered: normalizedEmail,
                    session: normalizedSessionEmail,
                  });
                  window.location.reload();
                }
              }
            })
            .catch((err) => console.error('Session check error:', err));
        }
      } else {
        setAuthConflict(false);
      }
    }, 500); // Wait 500ms after user stops typing

    // Cleanup function to cancel the timeout if email changes again
    return () => clearTimeout(timeoutId);
  }, [email, isAuthenticated, user, setAuthConflict, setAttemptedEmail]);
}
