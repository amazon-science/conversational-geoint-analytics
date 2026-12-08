import { Page } from '@playwright/test';
import { SeededRng } from './rng';
import { FuzzConfig, DataPayload } from './fuzz.config';

export type ActionType =
  | 'click-random'
  | 'type-input'
  | 'keyboard-shortcut'
  | 'navigate-route'
  | 'resize-viewport'
  | 'scroll'
  | 'drag'
  | 'rapid-click'
  | 'tab-through'
  | 'context-menu';

export interface ActionResult {
  action: ActionType;
  detail: string;
  timestamp: number;
  error?: string;
}

const KEYBOARD_SHORTCUTS = [
  'Escape',
  'Enter',
  'Tab',
  'Backspace',
  'Delete',
  'ArrowUp',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'Control+a',
  'Control+z',
  'Control+v',
  'Control+c',
  'F5',
  ' ',
];

export async function executeRandomAction(
  page: Page,
  rng: SeededRng,
  config: FuzzConfig,
): Promise<ActionResult> {
  const actions: ActionType[] = [
    'click-random',
    'type-input',
    'keyboard-shortcut',
    'navigate-route',
    'resize-viewport',
    'scroll',
    'drag',
    'rapid-click',
    'tab-through',
    'context-menu',
  ];

  const action = rng.pick(actions);
  const timestamp = Date.now();

  try {
    switch (action) {
      case 'click-random':
        return await clickRandom(page, rng, timestamp);
      case 'type-input':
        return await typeIntoInput(page, rng, config.dataPayloads, timestamp);
      case 'keyboard-shortcut':
        return await pressShortcut(page, rng, timestamp);
      case 'navigate-route':
        return await navigateRoute(page, rng, config.routes, timestamp);
      case 'resize-viewport':
        return await resizeViewport(page, rng, config.viewportSizes, timestamp);
      case 'scroll':
        return await scrollRandom(page, rng, timestamp);
      case 'drag':
        return await dragRandom(page, rng, timestamp);
      case 'rapid-click':
        return await rapidClick(page, rng, timestamp);
      case 'tab-through':
        return await tabThrough(page, rng, timestamp);
      case 'context-menu':
        return await contextMenu(page, rng, timestamp);
    }
  } catch (e) {
    return {
      action,
      detail: `Failed: ${e instanceof Error ? e.message : String(e)}`,
      timestamp,
      error: e instanceof Error ? e.message : String(e),
    };
  }
}

async function clickRandom(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const viewport = page.viewportSize() || { width: 1280, height: 720 };
  const x = rng.int(0, viewport.width - 1);
  const y = rng.int(0, viewport.height - 1);
  await page.mouse.click(x, y);
  return { action: 'click-random', detail: `click(${x}, ${y})`, timestamp };
}

async function typeIntoInput(
  page: Page,
  rng: SeededRng,
  payloads: DataPayload[],
  timestamp: number,
): Promise<ActionResult> {
  const inputs = page.locator(
    'input:visible, textarea:visible, [contenteditable="true"]:visible',
  );
  const count = await inputs.count();
  if (count === 0) {
    return { action: 'type-input', detail: 'no inputs found', timestamp };
  }

  const idx = rng.int(0, count - 1);
  const input = inputs.nth(idx);
  const payload = rng.pick(payloads);

  await input.click({ timeout: 2000 }).catch(() => {});
  await input.fill(payload.value).catch(async () => {
    await page.keyboard.type(payload.value);
  });

  return {
    action: 'type-input',
    detail: `input[${idx}] <- payload:${payload.label}`,
    timestamp,
  };
}

async function pressShortcut(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const shortcut = rng.pick(KEYBOARD_SHORTCUTS);
  if (shortcut.includes('+')) {
    const [mod, key] = shortcut.split('+');
    await page.keyboard.down(mod);
    await page.keyboard.press(key);
    await page.keyboard.up(mod);
  } else {
    await page.keyboard.press(shortcut);
  }
  return { action: 'keyboard-shortcut', detail: shortcut, timestamp };
}

async function navigateRoute(
  page: Page,
  rng: SeededRng,
  routes: string[],
  timestamp: number,
): Promise<ActionResult> {
  const route = rng.pick(routes);
  await page.goto(route, { waitUntil: 'domcontentloaded', timeout: 15000 });
  return { action: 'navigate-route', detail: route, timestamp };
}

async function resizeViewport(
  page: Page,
  rng: SeededRng,
  sizes: { width: number; height: number; label: string }[],
  timestamp: number,
): Promise<ActionResult> {
  const size = rng.pick(sizes);
  await page.setViewportSize({ width: size.width, height: size.height });
  return { action: 'resize-viewport', detail: `${size.label} (${size.width}x${size.height})`, timestamp };
}

async function scrollRandom(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const deltaX = rng.int(-500, 500);
  const deltaY = rng.int(-1000, 1000);
  await page.mouse.wheel(deltaX, deltaY);
  return { action: 'scroll', detail: `wheel(${deltaX}, ${deltaY})`, timestamp };
}

async function dragRandom(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const viewport = page.viewportSize() || { width: 1280, height: 720 };
  const x1 = rng.int(50, viewport.width - 50);
  const y1 = rng.int(50, viewport.height - 50);
  const x2 = rng.int(50, viewport.width - 50);
  const y2 = rng.int(50, viewport.height - 50);

  await page.mouse.move(x1, y1);
  await page.mouse.down();
  await page.mouse.move(x2, y2, { steps: 5 });
  await page.mouse.up();

  return { action: 'drag', detail: `drag(${x1},${y1} -> ${x2},${y2})`, timestamp };
}

async function rapidClick(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const viewport = page.viewportSize() || { width: 1280, height: 720 };
  const x = rng.int(0, viewport.width - 1);
  const y = rng.int(0, viewport.height - 1);
  const clicks = rng.int(3, 8);

  for (let i = 0; i < clicks; i++) {
    await page.mouse.click(x, y, { delay: 20 });
  }

  return { action: 'rapid-click', detail: `${clicks}x click(${x}, ${y})`, timestamp };
}

async function tabThrough(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const tabs = rng.int(3, 15);
  for (let i = 0; i < tabs; i++) {
    await page.keyboard.press('Tab');
  }
  return { action: 'tab-through', detail: `${tabs} tabs`, timestamp };
}

async function contextMenu(page: Page, rng: SeededRng, timestamp: number): Promise<ActionResult> {
  const viewport = page.viewportSize() || { width: 1280, height: 720 };
  const x = rng.int(0, viewport.width - 1);
  const y = rng.int(0, viewport.height - 1);
  await page.mouse.click(x, y, { button: 'right' });
  await page.keyboard.press('Escape');
  return { action: 'context-menu', detail: `right-click(${x}, ${y})`, timestamp };
}
