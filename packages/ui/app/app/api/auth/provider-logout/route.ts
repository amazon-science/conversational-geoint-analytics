import { auth } from '@/lib/auth/better-auth-server';
import { getServiceToken } from '@/lib/auth/service-token';
import { getProviderConfig } from '@/lib/auth/providers';
import { headers } from 'next/headers';
import { NextResponse } from 'next/server';

/**
 * Provider logout endpoint
 *
 * Returns the logout URL for the current provider to properly terminate
 * the provider's session (not just the local Better Auth session).
 *
 * This is necessary because providers like Cognito maintain their own
 * sessions that need to be cleared separately.
 */
export async function GET(req: Request) {
  try {
    const session = await auth.api.getSession({
      headers: await headers(),
    });

    if (!session || !session.session) {
      return NextResponse.json({ logoutUrl: null });
    }

    const userId = session.user?.id;
    if (!userId) {
      return NextResponse.json({ logoutUrl: null });
    }

    // Query Warden for user's accounts to determine provider
    const wardenUrl = process.env.WARDEN_URL!;
    const serviceToken = await getServiceToken();
    const accountsResp = await fetch(
      `${wardenUrl}/api/v1/account?user_id=${encodeURIComponent(userId)}`,
      {
        headers: {
          Authorization: `Bearer ${serviceToken}`,
          'Content-Type': 'application/json',
        },
      },
    );

    let providerId = null;
    if (accountsResp.ok) {
      const { accounts } = await accountsResp.json();
      if (accounts && accounts.length > 0) {
        providerId = accounts[0].provider_id;
      }
    }

    if (!providerId) {
      console.log('No provider found for user');
      return NextResponse.json({ logoutUrl: null });
    }

    const providerConfig = getProviderConfig(providerId);
    if (!providerConfig || !providerConfig.getLogoutUrl) {
      console.log(`No logout URL configuration for provider: ${providerId}`);
      return NextResponse.json({ logoutUrl: null });
    }

    // Build the logout redirect URI (where to go after logout)
    const url = new URL(req.url);
    const baseUrl =
      process.env.NEXT_PUBLIC_APP_URL || `${url.protocol}//${url.host}`;
    // Remove trailing slash to match CDK configuration (http://localhost:3000, not http://localhost:3000/)
    const logoutRedirectUri = baseUrl;

    // Fetch id_token_hint for more reliable provider logout
    let idTokenHint: string | undefined;
    try {
      const tokenResp = await fetch(
        `${wardenUrl}/api/v1/user/${encodeURIComponent(userId)}/logout`,
        {
          headers: {
            Authorization: `Bearer ${serviceToken}`,
            'Content-Type': 'application/json',
          },
        },
      );
      if (tokenResp.ok) {
        const { id_token } = await tokenResp.json();
        idTokenHint = id_token || undefined;
      }
    } catch {
      // Proceed without id_token_hint
    }

    const params: any = {
      logoutRedirectUri,
      clientId: process.env[providerConfig.envVars.clientId],
      idTokenHint,
    };

    if (providerConfig.envVars.domain) {
      params.domain = process.env[providerConfig.envVars.domain];
    }
    if (providerConfig.envVars.realm) {
      params.realm = process.env[providerConfig.envVars.realm];
    }

    const logoutUrl = providerConfig.getLogoutUrl(params);

    const logData = {
      timestamp: new Date().toISOString(),
      level: 'info',
      service: 'provider-logout',
      operation: 'logout_url_generated',
      providerId,
      logoutUrl,
    };
    console.log(JSON.stringify(logData));

    return NextResponse.json({ logoutUrl, providerId });
  } catch (error) {
    const errorLog = {
      timestamp: new Date().toISOString(),
      level: 'error',
      service: 'provider-logout',
      operation: 'logout_url_generation_failed',
      error: error instanceof Error ? error.message : String(error),
    };
    console.error(JSON.stringify(errorLog));

    // Return null logout URL on error (fallback to local logout only)
    return NextResponse.json({ logoutUrl: null });
  }
}
