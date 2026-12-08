import { defineConfig, devices } from '@playwright/test';

const isCI = !!process.env.CI;
const baseURL =
  process.env.PLAYWRIGHT_BASE_URL ||
  process.env.FANGORN_GATEWAY_URL ||
  'http://localhost:3000';

/**
 * Parse a Kubernetes CPU quantity ("4", "2000m", "1.5") to a core count.
 */
function parseCpuQuantity(raw: string): number {
  const v = raw.trim();
  return v.endsWith('m') ? Number(v.slice(0, -1)) / 1000 : Number(v);
}

/**
 * Cap the worker pool at the CPU actually available, not the host core count.
 *
 * Playwright sizes its default worker pool from the machine's logical CPUs
 * (`os.cpus()`), which in a cgroup-CPU-limited CI pod reports the *node's*
 * cores (e.g. 20), NOT the pod's allotment — cgroup limits don't change
 * `/proc/cpuinfo`. That launched ~20 headless Chromiums inside a 4-CPU pod,
 * starving every page so unrelated specs blew their selector timeouts (the
 * "heavy e2e flake"). Cap at the pod's CPU when it's known.
 *
 * Deliberately NOT isCI-branched — it's resource-parameterized, so the regime
 * is identical everywhere ("workers proportional to real CPU"). Locally no cap
 * env is set, so Playwright's host-core default stands (correct there).
 * Precedence: explicit PLAYWRIGHT_WORKERS → the k8s CPU limit → default.
 */
function resolveWorkers(): number | undefined {
  for (const raw of [
    process.env.PLAYWRIGHT_WORKERS,
    process.env.KUBERNETES_CPU_LIMIT,
  ]) {
    if (!raw) continue;
    const cores = parseCpuQuantity(raw);
    // Ignore an unparseable value and fall through rather than handing
    // Playwright a NaN (which it rejects).
    if (Number.isFinite(cores) && cores > 0) {
      return Math.max(1, Math.floor(cores));
    }
  }
  return undefined; // Playwright default (host cores) — correct locally.
}

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: '**/*.spec.ts',
  forbidOnly: isCI,
  // One runner regime everywhere — green-locally must mean green-in-CI.
  // isCI-branched retries/workers previously masked timing bugs that only
  // reproduced under CI's settings. `workers` is resource-parameterized (see
  // resolveWorkers), not isCI-branched, so the regime stays uniform.
  retries: 2,
  workers: resolveWorkers(),
  timeout: 60000,
  expect: { timeout: 10000 },
  reporter: [
    ['list'],
    ['html', { outputFolder: 'playwright-report', open: 'never' }],
    ['./tests/e2e/_no-skip-reporter.ts'],
  ],

  use: {
    baseURL,
    headless: process.env.HEADLESS !== '0',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'on-first-retry',
    actionTimeout: 15000,
    navigationTimeout: 30000,
  },

  projects: [
    {
      name: 'setup',
      testMatch: /.*\.setup\.ts/,
      metadata: { storageState: 'playwright/.auth/user.json' },
    },
    // Fuzzing clicks at random and can hit "Sign out", which deletes the
    // session server-side. Its own session keeps that from signing out every
    // other worker. Both seeds rewrite the user's account, so every
    // authenticated project waits for both.
    {
      name: 'fuzz-setup',
      testMatch: /.*\.setup\.ts/,
      metadata: { storageState: 'playwright/.auth/fuzz.json' },
    },
    {
      name: 'static',
      testMatch: /vendor-libs\.spec\.ts/,
      use: { ...devices['Desktop Chrome'] },
    },
    {
      name: 'smoke',
      testMatch: /smoke\.spec\.ts/,
      use: { ...devices['Desktop Chrome'] },
    },
    {
      name: 'chromium',
      testIgnore: /(smoke\.spec\.ts|vendor-libs\.spec\.ts|fuzz)/,
      use: {
        ...devices['Desktop Chrome'],
        storageState: 'playwright/.auth/user.json',
      },
      dependencies: ['setup', 'fuzz-setup'],
    },
    {
      name: 'fuzz',
      testMatch: /fuzz\/.*\.spec\.ts/,
      use: {
        ...devices['Desktop Chrome'],
        storageState: 'playwright/.auth/fuzz.json',
        video: 'on',
        trace: 'on',
      },
      dependencies: ['setup', 'fuzz-setup'],
      timeout: 300000,
    },
  ],
});
