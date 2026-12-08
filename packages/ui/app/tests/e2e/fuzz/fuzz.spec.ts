import { test, expect } from '@playwright/test';
import * as path from 'path';
import { SeededRng } from './rng';
import { createDefaultConfig } from './fuzz.config';
import { executeRandomAction, ActionResult } from './actions';
import { FuzzReporter, FuzzIssue } from './reporter';
import { isExpectedError } from './helpers';
import { blockPlatformWrites } from './platform-writes';

const FUZZ_SEED = process.env.FUZZ_SEED ? parseInt(process.env.FUZZ_SEED, 10) : Date.now();
const FUZZ_ACTIONS = process.env.FUZZ_ACTIONS ? parseInt(process.env.FUZZ_ACTIONS, 10) : 100;
const FUZZ_ROUTES = process.env.FUZZ_ROUTES?.split(',');

const OUTPUT_DIR = path.resolve(
  process.cwd(),
  'test-results',
  'fuzz',
  `run-${FUZZ_SEED}`,
);


// Random clicks as the admin must not change platform state that outlives the
// run (MCP registry, skills, system prompt, LLM settings): see platform-writes.ts.
test.beforeEach(async ({ page }) => {
  await blockPlatformWrites(page);
});

test.describe('UI Fuzz Testing', () => {
  let reporter: FuzzReporter;
  let config: ReturnType<typeof createDefaultConfig>;
  const startedAt = new Date();

  test.beforeAll(() => {
    config = createDefaultConfig(FUZZ_SEED);
    config.maxActions = FUZZ_ACTIONS;
    if (FUZZ_ROUTES) {
      config.routes = FUZZ_ROUTES;
    }
    reporter = new FuzzReporter(OUTPUT_DIR);
  });

  test.afterAll(() => {
    const report = reporter.generateReport(
      config.seed,
      config.maxActions,
      config.routes,
      startedAt,
    );
    console.log(
      `\n--- Fuzz Report ---\n` +
      `Seed: ${report.seed}\n` +
      `Actions: ${report.totalActions}\n` +
      `Issues: ${report.issues.length} ` +
      `(${report.summary.crashes} crashes, ${report.summary.errors} errors, ${report.summary.warnings} warnings)\n` +
      `Report: ${OUTPUT_DIR}/fuzz-report.html\n` +
      `Reproduce: FUZZ_SEED=${report.seed} npm run test:e2e:fuzz\n`,
    );
  });

  const routes = FUZZ_ROUTES ?? ['/', '/home', '/admin'];

  for (const route of routes) {
    test(`fuzz route: ${route}`, async ({ page }) => {
      const rng = new SeededRng(FUZZ_SEED + route.length);
      const actionLog: ActionResult[] = [];
      const consoleErrors: string[] = [];

      page.on('console', (msg) => {
        if (msg.type() === 'error') {
          consoleErrors.push(msg.text());
        }
      });

      page.on('pageerror', async (error) => {
        const screenshotFile = `crash-${route.replace(/\//g, '_')}-${Date.now()}.png`;
        const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
        await page.screenshot({ path: screenshotPath }).catch(() => {});

        const issue: FuzzIssue = {
          id: `crash-${Date.now()}`,
          severity: 'crash',
          title: `Uncaught exception: ${error.message.slice(0, 100)}`,
          description: error.stack || error.message,
          route,
          actions: [...actionLog].slice(-10),
          consoleErrors: [...consoleErrors],
          screenshotPath: `screenshots/${screenshotFile}`,
          timestamp: Date.now(),
          seed: FUZZ_SEED,
          actionIndex: actionLog.length,
        };
        reporter.addIssue(issue);
      });

      await page.goto(route, { waitUntil: 'domcontentloaded', timeout: 15000 });
      await page.waitForTimeout(1000);

      const actionsPerRoute = Math.floor(config.maxActions / routes.length);

      for (let i = 0; i < actionsPerRoute; i++) {
        const result = await executeRandomAction(page, rng, config);
        actionLog.push(result);

        if (result.error && !isExpectedError(result.error)) {
          const screenshotFile = `error-${route.replace(/\//g, '_')}-${i}.png`;
          const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
          await page.screenshot({ path: screenshotPath }).catch(() => {});

          reporter.addIssue({
            id: `error-${Date.now()}-${i}`,
            severity: 'error',
            title: `Action failed: ${result.action} - ${result.error.slice(0, 80)}`,
            description: result.error,
            route,
            actions: actionLog.slice(-10),
            consoleErrors: [...consoleErrors],
            screenshotPath: `screenshots/${screenshotFile}`,
            timestamp: result.timestamp,
            seed: FUZZ_SEED,
            actionIndex: i,
          });
        }

        await page.waitForTimeout(config.actionDelayMs);

        const pageAlive = await page.evaluate(() => document.readyState).catch(() => null);
        if (!pageAlive) {
          reporter.addIssue({
            id: `crash-page-dead-${Date.now()}`,
            severity: 'crash',
            title: `Page became unresponsive after ${result.action}`,
            description: `Page stopped responding after action #${i}: ${result.detail}`,
            route,
            actions: actionLog.slice(-10),
            consoleErrors: [...consoleErrors],
            timestamp: Date.now(),
            seed: FUZZ_SEED,
            actionIndex: i,
          });
          break;
        }
      }

      if (consoleErrors.length > 0) {
        const uniqueErrors = Array.from(new Set(consoleErrors));
        for (const error of uniqueErrors) {
          if (isSignificantConsoleError(error)) {
            reporter.addIssue({
              id: `console-${Date.now()}-${hashString(error)}`,
              severity: 'warning',
              title: `Console error: ${error.slice(0, 80)}`,
              description: error,
              route,
              actions: actionLog.slice(-5),
              consoleErrors: [error],
              timestamp: Date.now(),
              seed: FUZZ_SEED,
              actionIndex: actionLog.length,
            });
          }
        }
      }

      const xssDetected = await page.evaluate(() => {
        const html = document.documentElement.innerHTML;
        return (
          html.includes('<script>alert') ||
          html.includes('onerror=alert') ||
          html.includes('onload=alert')
        );
      });

      if (xssDetected) {
        const screenshotFile = `xss-${route.replace(/\//g, '_')}-${Date.now()}.png`;
        const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
        await page.screenshot({ path: screenshotPath });

        reporter.addIssue({
          id: `xss-${Date.now()}`,
          severity: 'error',
          title: `Potential XSS: unescaped payload rendered in DOM`,
          description: `An XSS payload was reflected unescaped in the page DOM on route ${route}`,
          route,
          actions: actionLog.filter((a) => a.action === 'type-input').slice(-5),
          consoleErrors: [],
          screenshotPath: `screenshots/${screenshotFile}`,
          timestamp: Date.now(),
          seed: FUZZ_SEED,
          actionIndex: actionLog.length,
        });
      }

      const crashes = reporter.getIssues().filter(
        (i) => i.severity === 'crash' && i.route === route,
      );
      if (crashes.length > 0) {
        console.error(`[FUZZ] ${crashes.length} crash(es) on ${route}. Reproduce: FUZZ_SEED=${FUZZ_SEED} npm run test:e2e:fuzz`);
      }
      expect(crashes).toHaveLength(0);
    });
  }
});

function isSignificantConsoleError(error: string): boolean {
  const ignorable = [
    'favicon.ico',
    'Failed to load resource',
    'net::ERR_',
    'Download the React DevTools',
    'Warning: ',
  ];
  return !ignorable.some((i) => error.includes(i));
}

function hashString(str: string): string {
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    const char = str.charCodeAt(i);
    hash = ((hash << 5) - hash + char) | 0;
  }
  return Math.abs(hash).toString(36);
}
