/**
 * The pre-paint init script is a hand-mirrored string of parseSettings +
 * applySettings. These tests run it against jsdom and compare with the real
 * functions so the two cannot silently drift.
 */
import { ACCESSIBILITY_INIT_SCRIPT } from '@/lib/accessibility/init-script';
import {
  DEFAULT_ACCESSIBILITY_SETTINGS,
  SETTINGS_STORAGE_KEY,
  applySettings,
  parseSettings,
} from '@/lib/accessibility/settings';

function snapshot(root: HTMLElement) {
  return {
    fontSize: root.style.fontSize,
    attrs: Array.from(root.attributes)
      .filter((a) => a.name.startsWith('data-a11y'))
      .map((a) => `${a.name}=${a.value}`)
      .sort(),
  };
}

function reset() {
  const root = document.documentElement;
  root.removeAttribute('style');
  for (const a of Array.from(root.attributes)) {
    if (a.name.startsWith('data-a11y')) root.removeAttribute(a.name);
  }
  window.localStorage.clear();
}

function runScript() {
  new Function(ACCESSIBILITY_INIT_SCRIPT)();
}

const CASES: Array<[string, string | null]> = [
  ['nothing stored', null],
  ['all enabled', JSON.stringify({ textSize: 150, highContrast: true, highlightLinks: true, readableFont: true, increasedSpacing: true, reduceMotion: true })],
  ['partial', JSON.stringify({ textSize: 125, reduceMotion: true })],
  ['invalid text size', JSON.stringify({ textSize: 400, highContrast: true })],
  ['non-boolean flags', JSON.stringify({ highContrast: 'yes', readableFont: 1 })],
  ['corrupt JSON', '{nope'],
  ['non-object JSON', '42'],
];

describe('ACCESSIBILITY_INIT_SCRIPT', () => {
  beforeEach(reset);
  afterAll(reset);

  it.each(CASES)('matches parseSettings + applySettings: %s', (_name, stored) => {
    if (stored !== null) window.localStorage.setItem(SETTINGS_STORAGE_KEY, stored);
    runScript();
    const actual = snapshot(document.documentElement);

    reset();
    applySettings(parseSettings(stored));
    expect(actual).toEqual(snapshot(document.documentElement));
  });

  it('leaves <html> untouched for default settings', () => {
    window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(DEFAULT_ACCESSIBILITY_SETTINGS));
    runScript();
    expect(snapshot(document.documentElement)).toEqual({ fontSize: '', attrs: [] });
  });

  it('never throws when storage is unavailable', () => {
    const spy = jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied');
    });
    expect(runScript).not.toThrow();
    spy.mockRestore();
  });
});
