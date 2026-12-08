/**
 * Class-name hygiene the contrast tests cannot see.
 *
 * palette-contrast.test.ts checks token pairs, and axe checks rendered
 * states, but neither catches these source-level patterns:
 *
 *  1. An opacity modifier on a text token that is only guaranteed to meet AA
 *     at full strength (`text-info-text/60`, `hover:text-primary-text/80`).
 *     Fading it drops it below 4.5:1, and axe never renders hover states.
 *     Use the plain token; for a hover cue use underline or --accent-hover.
 *  2. `text-white` on a `bg-primary` / `bg-accent` fill. The fill's text colour
 *     is --primary-foreground / --accent-foreground, which the high-contrast
 *     mode overrides (dark text on its bright green). Literal white skips that.
 */
import { readdirSync, readFileSync, statSync } from 'fs';
import { join, relative } from 'path';

const APP_ROOT = join(__dirname, '../..');
const SCAN_DIRS = ['components', 'app'];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    return path.endsWith('.tsx') ? [path] : [];
  });
}

const FILES = SCAN_DIRS.flatMap((d) => sourceFiles(join(APP_ROOT, d)));

const TEXT_TOKENS =
  '(?:muted-foreground|content-[a-z]+|(?:primary|success|warning|info|error|destructive)-text|primary-foreground|accent-foreground|card-foreground)';
const ALPHA_ON_TEXT = new RegExp(`(?<![-\\w])text-${TEXT_TOKENS}/\\d+(?![-\\w])`, 'g');

// A quoted string / template literal, i.e. one className value.
const STRING_LITERAL = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`/g;
const LITERAL_WHITE_TEXT = /(?<![-\w])text-white(?![-\w/])/;
const PRIMARY_OR_ACCENT_FILL = /(?<![-\w:])bg-(?:primary|accent)(?![-\w/])/;

function findings(test: (source: string) => Array<{ index: number; match: string }>) {
  const out: string[] = [];
  for (const file of FILES) {
    const source = readFileSync(file, 'utf8');
    for (const { index, match } of test(source)) {
      const line = source.slice(0, index).split('\n').length;
      out.push(`${relative(APP_ROOT, file)}:${line}  ${match.slice(0, 80)}`);
    }
  }
  return out;
}

describe('class-name hygiene (contrast)', () => {
  it('no opacity modifier on AA-guaranteed text tokens', () => {
    const hits = findings((source) =>
      Array.from(source.matchAll(ALPHA_ON_TEXT), (m) => ({ index: m.index!, match: m[0] })),
    );
    expect(hits).toEqual([]);
  });

  it('text on bg-primary / bg-accent fills uses the foreground token, not text-white', () => {
    const hits = findings((source) =>
      Array.from(source.matchAll(STRING_LITERAL), (m) => ({ index: m.index!, match: m[0] })).filter(
        ({ match }) => LITERAL_WHITE_TEXT.test(match) && PRIMARY_OR_ACCENT_FILL.test(match),
      ),
    );
    expect(hits).toEqual([]);
  });

  it('scans a meaningful number of files', () => {
    expect(FILES.length).toBeGreaterThan(100);
  });
});
