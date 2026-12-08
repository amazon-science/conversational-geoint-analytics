import './globals.css';
// Fonts come from npm (not next/font/google) so `next build` needs no internet.
import '@fontsource/ibm-plex-sans/latin-300.css';
import '@fontsource/ibm-plex-sans/latin-400.css';
import '@fontsource/ibm-plex-sans/latin-500.css';
import '@fontsource/ibm-plex-sans/latin-600.css';
import '@fontsource/ibm-plex-sans/latin-700.css';
import '@fontsource/ibm-plex-mono/latin-400.css';
import '@fontsource/ibm-plex-mono/latin-500.css';
import '@fontsource/ibm-plex-mono/latin-600.css';
import type { Metadata } from 'next';
import Script from 'next/script';
import { headers } from 'next/headers';
import { Providers } from './providers';
import { readRuntimeConfig } from '@/lib/runtime-config';
import { ACCESSIBILITY_INIT_SCRIPT } from '@/lib/accessibility/init-script';

export const metadata: Metadata = {
  title: { default: 'Fangorn', template: '%s | Fangorn' },
};

// Force dynamic rendering to ensure CSP nonces are applied per-request
// See: https://nextjs.org/docs/app/guides/content-security-policy
export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

/**
 * Root layout - Server Component
 *
 * This layout is a Server Component to properly handle CSP nonces.
 * The nonce is generated in proxy.ts and passed via the x-nonce header.
 * Client-side providers are wrapped in the Providers component.
 *
 * Using headers() automatically opts into dynamic rendering, and setting
 * dynamic = 'force-dynamic' ensures this is never statically generated.
 */
export default async function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  // Get the nonce from request headers (set by proxy.ts)
  // This call automatically opts into dynamic rendering
  const headersList = await headers();
  const nonce = headersList.get('x-nonce') ?? undefined;

  // Read public config from the running container's environment (not the
  // build-time bundle) and hand it to the client via context. This is what
  // lets a single image work across environments — see lib/runtime-config.ts.
  const runtimeConfig = readRuntimeConfig();

  const isDevelopment = process.env.NODE_ENV === 'development';

  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* Applies saved accessibility preferences before first paint. */}
        <script
          nonce={nonce}
          dangerouslySetInnerHTML={{ __html: ACCESSIBILITY_INIT_SCRIPT }}
        />
        {isDevelopment && process.env.UI_DEV_TOOLS_ENABLED === 'true' && (
          <Script
            src="https://unpkg.com/react-scan/dist/auto.global.js"
            strategy="afterInteractive"
            nonce={nonce}
          />
        )}
      </head>
      <body className="font-sans" suppressHydrationWarning>
        <Providers runtimeConfig={runtimeConfig}>{children}</Providers>
      </body>
    </html>
  );
}
