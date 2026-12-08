import { headers } from 'next/headers';
import { auth } from '@/lib/auth/better-auth-server';
import { readHelpImage } from '@/lib/help/content';

/**
 * GET /help/images/{name} — a screenshot from the in-app guide.
 *
 * proxy.ts never runs for `*.png` paths (its matcher skips static assets), so
 * this handler verifies the session itself rather than relying on the proxy's
 * cookie-presence check. No session → 401.
 */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ name: string }> },
): Promise<Response> {
  const session = await auth.api
    .getSession({ headers: await headers() })
    .catch(() => null);
  if (!session?.user) return new Response(null, { status: 401 });

  const { name } = await params;
  const bytes = await readHelpImage(name);
  if (!bytes) return new Response(null, { status: 404 });

  return new Response(new Uint8Array(bytes), {
    headers: {
      'Content-Type': 'image/png',
      'Cache-Control': 'private, max-age=3600',
      'X-Content-Type-Options': 'nosniff',
    },
  });
}
