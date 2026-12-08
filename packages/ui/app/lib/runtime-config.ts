/**
 * Runtime public configuration.
 *
 * Next.js inlines `NEXT_PUBLIC_*` variables into the client bundle at build
 * time, which freezes them to whatever was set when `next build` ran. That
 * breaks single-image deploys: the same container promoted to a different
 * environment (e.g. an air-gapped Keycloak cluster) keeps the build-time
 * values baked in.
 *
 * To get a *single* image that works across environments, the public values
 * that vary by deployment are read from `process.env` at request time in the
 * dynamic root layout (a Server Component) via {@link readRuntimeConfig}, then
 * handed to the browser through React context (see
 * `components/providers/runtime-config-provider.tsx`). Client components read
 * them via `useRuntimeConfig()` instead of `process.env.NEXT_PUBLIC_*`.
 *
 * This mirrors the pattern Next.js documents for runtime environment values:
 * read them on the server during dynamic rendering and provide them to the
 * client yourself.
 */

/**
 * Public, non-secret configuration that varies per deployment environment.
 *
 * Everything here is safe to expose to the browser. Do NOT add secrets — this
 * object is serialized into the HTML response.
 */
export interface PublicRuntimeConfig {
  /** Default auth provider id ("cognito", "keycloak", ...). */
  defaultAuthProvider: string;
  /** Keycloak browser-facing base URL (e.g. http://localhost:8080). */
  keycloakUrl: string | null;
  /** Keycloak realm name. */
  keycloakRealm: string | null;
  /** Keycloak public client id. */
  keycloakClientId: string | null;
  /** Whether the unauthenticated landing page is shown. */
  showLandingPage: boolean;
  /** Application display title. */
  appTitle: string | null;
  /** Optional application subtitle (landing page). */
  appSubtitle: string | null;
  /** Grafana base URL for embedded dashboards. */
  grafanaUrl: string | null;
  /** MLflow base URL for embedded experiment tracking. */
  mlflowUrl: string | null;
  /** Override URL for the light basemap style. */
  basemapStyle: string | null;
  /** Override URL for the dark basemap style. */
  basemapStyleDark: string | null;
  /** Base URL used to rewrite tile/sprite/glyph URLs to a self-hosted mirror. */
  tileBaseUrl: string | null;
  /**
   * Text of the persistent banner (e.g. "DEVELOPMENT", "STAGING"). Empty
   * when unset, which renders no banner. Display-only.
   */
  bannerText: string;
  /**
   * Banner background color (any CSS color, e.g. "#c8102e" or "red"). When
   * unset the banner renders on a neutral gray.
   */
  bannerColor: string | null;
  /** Whether to also render the banner at the bottom of the viewport. */
  bannerFooter: boolean;
}

/** Default config used as a fallback before/without server injection. */
export const DEFAULT_RUNTIME_CONFIG: PublicRuntimeConfig = {
  defaultAuthProvider: 'keycloak',
  keycloakUrl: null,
  keycloakRealm: null,
  keycloakClientId: null,
  showLandingPage: false,
  appTitle: null,
  appSubtitle: null,
  grafanaUrl: null,
  mlflowUrl: null,
  basemapStyle: null,
  basemapStyleDark: null,
  tileBaseUrl: null,
  bannerText: '',
  bannerColor: null,
  bannerFooter: false,
};

/** Normalize an env value: treat empty strings as unset. */
function val(name: string): string | null {
  const v = process.env[name];
  return v && v.length > 0 ? v : null;
}

/**
 * Read the public runtime configuration from `process.env`.
 *
 * MUST be called server-side during dynamic rendering (e.g. in the root
 * layout) so the values reflect the running container's environment rather
 * than the build-time bundle.
 */
export function readRuntimeConfig(): PublicRuntimeConfig {
  return {
    defaultAuthProvider:
      val('NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER') ??
      DEFAULT_RUNTIME_CONFIG.defaultAuthProvider,
    keycloakUrl: val('NEXT_PUBLIC_KEYCLOAK_URL'),
    keycloakRealm: val('NEXT_PUBLIC_KEYCLOAK_REALM'),
    keycloakClientId: val('NEXT_PUBLIC_KEYCLOAK_CLIENT_ID'),
    showLandingPage: process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE === 'true',
    appTitle: val('NEXT_PUBLIC_APP_TITLE'),
    appSubtitle: val('NEXT_PUBLIC_APP_SUBTITLE'),
    grafanaUrl: val('NEXT_PUBLIC_GRAFANA_URL'),
    mlflowUrl: val('NEXT_PUBLIC_MLFLOW_URL'),
    basemapStyle: val('NEXT_PUBLIC_BASEMAP_STYLE'),
    basemapStyleDark: val('NEXT_PUBLIC_BASEMAP_STYLE_DARK'),
    tileBaseUrl: val('NEXT_PUBLIC_TILE_BASE_URL'),
    bannerText: val('NEXT_PUBLIC_BANNER_TEXT') ?? DEFAULT_RUNTIME_CONFIG.bannerText,
    bannerColor: val('NEXT_PUBLIC_BANNER_COLOR'),
    bannerFooter: process.env.NEXT_PUBLIC_BANNER_FOOTER === 'true',
  };
}
