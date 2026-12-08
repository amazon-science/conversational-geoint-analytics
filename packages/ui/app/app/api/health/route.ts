import { NextResponse } from 'next/server';
import { env } from '@/lib/env';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

/**
 * Health check endpoint for container health monitoring
 * Returns 200 OK when the application is healthy
 */
export async function GET() {
  try {
    const health = {
      status: 'healthy',
      timestamp: new Date().toISOString(),
      environment: process.env.NODE_ENV || 'development',
      version: process.env.APP_VERSION || 'unknown',
    };

    const checks: Record<string, boolean> = {
      server: true,
    };

    if (env.isProductionBuild) {
      checks['auth_configured'] = !!process.env.JWT_SECRET;

      // Check if at least one auth provider is configured
      checks['auth_provider'] = !!(
        process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID ||
        process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID ||
        process.env.NEXT_PUBLIC_MICROSOFT_CLIENT_ID
      );
    }

    return NextResponse.json(
      {
        ...health,
        checks,
      },
      {
        status: 200,
        headers: {
          'Cache-Control': 'no-cache, no-store, must-revalidate',
        },
      },
    );
  } catch (error) {
    console.error('Health check failed:', error);
    return NextResponse.json(
      {
        status: 'unhealthy',
        error: error instanceof Error ? error.message : 'Unknown error',
        timestamp: new Date().toISOString(),
      },
      {
        status: 503,
        headers: {
          'Cache-Control': 'no-cache, no-store, must-revalidate',
        },
      },
    );
  }
}

// Also support HEAD requests for simpler health checks
export async function HEAD() {
  return new Response(null, { status: 200 });
}
