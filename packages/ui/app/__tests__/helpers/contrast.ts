/**
 * WCAG contrast math over the design tokens in app/globals.css.
 *
 * jsdom has no layout engine, so axe's `color-contrast` rule cannot run in the
 * jest harness. The tokens are plain HSL triples, so the default palette can be
 * checked statically instead.
 */
import { readFileSync } from 'fs';
import { join } from 'path';

export type Theme = 'light' | 'dark' | 'light-hc' | 'dark-hc';
export type Rgb = [number, number, number];

const GLOBALS_CSS = join(__dirname, '../../app/globals.css');

function blockBody(css: string, openRe: RegExp): string {
  const m = openRe.exec(css);
  if (!m) throw new Error(`block not found: ${openRe}`);
  let depth = 1;
  let i = m.index + m[0].length;
  const start = i;
  while (depth > 0 && i < css.length) {
    if (css[i] === '{') depth++;
    if (css[i] === '}') depth--;
    i++;
  }
  return css.slice(start, i - 1);
}

function tokens(body: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const m of body.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) {
    out[m[1]] = m[2].trim();
  }
  return out;
}

/**
 * Resolved token values per theme, following the CSS cascade:
 *  - dark overrides :root;
 *  - `html[data-a11y-contrast]` (specificity 0,1,1) beats `.dark` (0,1,0), so in
 *    dark mode it applies first and `html.dark[data-a11y-contrast]` (0,2,1) then
 *    overrides it. Any token only the light block sets would leak into dark-hc,
 *    which is exactly what merging in that order exposes.
 */
export function loadThemeTokens(): Record<Theme, Record<string, string>> {
  const css = readFileSync(GLOBALS_CSS, 'utf8');
  const light = tokens(blockBody(css, /\n {2}:root\s*\{/));
  const dark = { ...light, ...tokens(blockBody(css, /\n {2}\.dark,\s*\[data-theme="dark"\]\s*\{/)) };
  const hcLight = tokens(blockBody(css, /\nhtml\[data-a11y-contrast\]\s*\{/));
  const hcDark = tokens(blockBody(css, /\nhtml\.dark\[data-a11y-contrast\]\s*\{/));
  return {
    light,
    dark,
    'light-hc': { ...light, ...hcLight },
    'dark-hc': { ...dark, ...hcLight, ...hcDark },
  };
}

/** "137 18% 46%" -> sRGB in 0..1. Returns null for alpha or non-HSL values. */
export function hslToRgb(value: string): Rgb | null {
  const m = /^([\d.]+)\s+([\d.]+)%\s+([\d.]+)%$/.exec(value);
  if (!m) return null;
  const h = Number(m[1]);
  const s = Number(m[2]) / 100;
  const l = Number(m[3]) / 100;
  const a = (1 - Math.abs(2 * l - 1)) * s;
  const x = a * (1 - Math.abs(((h / 60) % 2) - 1));
  const base = l - a / 2;
  const sector = Math.floor(h / 60) % 6;
  const [r, g, b] = (
    [
      [a, x, 0],
      [x, a, 0],
      [0, a, x],
      [0, x, a],
      [x, 0, a],
      [a, 0, x],
    ] as Rgb[]
  )[sector];
  return [r + base, g + base, b + base];
}

function luminance([r, g, b]: Rgb): number {
  const f = (u: number) => (u <= 0.03928 ? u / 12.92 : ((u + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

export function contrastRatio(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** `fg` at `alpha` painted over `bg` (what `bg-x/15` renders as). */
export function blend(fg: Rgb, bg: Rgb, alpha: number): Rgb {
  return [0, 1, 2].map((i) => fg[i] * alpha + bg[i] * (1 - alpha)) as Rgb;
}
