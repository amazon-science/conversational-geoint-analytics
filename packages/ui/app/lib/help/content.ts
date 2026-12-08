import { promises as fs } from 'node:fs';
import path from 'node:path';

/**
 * Loads the in-app user guide from `content/help/`.
 *
 * The guide is shipped inside the UI image (it's under packages/ui/app, the
 * only directory the image copies), so it works in air-gapped deployments.
 * `docs/user-guide` is a symlink to the same directory, so mkdocs and the app
 * render one source.
 *
 * Server-only: reads the filesystem. Next's standalone server chdirs to its
 * own directory, and next.config.js traces `content/help/**` into the build.
 */

/** URL path the guide's images are served from (see app/help/images). */
export const HELP_IMAGES_PATH = '/help/images';

/** Only plain, flat PNG names, so a request can never escape the directory. */
export const HELP_IMAGE_NAME_RE = /^[a-z0-9][a-z0-9-]*\.png$/;

function helpDir(): string {
  return path.join(process.cwd(), 'content', 'help');
}

/**
 * Read the getting-started guide, with its relative `images/...` links
 * rewritten to the authenticated image route.
 */
export async function readGettingStarted(): Promise<string> {
  const raw = await fs.readFile(path.join(helpDir(), 'getting-started.md'), 'utf8');
  return raw.replace(/\]\(images\//g, `](${HELP_IMAGES_PATH}/`);
}

/**
 * Read one guide image by file name.
 *
 * Returns:
 *   The PNG bytes, or null when the name is not an allowed image name or no
 *   such file exists.
 */
export async function readHelpImage(name: string): Promise<Buffer | null> {
  if (!HELP_IMAGE_NAME_RE.test(name)) return null;
  try {
    return await fs.readFile(path.join(helpDir(), 'images', name));
  } catch {
    return null;
  }
}
