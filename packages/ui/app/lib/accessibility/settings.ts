/**
 * Accessibility preferences: model, persistence, and DOM application.
 *
 * Preferences are applied as attributes / a font-size on <html>; the matching
 * CSS lives in app/globals.css (`html[data-a11y-*]`). Stored per-browser in
 * localStorage — no server round trip.
 */

export const TEXT_SIZES = [100, 125, 150] as const;
export type TextSize = (typeof TEXT_SIZES)[number];

export interface AccessibilitySettings {
  /** Root font size as a percentage; scales every rem-based size. */
  textSize: TextSize;
  highContrast: boolean;
  highlightLinks: boolean;
  readableFont: boolean;
  increasedSpacing: boolean;
  reduceMotion: boolean;
}

export const DEFAULT_ACCESSIBILITY_SETTINGS: AccessibilitySettings = {
  textSize: 100,
  highContrast: false,
  highlightLinks: false,
  readableFont: false,
  increasedSpacing: false,
  reduceMotion: false,
};

/** Everything the accessibility button switches on in one click. */
export const ACCESSIBILITY_ON_SETTINGS: AccessibilitySettings = {
  textSize: 125,
  highContrast: true,
  highlightLinks: true,
  readableFont: true,
  increasedSpacing: true,
  reduceMotion: true,
};

export const SETTINGS_STORAGE_KEY = 'fangorn:a11y:settings';

function isTextSize(value: unknown): value is TextSize {
  return TEXT_SIZES.includes(value as TextSize);
}

/** Validate untrusted stored JSON, falling back to defaults per field. */
export function parseSettings(raw: string | null): AccessibilitySettings {
  if (!raw) return { ...DEFAULT_ACCESSIBILITY_SETTINGS };
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null) {
      return { ...DEFAULT_ACCESSIBILITY_SETTINGS };
    }
    const p = parsed as Record<string, unknown>;
    const d = DEFAULT_ACCESSIBILITY_SETTINGS;
    const bool = (v: unknown, fallback: boolean) =>
      typeof v === 'boolean' ? v : fallback;
    return {
      textSize: isTextSize(p.textSize) ? p.textSize : d.textSize,
      highContrast: bool(p.highContrast, d.highContrast),
      highlightLinks: bool(p.highlightLinks, d.highlightLinks),
      readableFont: bool(p.readableFont, d.readableFont),
      increasedSpacing: bool(p.increasedSpacing, d.increasedSpacing),
      reduceMotion: bool(p.reduceMotion, d.reduceMotion),
    };
  } catch {
    return { ...DEFAULT_ACCESSIBILITY_SETTINGS };
  }
}

export function loadSettings(): AccessibilitySettings {
  try {
    return parseSettings(window.localStorage.getItem(SETTINGS_STORAGE_KEY));
  } catch {
    return { ...DEFAULT_ACCESSIBILITY_SETTINGS };
  }
}

export function saveSettings(settings: AccessibilitySettings): void {
  try {
    window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(settings));
  } catch (error) {
    // Storage unavailable (private mode / quota): settings still apply this
    // session. Logged like the store's other persisted preferences.
    console.error('Failed to persist accessibility:', error);
  }
}

export const FLAG_ATTRIBUTES: Array<[keyof AccessibilitySettings, string]> = [
  ['highContrast', 'data-a11y-contrast'],
  ['highlightLinks', 'data-a11y-links'],
  ['readableFont', 'data-a11y-font'],
  ['increasedSpacing', 'data-a11y-spacing'],
  ['reduceMotion', 'data-a11y-motion'],
];

/** Reflect settings onto <html>. Defaults remove every override. */
export function applySettings(
  settings: AccessibilitySettings,
  root: HTMLElement = document.documentElement,
): void {
  root.style.fontSize = settings.textSize === 100 ? '' : `${settings.textSize}%`;
  for (const [key, attr] of FLAG_ATTRIBUTES) {
    if (settings[key]) {
      root.setAttribute(attr, 'on');
    } else {
      root.removeAttribute(attr);
    }
  }
}

export function isDefaultSettings(settings: AccessibilitySettings): boolean {
  const d = DEFAULT_ACCESSIBILITY_SETTINGS;
  return (Object.keys(d) as Array<keyof AccessibilitySettings>).every(
    (k) => settings[k] === d[k],
  );
}
