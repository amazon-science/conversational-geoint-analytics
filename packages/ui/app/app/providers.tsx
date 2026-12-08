'use client';

import React from 'react';
import { useMemo } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { ThemeProvider } from '@/components/ui/theme-provider';
import { AuthProvider } from '@/hooks/auth';
import { AuthGuard } from '@/components/auth/auth-guard';
import { QueryProvider } from '@/components/providers/query-provider';
import { Toaster } from '@/components/ui/toaster';
import { RegistryProvider } from '@/components/providers/registry-provider';
import { PluginRegistryProvider } from '@/components/providers/plugin-registry-provider';
import { RenderingProvider } from '@/components/rendering/rendering-context';
import { routerService } from '@/lib/services/router-service';
import { MessageProvider } from '@/components/providers/message-provider';
import { FangornProvider } from '@fangorn/react';
import { createAppFangornConfig } from '@/lib/sdk/config';
import { CommandPalette } from '@/components/command-palette/command-palette';
import { AccessibilityWidget } from '@/components/accessibility/accessibility-widget';
import {
  MAIN_CONTENT_ID,
  SkipLink,
} from '@/components/accessibility/skip-link';
import { useIsMounted } from '@/hooks/use-is-mounted';
import { RuntimeConfigProvider } from '@/components/providers/runtime-config-provider';
// The server-side (proxy.ts) public-route list: the client guard must agree.
import { isPublicRoute } from '@/lib/auth/cookie-constants';
import { AppBanner, AppBannerFooter } from '@/components/app-banner';
import {
  DEFAULT_RUNTIME_CONFIG,
  type PublicRuntimeConfig,
} from '@/lib/runtime-config';

function RouteGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isMounted = useIsMounted();

  if (isPublicRoute(pathname)) {
    return <>{children}</>;
  }

  // Return null until mounted to match server output and prevent
  // React hydration mismatch (error #418). AuthGuard also returns
  // null server-side, so the first client render must do the same.
  if (!isMounted) {
    return null;
  }

  return <AuthGuard>{children}</AuthGuard>;
}

export function Providers({
  children,
  runtimeConfig = DEFAULT_RUNTIME_CONFIG,
}: {
  children: React.ReactNode;
  runtimeConfig?: PublicRuntimeConfig;
}) {
  const router = useRouter();

  routerService.initialize(router);

  // Stable SDK config — only created once
  const fangornConfig = useMemo(() => createAppFangornConfig(), []);

  return (
    <RuntimeConfigProvider config={runtimeConfig}>
      <ThemeProvider attribute="class" defaultTheme="system" enableSystem>
        <QueryProvider>
          <AuthProvider>
            <FangornProvider config={fangornConfig}>
              <PluginRegistryProvider>
                <RegistryProvider>
                  <RenderingProvider>
                    <MessageProvider>
                      <SkipLink />
                      <div className="flex flex-col h-screen">
                        <AppBanner />
                        <main
                          id={MAIN_CONTENT_ID}
                          tabIndex={-1}
                          className="flex-1 overflow-hidden min-h-0 focus:outline-none"
                        >
                          <RouteGuard>{children}</RouteGuard>
                        </main>
                        <AppBannerFooter />
                      </div>
                      <Toaster />
                      <CommandPalette />
                      <AccessibilityWidget />
                    </MessageProvider>
                  </RenderingProvider>
                </RegistryProvider>
              </PluginRegistryProvider>
            </FangornProvider>
          </AuthProvider>
        </QueryProvider>
      </ThemeProvider>
    </RuntimeConfigProvider>
  );
}
