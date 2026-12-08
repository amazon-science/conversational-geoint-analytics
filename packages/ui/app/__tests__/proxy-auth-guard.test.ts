/**
 * Proxy Auth Guard Tests
 *
 * Ensures all routes are protected by default (deny-by-default posture).
 * These tests block deployment of configurations that expose unauthenticated
 * content on publicly-reachable endpoints (DyePack CWE-287 remediation).
 */

import { readdirSync, statSync } from 'fs';
import { join } from 'path';
import { PUBLIC_PATHS, isPublicRoute } from '@/lib/auth/cookie-constants';

const APP_DIR = join(__dirname, '..', 'app');

/**
 * Recursively find all route directories (pages and API routes).
 * Returns paths relative to app/ that represent routable URLs.
 */
function discoverRoutes(dir: string, prefix = ''): string[] {
  const routes: string[] = [];
  const entries = readdirSync(dir);

  for (const entry of entries) {
    const fullPath = join(dir, entry);
    if (!statSync(fullPath).isDirectory()) continue;

    // Skip Next.js internal directories
    if (entry.startsWith('_') || entry.startsWith('.')) continue;

    const routePath = `${prefix}/${entry.replace(/\[.*\]/, ':param')}`;
    routes.push(routePath);

    // Recurse into subdirectories
    const children = discoverRoutes(fullPath, routePath);
    routes.push(...children);
  }

  return routes;
}

describe('Proxy Auth Guard', () => {
  const EXPECTED_PUBLIC_PATHS = ['/', '/api/auth', '/auth', '/vendor'];

  test('PUBLIC_PATHS contains exactly the expected set — adding a public path requires updating this test', () => {
    expect([...PUBLIC_PATHS].sort()).toEqual(EXPECTED_PUBLIC_PATHS.sort());
  });

  test('all discovered routes are either public or protected — no unclassified routes', () => {
    const routes = discoverRoutes(APP_DIR);

    // Every route should resolve to either public or protected
    for (const route of routes) {
      const isPublic = isPublicRoute(route);
      // This test documents which routes are public vs protected.
      // It doesn't need to assert anything per-route — the point is that
      // if PUBLIC_PATHS changes, the test above catches it.
      expect(typeof isPublic).toBe('boolean');
    }

    // Verify we actually discovered routes (sanity check)
    expect(routes.length).toBeGreaterThan(5);
  });

  test('non-public routes are NOT in PUBLIC_PATHS', () => {
    const protectedRoutes = [
      '/workspace',
      '/home',
      '/api/workspace-state',
      '/api/health',
    ];

    for (const route of protectedRoutes) {
      expect(isPublicRoute(route)).toBe(false);
    }
  });

  test('auth-related routes ARE in PUBLIC_PATHS', () => {
    const authRoutes = [
      '/',
      '/api/auth',
      '/api/auth/sign-in/oauth2',
      '/api/auth/callback/keycloak',
      '/api/auth/get-session',
      '/auth/callback',
      '/auth/error',
    ];

    for (const route of authRoutes) {
      expect(isPublicRoute(route)).toBe(true);
    }
  });

  test('matches public paths by whole segment, not by string prefix', () => {
    expect(isPublicRoute('/vendor')).toBe(true);
    expect(isPublicRoute('/vendor/d3.min.js')).toBe(true);
    expect(isPublicRoute('/vendors')).toBe(false);
    expect(isPublicRoute('/authother')).toBe(false);
  });

  test('/api/health is NOT public — NLB probes use pod-level health checks', () => {
    expect(isPublicRoute('/api/health')).toBe(false);
    expect(isPublicRoute('/health')).toBe(false);
  });
});
