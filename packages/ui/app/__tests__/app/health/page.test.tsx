/**
 * Contract for app/health/page.tsx (load-balancer health check page):
 *
 * - Default export is a React component that renders synchronously with no
 *   props and no data fetching (must never throw — LB probes depend on it).
 * - Renders a "Health Check" heading (level 1).
 * - Renders a literal "Status: OK" line — this exact text is the health
 *   signal a human or probe greps for.
 * - Renders the current server time as an ISO-8601 string ("Time: <iso>"),
 *   evaluated at render time (not module load time).
 * - Exports Next.js route segment config:
 *   - runtime === 'nodejs' (must not run on edge runtime)
 *   - dynamic === 'force-dynamic' (must never be statically cached, so the
 *     LB always gets a live response)
 */

import { render, screen } from '@testing-library/react';

import HealthPage, { runtime, dynamic } from '@/app/health/page';

describe('HealthPage', () => {
  afterEach(() => {
    jest.useRealTimers();
  });

  it('renders the Health Check heading', () => {
    render(<HealthPage />);
    expect(
      screen.getByRole('heading', { level: 1, name: 'Health Check' })
    ).toBeInTheDocument();
  });

  it('reports status OK', () => {
    render(<HealthPage />);
    expect(screen.getByText('Status: OK')).toBeInTheDocument();
  });

  it('renders the current time as an ISO string evaluated at render time', () => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-07-07T12:34:56.789Z'));

    render(<HealthPage />);

    expect(
      screen.getByText('Time: 2026-07-07T12:34:56.789Z')
    ).toBeInTheDocument();
  });

  it('renders without throwing when called with no props', () => {
    expect(() => render(<HealthPage />)).not.toThrow();
  });

  describe('Next.js route segment config', () => {
    it('forces the nodejs runtime', () => {
      expect(runtime).toBe('nodejs');
    });

    it('forces dynamic rendering so responses are never cached', () => {
      expect(dynamic).toBe('force-dynamic');
    });
  });
});
