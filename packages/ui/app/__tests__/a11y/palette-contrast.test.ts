/**
 * Default-palette contrast (WCAG 2.x AA; Section 508).
 *
 * This checks the palette every user gets, not the opt-in "High contrast"
 * mode. Each pair is a foreground/background combination the UI actually
 * renders (see `used by`). Body text needs 4.5:1 (1.4.3); the focus ring needs
 * 3:1 (1.4.11).
 *
 * KNOWN_FAILURES is a baseline that only shrinks: a listed pair must still
 * fail, so fixing a token forces its entry to be deleted, and a new failure
 * (or a regression) fails the build. Fix the token, then remove the entry.
 */
import {
  blend,
  contrastRatio,
  hslToRgb,
  loadThemeTokens,
  type Theme,
} from '../helpers/contrast';

interface Pair {
  fg: string;
  bg: string;
  min: number;
  usedBy: string;
  /** Background is `tint` at `alpha` painted over `over` (e.g. `bg-warning/15` on a card). */
  tint?: { token: string; alpha: number; over: string };
}

const TEXT = 4.5;
const NON_TEXT = 3;

const PAIRS: Pair[] = [
  { fg: 'foreground', bg: 'background', min: TEXT, usedBy: 'body text' },
  { fg: 'foreground', bg: 'card', min: TEXT, usedBy: 'text on cards' },
  { fg: 'card-foreground', bg: 'card', min: TEXT, usedBy: 'Card' },
  { fg: 'popover-foreground', bg: 'popover', min: TEXT, usedBy: 'menus, popovers' },
  { fg: 'primary-foreground', bg: 'primary', min: TEXT, usedBy: 'bg-primary buttons (36 uses)' },
  { fg: 'accent-foreground', bg: 'accent', min: TEXT, usedBy: 'accent surfaces' },
  { fg: 'secondary-foreground', bg: 'secondary', min: TEXT, usedBy: 'secondary buttons' },
  { fg: 'destructive-foreground', bg: 'destructive', min: TEXT, usedBy: 'destructive buttons' },
  { fg: 'muted-foreground', bg: 'background', min: TEXT, usedBy: 'text-muted-foreground (77 uses)' },
  { fg: 'muted-foreground', bg: 'muted', min: TEXT, usedBy: 'muted surfaces' },
  { fg: 'muted-foreground', bg: 'card', min: TEXT, usedBy: 'text on cards' },
  { fg: 'content-primary', bg: 'surface', min: TEXT, usedBy: 'text-content-primary' },
  { fg: 'content-secondary', bg: 'surface', min: TEXT, usedBy: 'text-content-secondary' },
  { fg: 'content-secondary', bg: 'surface-secondary', min: TEXT, usedBy: 'secondary surfaces' },
  { fg: 'content-tertiary', bg: 'surface', min: TEXT, usedBy: 'text-content-tertiary (374 uses)' },
  { fg: 'content-tertiary', bg: 'background', min: TEXT, usedBy: 'text-content-tertiary on the page' },
  { fg: 'content-tertiary', bg: 'surface-secondary', min: TEXT, usedBy: 'text-content-tertiary on secondary surfaces' },
  { fg: 'content-secondary', bg: 'card', min: TEXT, usedBy: 'text-content-secondary on cards' },
  { fg: 'content-secondary', bg: 'popover', min: TEXT, usedBy: 'text-content-secondary in menus' },
  { fg: 'content-muted', bg: 'surface', min: TEXT, usedBy: 'text-content-muted (13 uses)' },
  { fg: 'chrome-text', bg: 'chrome-bg', min: TEXT, usedBy: 'text-chrome-text (4 uses)' },
  { fg: 'success-foreground', bg: 'success', min: TEXT, usedBy: 'bg-success (8 uses)' },
  { fg: 'warning-foreground', bg: 'warning', min: TEXT, usedBy: 'bg-warning (16 uses)' },
  { fg: 'info-foreground', bg: 'info', min: TEXT, usedBy: 'info status' },
  { fg: 'error-foreground', bg: 'error', min: TEXT, usedBy: 'error status' },
  { fg: 'button-default-foreground', bg: 'button-default', min: TEXT, usedBy: 'default CTA button' },
  { fg: 'primary-text', bg: 'background', min: TEXT, usedBy: 'text-primary-text links/labels (~40 uses)' },
  { fg: 'primary-text', bg: 'card', min: TEXT, usedBy: 'text-primary-text on cards' },
  { fg: 'primary-text', bg: 'card', min: TEXT, usedBy: 'primary badge (bg-primary/15)', tint: { token: 'primary', alpha: 0.15, over: 'card' } },
  { fg: 'primary-text', bg: 'background', min: TEXT, usedBy: 'primary badge on the page (bg-primary/10)', tint: { token: 'primary', alpha: 0.1, over: 'background' } },
  { fg: 'primary-text', bg: 'card', min: TEXT, usedBy: 'accent badge (bg-accent/10)', tint: { token: 'accent', alpha: 0.1, over: 'card' } },
  { fg: 'accent-foreground', bg: 'accent-hover', min: TEXT, usedBy: 'hover state of filled primary/accent buttons' },
  { fg: 'success-text', bg: 'background', min: TEXT, usedBy: 'text-success-text on the page' },
  { fg: 'success-text', bg: 'card', min: TEXT, usedBy: 'text-success-text on cards' },
  { fg: 'success-text', bg: 'card', min: TEXT, usedBy: 'text-success-text badge (bg-success/15)', tint: { token: 'success', alpha: 0.15, over: 'card' } },
  { fg: 'warning-text', bg: 'background', min: TEXT, usedBy: 'text-warning-text on the page' },
  { fg: 'warning-text', bg: 'card', min: TEXT, usedBy: 'text-warning-text on cards' },
  { fg: 'warning-text', bg: 'card', min: TEXT, usedBy: 'text-warning-text badge (bg-warning/15)', tint: { token: 'warning', alpha: 0.15, over: 'card' } },
  { fg: 'info-text', bg: 'background', min: TEXT, usedBy: 'text-info-text on the page' },
  { fg: 'info-text', bg: 'card', min: TEXT, usedBy: 'text-info-text on cards' },
  { fg: 'info-text', bg: 'card', min: TEXT, usedBy: 'text-info-text badge (bg-info/15)', tint: { token: 'info', alpha: 0.15, over: 'card' } },
  { fg: 'error-text', bg: 'background', min: TEXT, usedBy: 'text-error-text on the page' },
  { fg: 'error-text', bg: 'card', min: TEXT, usedBy: 'text-error-text on cards' },
  { fg: 'error-text', bg: 'card', min: TEXT, usedBy: 'text-error-text badge (bg-error/15)', tint: { token: 'error', alpha: 0.15, over: 'card' } },
  { fg: 'destructive-text', bg: 'background', min: TEXT, usedBy: 'text-destructive-text on the page' },
  { fg: 'destructive-text', bg: 'card', min: TEXT, usedBy: 'text-destructive-text on cards' },
  { fg: 'destructive-text', bg: 'card', min: TEXT, usedBy: 'text-destructive-text badge (bg-destructive/15)', tint: { token: 'destructive', alpha: 0.15, over: 'card' } },
  { fg: 'success-text', bg: 'success-subtle', min: TEXT, usedBy: 'text-success-text on success-subtle' },
  { fg: 'warning-text', bg: 'warning-subtle', min: TEXT, usedBy: 'text-warning-text on warning-subtle' },
  { fg: 'info-text', bg: 'info-subtle', min: TEXT, usedBy: 'text-info-text on info-subtle' },
  { fg: 'error-text', bg: 'error-subtle', min: TEXT, usedBy: 'text-error-text on error-subtle' },
  { fg: 'control-border', bg: 'background', min: NON_TEXT, usedBy: 'form control boundary on the page (1.4.11)' },
  { fg: 'control-border', bg: 'card', min: NON_TEXT, usedBy: 'form control boundary on cards and dialogs' },
  { fg: 'control-border', bg: 'popover', min: NON_TEXT, usedBy: 'form control boundary in popovers' },
  { fg: 'control-border', bg: 'surface-secondary', min: NON_TEXT, usedBy: 'form control boundary on grey surfaces' },
  { fg: 'ring', bg: 'background', min: NON_TEXT, usedBy: 'focus ring (1.4.11)' },
];

