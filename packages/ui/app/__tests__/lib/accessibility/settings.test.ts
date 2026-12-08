import {
  DEFAULT_ACCESSIBILITY_SETTINGS,
  SETTINGS_STORAGE_KEY,
  applySettings,
  isDefaultSettings,
  parseSettings,
} from '@/lib/accessibility/settings';

describe('parseSettings', () => {
  it('returns defaults for null, garbage, and non-objects', () => {
    expect(parseSettings(null)).toEqual(DEFAULT_ACCESSIBILITY_SETTINGS);
    expect(parseSettings('{not json')).toEqual(DEFAULT_ACCESSIBILITY_SETTINGS);
    expect(parseSettings('42')).toEqual(DEFAULT_ACCESSIBILITY_SETTINGS);
    expect(parseSettings('null')).toEqual(DEFAULT_ACCESSIBILITY_SETTINGS);
  });

  it('keeps valid fields and defaults invalid ones', () => {
    const result = parseSettings(
      JSON.stringify({ textSize: 125, highContrast: true, readableFont: 'yes' }),
    );
    expect(result.textSize).toBe(125);
    expect(result.highContrast).toBe(true);
    expect(result.readableFont).toBe(false);
  });

  it('rejects text sizes outside the allowed set', () => {
    expect(parseSettings(JSON.stringify({ textSize: 400 })).textSize).toBe(100);
  });

  it('uses a stable storage key', () => {
    expect(SETTINGS_STORAGE_KEY).toBe('fangorn:a11y:settings');
  });
});

describe('applySettings', () => {
  it('sets and clears root attributes and font size', () => {
    const root = document.createElement('html');
    applySettings(
      { ...DEFAULT_ACCESSIBILITY_SETTINGS, textSize: 150, highContrast: true, reduceMotion: true },
      root,
    );
    expect(root.style.fontSize).toBe('150%');
    expect(root.hasAttribute('data-a11y-contrast')).toBe(true);
    expect(root.hasAttribute('data-a11y-motion')).toBe(true);
    expect(root.hasAttribute('data-a11y-links')).toBe(false);

    applySettings(DEFAULT_ACCESSIBILITY_SETTINGS, root);
    expect(root.style.fontSize).toBe('');
    expect(root.hasAttribute('data-a11y-contrast')).toBe(false);
    expect(root.hasAttribute('data-a11y-motion')).toBe(false);
  });
});

describe('isDefaultSettings', () => {
  it('detects changes', () => {
    expect(isDefaultSettings(DEFAULT_ACCESSIBILITY_SETTINGS)).toBe(true);
    expect(isDefaultSettings({ ...DEFAULT_ACCESSIBILITY_SETTINGS, textSize: 125 })).toBe(false);
  });
});
