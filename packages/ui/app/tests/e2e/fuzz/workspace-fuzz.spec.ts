import { test, expect } from '@playwright/test';
import * as path from 'path';
import { SeededRng } from './rng';
import { createDefaultConfig } from './fuzz.config';
import { executeRandomAction, ActionResult } from './actions';
import { FuzzReporter } from './reporter';
import { isExpectedError } from './helpers';
import { blockPlatformWrites } from './platform-writes';

const FUZZ_SEED = process.env.FUZZ_SEED ? parseInt(process.env.FUZZ_SEED, 10) : Date.now();
const FUZZ_ACTIONS = process.env.FUZZ_ACTIONS ? parseInt(process.env.FUZZ_ACTIONS, 10) : 150;

const OUTPUT_DIR = path.resolve(
  process.cwd(),
  'test-results',
  'fuzz',
  `workspace-${FUZZ_SEED}`,
);

/**
 * Workspace-focused fuzzing. Targets the workspace shell which contains
 * viewports, chat, sidebars, split handles, and complex interactive state.
 */

// Random clicks as the admin must not change platform state that outlives the
// run (MCP registry, skills, system prompt, LLM settings): see platform-writes.ts.
test.beforeEach(async ({ page }) => {
  await blockPlatformWrites(page);
});

test.describe('Workspace Fuzz Testing', () => {
  let reporter: FuzzReporter;
  let config: ReturnType<typeof createDefaultConfig>;
  const startedAt = new Date();

  test.beforeAll(() => {
    config = createDefaultConfig(FUZZ_SEED);
    config.maxActions = FUZZ_ACTIONS;
    reporter = new FuzzReporter(OUTPUT_DIR);
  });

  test.afterAll(() => {
    const report = reporter.generateReport(
      config.seed,
      config.maxActions,
      ['/workspace'],
      startedAt,
    );
    console.log(
      `\n--- Workspace Fuzz Report ---\n` +
      `Seed: ${report.seed}\n` +
      `Actions: ${report.totalActions}\n` +
      `Issues: ${report.issues.length} ` +
      `(${report.summary.crashes} crashes, ${report.summary.errors} errors, ${report.summary.warnings} warnings)\n` +
      `Report: ${OUTPUT_DIR}/fuzz-report.html\n` +
      `Reproduce: FUZZ_SEED=${report.seed} npm run test:e2e:fuzz\n`,
    );
  });

  test('fuzz workspace viewport interactions', async ({ page }) => {
    const rng = new SeededRng(FUZZ_SEED);
    const actionLog: ActionResult[] = [];
    const consoleErrors: string[] = [];

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        consoleErrors.push(msg.text());
      }
    });

    page.on('pageerror', async (error) => {
      const screenshotFile = `crash-workspace-${Date.now()}.png`;
      const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
      await page.screenshot({ path: screenshotPath }).catch(() => {});

      reporter.addIssue({
        id: `crash-${Date.now()}`,
        severity: 'crash',
        title: `Uncaught exception: ${error.message.slice(0, 100)}`,
        description: error.stack || error.message,
        route: page.url(),
        actions: [...actionLog].slice(-10),
        consoleErrors: [...consoleErrors],
        screenshotPath: `screenshots/${screenshotFile}`,
        timestamp: Date.now(),
        seed: FUZZ_SEED,
        actionIndex: actionLog.length,
      });
    });

    await page.goto('/home', { waitUntil: 'domcontentloaded', timeout: 15000 });
    await page.waitForTimeout(2000);

    const workspaceLink = page.locator('a[href*="/workspace"]').first();
    if (await workspaceLink.isVisible({ timeout: 5000 }).catch(() => false)) {
      await workspaceLink.click();
      await page.waitForTimeout(2000);
    }

    for (let i = 0; i < config.maxActions; i++) {
      const result = await executeRandomAction(page, rng, config);
      actionLog.push(result);

      if (result.error && !isExpectedError(result.error)) {
        const screenshotFile = `error-workspace-${i}.png`;
        const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
        await page.screenshot({ path: screenshotPath }).catch(() => {});

        reporter.addIssue({
          id: `error-${Date.now()}-${i}`,
          severity: 'error',
          title: `Action failed: ${result.action} - ${result.error.slice(0, 80)}`,
          description: result.error,
          route: page.url(),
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
          route: '/workspace',
          actions: actionLog.slice(-10),
          consoleErrors: [...consoleErrors],
          timestamp: Date.now(),
          seed: FUZZ_SEED,
          actionIndex: i,
        });
        break;
      }
    }

    const crashes = reporter.getIssues().filter((i) => i.severity === 'crash');
    expect(crashes).toHaveLength(0);
  });

  test('fuzz rapid viewport resize and split-handle drag', async ({ page }) => {
    const rng = new SeededRng(FUZZ_SEED + 42);
    const actionLog: ActionResult[] = [];

    page.on('pageerror', async (error) => {
      const screenshotFile = `crash-resize-${Date.now()}.png`;
      const screenshotPath = path.join(OUTPUT_DIR, 'screenshots', screenshotFile);
      await page.screenshot({ path: screenshotPath }).catch(() => {});

      reporter.addIssue({
        id: `crash-resize-${Date.now()}`,
        severity: 'crash',
        title: `Resize crash: ${error.message.slice(0, 100)}`,
        description: error.stack || error.message,
        route: page.url(),
        actions: [...actionLog].slice(-10),
        consoleErrors: [],
        screenshotPath: `screenshots/${screenshotFile}`,
        timestamp: Date.now(),
        seed: FUZZ_SEED,
        actionIndex: actionLog.length,
      });
    });

    await page.goto('/home', { waitUntil: 'domcontentloaded', timeout: 15000 });
    await page.waitForTimeout(2000);

    const workspaceLink = page.locator('a[href*="/workspace"]').first();
    if (await workspaceLink.isVisible({ timeout: 5000 }).catch(() => false)) {
      await workspaceLink.click();
      await page.waitForTimeout(2000);
    }

    for (let i = 0; i < 50; i++) {
      const size = rng.pick(config.viewportSizes);
      await page.setViewportSize({ width: size.width, height: size.height });
      actionLog.push({
        action: 'resize-viewport',
        detail: `${size.label} (${size.width}x${size.height})`,
        timestamp: Date.now(),
      });
      await page.waitForTimeout(50);
    }

    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.waitForTimeout(500);

    const splitHandles = page.locator('[data-testid*="split"], [class*="split-handle"], [class*="resize"]');
    const handleCount = await splitHandles.count();

    for (let i = 0; i < Math.min(handleCount, 5); i++) {
      const handle = splitHandles.nth(i);
      if (await handle.isVisible().catch(() => false)) {
        const box = await handle.boundingBox();
        if (box) {
          for (let drag = 0; drag < 10; drag++) {
            const offsetX = rng.int(-200, 200);
            const offsetY = rng.int(-200, 200);
            await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
            await page.mouse.down();
            await page.mouse.move(box.x + offsetX, box.y + offsetY, { steps: 3 });
            await page.mouse.up();
            actionLog.push({
              action: 'drag',
              detail: `split-handle[${i}] offset(${offsetX}, ${offsetY})`,
              timestamp: Date.now(),
            });
          }
        }
      }
    }

    const crashes = reporter.getIssues().filter((i) => i.severity === 'crash');
    expect(crashes).toHaveLength(0);
  });
});

