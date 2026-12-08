/**
 * Contract for lib/help/content.ts, against the real files in content/help/:
 *
 * - readGettingStarted() returns the guide with every relative `images/...`
 *   link rewritten to /help/images/..., and no relative image link left.
 * - Every image the guide references can be read with readHelpImage(), so a
 *   renamed or missing screenshot fails here rather than as a broken image.
 * - readHelpImage() refuses anything but a flat lowercase .png name (no path
 *   separators, no traversal, no other types) and returns null for a missing
 *   file.
 */

import { readGettingStarted, readHelpImage } from '@/lib/help/content';

describe('readGettingStarted', () => {
  it('points every image at the authenticated image route', async () => {
    const md = await readGettingStarted();
    expect(md).toContain('# Getting started with Fangorn');
    expect(md).not.toMatch(/\]\(images\//);
    expect(md).toMatch(/\]\(\/help\/images\/[a-z0-9-]+\.png\)/);
  });

  it('references only images that exist', async () => {
    const md = await readGettingStarted();
    const names = [...md.matchAll(/\]\(\/help\/images\/([^)]+)\)/g)].map((m) => m[1]);
    expect(names.length).toBeGreaterThan(0);
    for (const name of names) {
      expect({ name, found: (await readHelpImage(name)) !== null }).toEqual({
        name,
        found: true,
      });
    }
  });
});

describe('readHelpImage', () => {
  it.each([
    '../getting-started.md',
    '..%2Fgetting-started.png',
    'images/01-workspaces.png',
    '/etc/passwd.png',
    '01-workspaces.PNG',
    '01-workspaces.svg',
    '.hidden.png',
    '',
  ])('refuses %p', async (name) => {
    expect(await readHelpImage(name)).toBeNull();
  });

  it('returns null for a well-formed name with no file', async () => {
    expect(await readHelpImage('does-not-exist.png')).toBeNull();
  });

  it('returns PNG bytes for a real screenshot', async () => {
    const bytes = await readHelpImage('01-workspaces.png');
    expect(bytes?.subarray(1, 4).toString('ascii')).toBe('PNG');
  });
});
