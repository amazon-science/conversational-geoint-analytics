/**
 * Contract for app/help/page.tsx (HelpPage, a server component):
 *
 * - No valid session (null or a thrown verification) → redirect('/'), and the
 *   guide is never read.
 * - Valid session → renders HelpGuide with the guide content.
 */

jest.mock('next/headers', () => ({
  headers: jest.fn(async () => new Headers()),
}));

jest.mock('next/navigation', () => ({
  redirect: jest.fn(() => {
    throw new Error('NEXT_REDIRECT');
  }),
}));

jest.mock('@/lib/auth/better-auth-server', () => ({
  auth: { api: { getSession: jest.fn() } },
}));

jest.mock('@/lib/help/content', () => ({
  readGettingStarted: jest.fn(async () => '# Getting started with Fangorn'),
}));

jest.mock('@/components/help/help-guide', () => ({
  HelpGuide: () => null,
}));

// jsdom lacks the WHATWG fetch primitives; polyfill them from Next's bundled
// edge-runtime BEFORE loading the module under test.
const webStreams = require('node:stream/web');
for (const name of [
  'ReadableStream',
  'WritableStream',
  'TransformStream',
  'TextEncoderStream',
  'TextDecoderStream',
]) {
  (global as any)[name] = (global as any)[name] ?? (webStreams as any)[name];
}
const primitives = require('next/dist/compiled/@edge-runtime/primitives');
(global as any).Request = (global as any).Request ?? primitives.Request;
(global as any).Response = (global as any).Response ?? primitives.Response;
(global as any).Headers = (global as any).Headers ?? primitives.Headers;

const HelpPage = require('@/app/help/page').default;
const { HelpGuide } = require('@/components/help/help-guide');
const { auth } = require('@/lib/auth/better-auth-server');
const { readGettingStarted } = require('@/lib/help/content');
const { redirect } = require('next/navigation');

const getSession = auth.api.getSession as unknown as jest.Mock;

describe('HelpPage', () => {
  afterEach(() => jest.clearAllMocks());

  it.each([
    ['no session', () => getSession.mockResolvedValue(null)],
    ['verification throws', () => getSession.mockRejectedValue(new Error('x'))],
  ])('redirects to sign-in when %s', async (_label, arrange) => {
    arrange();
    await expect(HelpPage()).rejects.toThrow('NEXT_REDIRECT');
    expect(redirect).toHaveBeenCalledWith('/');
    expect(readGettingStarted).not.toHaveBeenCalled();
  });

  it('renders the guide for a signed-in user', async () => {
    getSession.mockResolvedValue({ user: { id: 'u1' } });
    const element = await HelpPage();
    expect(element.type).toBe(HelpGuide);
    expect(element.props.content).toBe('# Getting started with Fangorn');
  });
});

// Module scope, so these test-local names do not collide across files.
export {};