/** `theme:fg/bg` pairs that fail today. Only ever delete from this list. */
const KNOWN_FAILURES = new Set<string>([
]);

// The opt-in high-contrast mode must clear the same bar: a mode with that name
// that lowers any pair is a bug.
const THEMES: Theme[] = ['light', 'dark', 'light-hc', 'dark-hc'];
const tokensByTheme = loadThemeTokens();

function ratioFor(theme: Theme, { fg, bg, tint }: Pair): number {
  const t = tokensByTheme[theme];
  const a = hslToRgb(t[fg]);
  let b = hslToRgb(t[bg]);
  if (!a || !b) throw new Error(`${theme}: token ${fg} or ${bg} is missing or not an opaque HSL triple`);
  if (tint) {
    const tc = hslToRgb(t[tint.token]);
    const over = hslToRgb(t[tint.over]);
    if (!tc || !over) throw new Error(`${theme}: tint token ${tint.token} or ${tint.over} is missing`);
    b = blend(tc, over, tint.alpha);
  }
  return contrastRatio(a, b);
}

describe.each(THEMES)('default palette contrast (%s)', (theme) => {
  it.each(PAIRS.map((p) => [`${p.fg} on ${p.tint ? `${p.tint.token}/${p.tint.alpha} over ${p.tint.over}` : p.bg}`, p] as const))(
    '%s',
    (_name, pair) => {
      const key = `${theme}:${pair.fg}/${pair.bg}${pair.tint ? `@${pair.tint.token}/${pair.tint.alpha}` : ''}`;
      const ratio = ratioFor(theme, pair);
      const passes = ratio >= pair.min;
      if (KNOWN_FAILURES.has(key)) {
        // Fixed? Delete the entry from KNOWN_FAILURES.
        expect({ key, passes }).toEqual({ key, passes: false });
      } else {
        // Failure output names the pair, ratio, requirement and where it is used.
        expect({
          key,
          ratio: Number(ratio.toFixed(2)),
          min: pair.min,
          usedBy: pair.usedBy,
          passes,
        }).toMatchObject({ key, passes: true });
      }
    },
  );
});

describe.each([
  ['light', 'light-hc'],
  ['dark', 'dark-hc'],
] as const)('high contrast never lowers contrast (%s -> %s)', (base, hc) => {
  it.each(PAIRS.map((p) => [`${p.fg} on ${p.tint ? `${p.tint.token}/${p.tint.alpha} over ${p.tint.over}` : p.bg}`, p] as const))(
    '%s',
    (_name, pair) => {
      const before = ratioFor(base, pair);
      const after = ratioFor(hc, pair);
      // 0.05 slack: rounding in the HSL triples, not a real regression.
      expect({ pair: `${pair.fg}/${pair.bg}`, before: Number(before.toFixed(2)), after: Number(after.toFixed(2)), ok: after >= before - 0.05 }).toMatchObject({ ok: true });
    },
  );
});
