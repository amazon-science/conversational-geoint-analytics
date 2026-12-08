import { headers } from 'next/headers';
import { redirect } from 'next/navigation';
import { HelpGuide } from '@/components/help/help-guide';
import { auth } from '@/lib/auth/better-auth-server';
import { readGettingStarted } from '@/lib/help/content';

export const dynamic = 'force-dynamic';

/**
 * /help — the getting-started guide for analysts.
 *
 * Verifies the session server-side (proxy.ts only checks that a session
 * cookie is present) and sends anyone without one back to sign in.
 */
export default async function HelpPage() {
  const session = await auth.api
    .getSession({ headers: await headers() })
    .catch(() => null);
  if (!session?.user) redirect('/');

  const content = await readGettingStarted();
  return <HelpGuide content={content} />;
}
