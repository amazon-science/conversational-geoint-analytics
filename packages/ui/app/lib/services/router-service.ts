/**
 * RouterService - A singleton service to provide Next.js navigation outside of React components
 *
 * This service is initialized in a React component with access to the Next.js router.
 * Once initialized, it can be imported and used from any JS/TS file, including utility functions
 * that don't have access to React hooks or components.
 */

import type { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime';

class RouterService {
  private static instance: RouterService;
  private router: AppRouterInstance | null = null;
  private isInitialized = false;

  private constructor() {}

  public static getInstance(): RouterService {
    if (!RouterService.instance) {
      RouterService.instance = new RouterService();
    }
    return RouterService.instance;
  }

  /**
   * This should be called from a React component with access to useRouter()
   */
  public initialize(router: AppRouterInstance): void {
    if (!this.isInitialized) {
      this.router = router;
      this.isInitialized = true;
      console.log('RouterService initialized with Next.js router');
    }
  }

  /**
   * Falls back to window.location if router isn't available
   */
  public navigate(url: string): void {
    if (this.router) {
      try {
        this.router.push(url);
        return;
      } catch (error) {
        console.warn(
          'RouterService failed to navigate with Next.js router',
          error,
        );
        // Fall through to location-based navigation
      }
    } else {
      console.warn(
        'RouterService not initialized, falling back to window.location',
      );
    }

    // Fallback to regular navigation
    if (typeof window !== 'undefined') {
      window.location.href = url;
    }
  }

  /**
   * Navigate to a new URL and replace current history entry
   */
  public replace(url: string): void {
    if (this.router) {
      try {
        this.router.replace(url);
        return;
      } catch (error) {
        console.warn(
          'RouterService failed to replace with Next.js router',
          error,
        );
      }
    }

    if (typeof window !== 'undefined') {
      window.location.replace(url);
    }
  }

  public refresh(): void {
    if (this.router) {
      try {
        this.router.refresh();
        return;
      } catch (error) {
        console.warn(
          'RouterService failed to refresh with Next.js router',
          error,
        );
      }
    }

    if (typeof window !== 'undefined') {
      window.location.reload();
    }
  }

  public isReady(): boolean {
    return this.isInitialized && this.router !== null;
  }
}

export const routerService = RouterService.getInstance();
