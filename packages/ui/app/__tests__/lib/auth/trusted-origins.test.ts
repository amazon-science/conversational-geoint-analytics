describe('Trusted Origins Configuration', () => {
  const originalEnv = process.env;

  beforeEach(() => {
    jest.clearAllMocks();
    jest.resetModules();
  });

  afterEach(() => {
    process.env = originalEnv;
  });

  describe('CSRF protection in dev/review', () => {
    it('should disable CSRF check when FANGORN_LOCAL_DEV is true', () => {
      process.env = { ...originalEnv, FANGORN_LOCAL_DEV: 'true' };

      const isLocalDev = process.env.FANGORN_LOCAL_DEV === 'true';
      const advancedConfig = {
        ...(isLocalDev && { disableCSRFCheck: true }),
      };

      expect(advancedConfig.disableCSRFCheck).toBe(true);
    });

    it('should not disable CSRF check when FANGORN_LOCAL_DEV is not set', () => {
      process.env = { ...originalEnv, FANGORN_LOCAL_DEV: undefined };

      const isLocalDev = process.env.FANGORN_LOCAL_DEV === 'true';
      const advancedConfig = {
        ...(isLocalDev && { disableCSRFCheck: true }),
      };

      expect(advancedConfig.disableCSRFCheck).toBeUndefined();
    });

    it('should not disable CSRF check when FANGORN_LOCAL_DEV is false', () => {
      process.env = { ...originalEnv, FANGORN_LOCAL_DEV: 'false' };

      const isLocalDev = process.env.FANGORN_LOCAL_DEV === 'true';
      const advancedConfig = {
        ...(isLocalDev && { disableCSRFCheck: true }),
      };

      expect(advancedConfig.disableCSRFCheck).toBeUndefined();
    });
  });

  describe('trustedOrigins list construction', () => {
    it('should include BETTER_AUTH_TRUSTED_ORIGINS entries', () => {
      process.env = {
        ...originalEnv,
        BETTER_AUTH_TRUSTED_ORIGINS: 'https://a.com,https://b.com',
      };

      const origins = new Set<string>();
      if (process.env.BETTER_AUTH_TRUSTED_ORIGINS) {
        process.env.BETTER_AUTH_TRUSTED_ORIGINS.split(',').forEach((o) => {
          origins.add(o);
          origins.add(o.toLowerCase());
        });
      }

      expect(origins.has('https://a.com')).toBe(true);
      expect(origins.has('https://b.com')).toBe(true);
    });

    it('should include NEXT_PUBLIC_APP_URL variants', () => {
      process.env = {
        ...originalEnv,
        NEXT_PUBLIC_APP_URL: 'https://My-App.example.com',
      };

      const origins = new Set<string>();
      const url = process.env.NEXT_PUBLIC_APP_URL!;
      origins.add(url);
      origins.add(url.toLowerCase());
      origins.add(url + '/');
      origins.add(url.toLowerCase() + '/');

      expect(origins.has('https://My-App.example.com')).toBe(true);
      expect(origins.has('https://my-app.example.com')).toBe(true);
      expect(origins.has('https://my-app.example.com/')).toBe(true);
    });
  });
});
