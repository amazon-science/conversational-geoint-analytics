import { defineConfig, devices } from '@playwright/test';

/**
 * Captures the screenshots embedded in content/help/getting-started.md.
 *
 * Not a test suite: it drives a live deployment (real assistant, real data
 * sources) through the guide's steps and writes PNGs. Kept out of the e2e
 * config so `npm run test:e2e` never picks it up.
 *
 *   npx playwright test -c playwright.docs.config.ts
 */
export default defineConfig({
  forbidOnly: true,
  retries: 0,
  workers: 1,
  timeout: 20 * 60_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  use: {
    baseURL:
      process.env.PLAYWRIGHT_BASE_URL ||
      process.env.FANGORN_GATEWAY_URL ||
      'http://localhost:3000',
    headless: process.env.HEADLESS !== '0',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
  projects: [
    {
      name: 'setup',
      testDir: './tests/e2e',
      testMatch: /auth\.setup\.ts/,
    },
    {
      name: 'docs-capture',
      testDir: './tests/docs-capture',
      testMatch: /.*\.capture\.ts/,
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1440, height: 900 },
        storageState: 'playwright/.auth/user.json',
      },
      dependencies: ['setup'],
    },
  ],
});
