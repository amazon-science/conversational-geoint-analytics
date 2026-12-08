/**
 * Contract of app/layout.tsx (RootLayout, async Server Component):
 *
 * - Exports `dynamic = 'force-dynamic'` and `runtime = 'nodejs'` so the
 *   layout is always rendered per-request (CSP nonces require it).
 * - Produces an <html lang="en"> element (with hydration warnings
 *   suppressed) whose <body> wraps `children` in the client `Providers`
 *   component.
 * - Reads the public runtime config from process.env at request time
 *   (via readRuntimeConfig) and passes it to Providers as `runtimeConfig`,
 *   so env values set on the running container (e.g. NEXT_PUBLIC_APP_TITLE,
 *   NEXT_PUBLIC_SHOW_LANDING_PAGE) reach the client.
 * - Dev-tools script (react-scan): included in <head> ONLY when
 *   NODE_ENV === 'development' AND UI_DEV_TOOLS_ENABLED === 'true'; the
 *   script tag carries the CSP nonce taken from the `x-nonce` request
 *   header (undefined when the header is absent).
 *
 * Since React Server Components can't be DOM-rendered under jsdom (they
 * return <html>), assertions inspect the element tree the component
 * returns — that tree IS the server component's output.
 */
import React from 'react';

// Server boundary: next/headers reads the incoming request
let mockHeaderStore = new Map<string, string>();
jest.mock('next/headers', () => ({
  headers: async () => ({
    get: (name: string) => mockHeaderStore.get(name) ?? null,
  }),
}));

// Network boundary: the Better-Auth client is ESM-only and network-backed.
// The layout only passes Providers by reference, so this mock never runs —
// it just keeps jest from parsing better-auth's ESM sources on import.
jest.mock('@/lib/auth/better-auth-client', () => ({
  authClient: { signIn: { social: jest.fn() }, signOut: jest.fn() },
  useSession: () => ({ data: null, isPending: false, error: null }),
}));

import RootLayout, { dynamic, runtime } from '@/app/layout';
import { Providers } from '@/app/providers';

type Element = React.ReactElement<Record<string, unknown>>;

/** Depth-first search of a React element tree for elements matching `pred`. */
function findAll(
  node: React.ReactNode,
  pred: (el: Element) => boolean,
  acc: Element[] = [],
): Element[] {
  if (Array.isArray(node)) {
    node.forEach((child) => findAll(child, pred, acc));
    return acc;
  }
  if (React.isValidElement(node)) {
    const el = node as Element;
    if (pred(el)) acc.push(el);
    findAll(el.props.children as React.ReactNode, pred, acc);
  }
  return acc;
}

function findOne(node: React.ReactNode, pred: (el: Element) => boolean) {
  const matches = findAll(node, pred);
  return matches.length > 0 ? matches[0] : null;
}

const isDevScript = (el: Element) =>
  typeof el.props.src === 'string' &&
  (el.props.src as string).includes('react-scan');

describe('RootLayout', () => {
  const savedEnv = { ...process.env };

  afterEach(() => {
    process.env = { ...savedEnv };
    mockHeaderStore = new Map();
  });

  it('forces dynamic per-request rendering on the nodejs runtime', () => {
    expect(dynamic).toBe('force-dynamic');
    expect(runtime).toBe('nodejs');
  });

  it('renders an <html lang="en"> document with children inside Providers in the body', async () => {
    const tree = await RootLayout({
      children: <div data-testid="page">page</div>,
    });

    expect(tree.type).toBe('html');
    expect(tree.props.lang).toBe('en');
    expect(tree.props.suppressHydrationWarning).toBe(true);

    const body = findOne(tree, (el) => el.type === 'body');
    expect(body).not.toBeNull();

    const providersEl = findOne(body, (el) => el.type === Providers);
    expect(providersEl).not.toBeNull();

    const child = findOne(
      providersEl!.props.children as React.ReactNode,
      (el) => el.props['data-testid'] === 'page',
    );
    expect(child).not.toBeNull();
  });

  it('passes request-time env config through to Providers', async () => {
    process.env.NEXT_PUBLIC_APP_TITLE = 'Env Title';
    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'true';
    process.env.NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER = 'cognito';

    const tree = await RootLayout({ children: <span /> });
    const providersEl = findOne(tree, (el) => el.type === Providers);

    expect(providersEl).not.toBeNull();
    const config = providersEl!.props.runtimeConfig as {
      appTitle: string | null;
      showLandingPage: boolean;
      defaultAuthProvider: string;
    };
    expect(config.appTitle).toBe('Env Title');
    expect(config.showLandingPage).toBe(true);
    expect(config.defaultAuthProvider).toBe('cognito');
  });

  it('omits the dev-tools script outside development', async () => {
    // NODE_ENV is 'test' under jest
    process.env.UI_DEV_TOOLS_ENABLED = 'true';

    const tree = await RootLayout({ children: <span /> });

    expect(findAll(tree, isDevScript)).toHaveLength(0);
  });

  it('omits the dev-tools script in development when UI_DEV_TOOLS_ENABLED is not "true"', async () => {
    process.env = { ...savedEnv, NODE_ENV: 'development' };
    delete process.env.UI_DEV_TOOLS_ENABLED;

    const tree = await RootLayout({ children: <span /> });

    expect(findAll(tree, isDevScript)).toHaveLength(0);
  });

  it('includes the dev-tools script with the request nonce in development with dev tools enabled', async () => {
    process.env = {
      ...savedEnv,
      NODE_ENV: 'development',
      UI_DEV_TOOLS_ENABLED: 'true',
    };
    mockHeaderStore.set('x-nonce', 'nonce-abc-123');

    const tree = await RootLayout({ children: <span /> });

    const scripts = findAll(tree, isDevScript);
    expect(scripts).toHaveLength(1);
    expect(scripts[0].props.nonce).toBe('nonce-abc-123');
    expect(scripts[0].props.strategy).toBe('afterInteractive');
  });

  it('renders the dev-tools script with an undefined nonce when x-nonce is absent', async () => {
    process.env = {
      ...savedEnv,
      NODE_ENV: 'development',
      UI_DEV_TOOLS_ENABLED: 'true',
    };

    const tree = await RootLayout({ children: <span /> });

    const scripts = findAll(tree, isDevScript);
    expect(scripts).toHaveLength(1);
    expect(scripts[0].props.nonce).toBeUndefined();
  });
});
