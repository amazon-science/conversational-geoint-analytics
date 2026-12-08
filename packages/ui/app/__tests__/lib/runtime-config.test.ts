import {
  DEFAULT_RUNTIME_CONFIG,
  readRuntimeConfig,
} from '@/lib/runtime-config';

/**
 * readRuntimeConfig() reads NEXT_PUBLIC_* values from process.env at call time.
 * These tests guard the parsing/coercion rules that the single-image runtime
 * config depends on (see lib/runtime-config.ts).
 */
describe('readRuntimeConfig', () => {
  const RUNTIME_KEYS = [
    'NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER',
    'NEXT_PUBLIC_KEYCLOAK_URL',
    'NEXT_PUBLIC_KEYCLOAK_REALM',
    'NEXT_PUBLIC_KEYCLOAK_CLIENT_ID',
    'NEXT_PUBLIC_SHOW_LANDING_PAGE',
    'NEXT_PUBLIC_APP_TITLE',
    'NEXT_PUBLIC_APP_SUBTITLE',
    'NEXT_PUBLIC_GRAFANA_URL',
    'NEXT_PUBLIC_MLFLOW_URL',
    'NEXT_PUBLIC_BASEMAP_STYLE',
    'NEXT_PUBLIC_BASEMAP_STYLE_DARK',
    'NEXT_PUBLIC_TILE_BASE_URL',
    'NEXT_PUBLIC_BANNER_TEXT',
    'NEXT_PUBLIC_BANNER_COLOR',
    'NEXT_PUBLIC_BANNER_FOOTER',
  ] as const;

  let saved: Record<string, string | undefined>;

  beforeEach(() => {
    // Snapshot then clear the runtime keys so each test starts clean.
    saved = {};
    for (const key of RUNTIME_KEYS) {
      saved[key] = process.env[key];
      delete process.env[key];
    }
  });

  afterEach(() => {
    for (const key of RUNTIME_KEYS) {
      if (saved[key] === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = saved[key];
      }
    }
  });

  it('returns defaults when no env vars are set', () => {
    expect(readRuntimeConfig()).toEqual(DEFAULT_RUNTIME_CONFIG);
  });

  it('falls back to the default auth provider when unset', () => {
    expect(readRuntimeConfig().defaultAuthProvider).toBe('keycloak');
  });

  it('reads the default auth provider from the environment', () => {
    process.env.NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER = 'cognito';
    expect(readRuntimeConfig().defaultAuthProvider).toBe('cognito');
  });

  it('treats empty strings as unset (null), not as a value', () => {
    process.env.NEXT_PUBLIC_KEYCLOAK_URL = '';
    process.env.NEXT_PUBLIC_GRAFANA_URL = '';
    const config = readRuntimeConfig();
    expect(config.keycloakUrl).toBeNull();
    expect(config.grafanaUrl).toBeNull();
  });

  it('does not fall back to keycloak when provider is an empty string', () => {
    process.env.NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER = '';
    expect(readRuntimeConfig().defaultAuthProvider).toBe('keycloak');
  });

  it('coerces showLandingPage strictly from the string "true"', () => {
    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'true';
    expect(readRuntimeConfig().showLandingPage).toBe(true);

    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = 'false';
    expect(readRuntimeConfig().showLandingPage).toBe(false);

    process.env.NEXT_PUBLIC_SHOW_LANDING_PAGE = '1';
    expect(readRuntimeConfig().showLandingPage).toBe(false);
  });

  it('maps each public env var onto the typed config', () => {
    process.env.NEXT_PUBLIC_DEFAULT_AUTH_PROVIDER = 'cognito';
    process.env.NEXT_PUBLIC_KEYCLOAK_URL = 'https://kc.example.com';
    process.env.NEXT_PUBLIC_KEYCLOAK_REALM = 'fangorn';
    process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID = 'fangorn-ui';
    process.env.NEXT_PUBLIC_APP_TITLE = 'Fangorn';
    process.env.NEXT_PUBLIC_APP_SUBTITLE = 'Intel analytics';
    process.env.NEXT_PUBLIC_GRAFANA_URL = '/grafana';
    process.env.NEXT_PUBLIC_MLFLOW_URL = '/mlflow';
    process.env.NEXT_PUBLIC_BASEMAP_STYLE = '/styles/light.json';
    process.env.NEXT_PUBLIC_BASEMAP_STYLE_DARK = '/styles/dark.json';
    process.env.NEXT_PUBLIC_TILE_BASE_URL = 'https://tiles.example.com';
    process.env.NEXT_PUBLIC_BANNER_TEXT = 'STAGING';
    process.env.NEXT_PUBLIC_BANNER_COLOR = '#123456';
    process.env.NEXT_PUBLIC_BANNER_FOOTER = 'true';

    expect(readRuntimeConfig()).toEqual({
      defaultAuthProvider: 'cognito',
      keycloakUrl: 'https://kc.example.com',
      keycloakRealm: 'fangorn',
      keycloakClientId: 'fangorn-ui',
      showLandingPage: false,
      appTitle: 'Fangorn',
      appSubtitle: 'Intel analytics',
      grafanaUrl: '/grafana',
      mlflowUrl: '/mlflow',
      basemapStyle: '/styles/light.json',
      basemapStyleDark: '/styles/dark.json',
      tileBaseUrl: 'https://tiles.example.com',
      bannerText: 'STAGING',
      bannerColor: '#123456',
      bannerFooter: true,
    });
  });

  it('defaults the banner text to empty (no banner) when unset', () => {
    expect(readRuntimeConfig().bannerText).toBe('');
  });

  it('leaves the banner color null when unset', () => {
    expect(readRuntimeConfig().bannerColor).toBeNull();
  });

  it('treats empty banner text as unset (no banner)', () => {
    process.env.NEXT_PUBLIC_BANNER_TEXT = '';
    expect(readRuntimeConfig().bannerText).toBe('');
  });

  it('treats an empty banner color as unset (null)', () => {
    process.env.NEXT_PUBLIC_BANNER_COLOR = '';
    expect(readRuntimeConfig().bannerColor).toBeNull();
  });

  it('coerces the footer flag strictly from the string "true"', () => {
    expect(readRuntimeConfig().bannerFooter).toBe(false);

    process.env.NEXT_PUBLIC_BANNER_FOOTER = 'true';
    expect(readRuntimeConfig().bannerFooter).toBe(true);

    process.env.NEXT_PUBLIC_BANNER_FOOTER = '1';
    expect(readRuntimeConfig().bannerFooter).toBe(false);
  });
});
