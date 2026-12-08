/**
 * Contract for components/providers/runtime-config-provider.tsx
 *
 * Exports:
 *  - <RuntimeConfigProvider config={PublicRuntimeConfig}> — provides the
 *    server-read public runtime config to the client tree and renders its
 *    children.
 *  - useRuntimeConfig() — returns the config supplied by the nearest
 *    RuntimeConfigProvider; when called OUTSIDE any provider it returns
 *    DEFAULT_RUNTIME_CONFIG (the documented fallback for isolated renders).
 *
 * Observable contract:
 *  1. Children are rendered.
 *  2. useRuntimeConfig() inside the provider returns exactly the `config`
 *     prop object (identity, not a copy) — consumers rely on request-time
 *     values, not build-time defaults.
 *  3. useRuntimeConfig() outside the provider returns DEFAULT_RUNTIME_CONFIG.
 *  4. Nested providers: the nearest provider wins.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';

import {
  RuntimeConfigProvider,
  useRuntimeConfig,
} from '@/components/providers/runtime-config-provider';
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from '@/lib/runtime-config';

let captured: PublicRuntimeConfig | null = null;

function Probe() {
  captured = useRuntimeConfig();
  return (
    <div data-testid="probe">
      {captured.appTitle ?? 'no-title'}:{captured.defaultAuthProvider}
    </div>
  );
}

function makeConfig(over: Partial<PublicRuntimeConfig>): PublicRuntimeConfig {
  return { ...DEFAULT_RUNTIME_CONFIG, ...over };
}

beforeEach(() => {
  captured = null;
});

describe('RuntimeConfigProvider', () => {
  it('renders its children', () => {
    render(
      <RuntimeConfigProvider config={makeConfig({})}>
        <span data-testid="child">hello</span>
      </RuntimeConfigProvider>,
    );
    expect(screen.getByTestId('child')).toHaveTextContent('hello');
  });

  it('provides the exact config object passed as prop to consumers', () => {
    const config = makeConfig({
      appTitle: 'Fangorn Test',
      defaultAuthProvider: 'cognito',
      keycloakUrl: 'http://kc.example',
      showLandingPage: true,
    });
    render(
      <RuntimeConfigProvider config={config}>
        <Probe />
      </RuntimeConfigProvider>,
    );
    // Identity: consumers get the server-injected object, not a default/copy
    expect(captured).toBe(config);
    // And the rendered output reflects the injected values
    expect(screen.getByTestId('probe')).toHaveTextContent(
      'Fangorn Test:cognito',
    );
  });

  it('nearest provider wins for nested providers', () => {
    const outer = makeConfig({ appTitle: 'outer' });
    const inner = makeConfig({ appTitle: 'inner' });
    render(
      <RuntimeConfigProvider config={outer}>
        <RuntimeConfigProvider config={inner}>
          <Probe />
        </RuntimeConfigProvider>
      </RuntimeConfigProvider>,
    );
    expect(captured).toBe(inner);
  });
});

describe('useRuntimeConfig outside a provider', () => {
  it('falls back to DEFAULT_RUNTIME_CONFIG', () => {
    render(<Probe />);
    expect(captured).toBe(DEFAULT_RUNTIME_CONFIG);
    expect(screen.getByTestId('probe')).toHaveTextContent(
      'no-title:keycloak',
    );
  });
});
