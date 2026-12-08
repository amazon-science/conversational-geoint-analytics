/**
 * Contract of stripEnclosingFence (lib/utils/strip-enclosing-fence.ts):
 *
 * Display-layer defense for artifacts whose stored content is wrapped in a
 * markdown code fence (```html … ```). The generator now strips these at
 * persist time, but artifacts created before that fix still carry fences —
 * the HTML viewer would render a literal ```html line at the top of the
 * iframe. Mirrors the server's rule: strip only a single fence enclosing
 * the WHOLE payload; for markdown only when tagged markdown/md.
 */
import { stripEnclosingFence } from '@/lib/utils/strip-enclosing-fence';

describe('stripEnclosingFence', () => {
  it('strips a language-tagged fence around html', () => {
    const raw = '```html\n<!DOCTYPE html>\n<html><body>hi</body></html>\n```';
    expect(stripEnclosingFence(raw, 'html')).toBe(
      '<!DOCTYPE html>\n<html><body>hi</body></html>',
    );
  });

  it('strips a bare fence around svg', () => {
    expect(stripEnclosingFence('```\n<svg></svg>\n```', 'svg')).toBe('<svg></svg>');
  });

  it('tolerates surrounding whitespace', () => {
    expect(stripEnclosingFence('\n```html\n<p>x</p>\n```\n\n', 'html')).toBe('<p>x</p>');
  });

  it('leaves unfenced content untouched', () => {
    const raw = '<!DOCTYPE html>\n<html></html>';
    expect(stripEnclosingFence(raw, 'html')).toBe(raw);
  });

  it('leaves interior fences in markdown alone', () => {
    const raw = "# Report\n\n```python\nprint('hi')\n```\n\nDone.";
    expect(stripEnclosingFence(raw, 'markdown')).toBe(raw);
  });

  it('strips a markdown-tagged fence around a markdown report', () => {
    const inner = "# Report\n\n```python\nprint('hi')\n```";
    expect(stripEnclosingFence(`\`\`\`markdown\n${inner}\n\`\`\``, 'markdown')).toBe(inner);
  });

  it('does not strip a real leading code block from a markdown report', () => {
    const raw = "```python\nprint('hi')\n```";
    expect(stripEnclosingFence(raw, 'markdown')).toBe(raw);
  });

  it('handles empty and fence-only strings without throwing', () => {
    expect(stripEnclosingFence('', 'html')).toBe('');
    expect(stripEnclosingFence('```', 'html')).toBe('```');
    expect(stripEnclosingFence('```html\n```', 'html')).toBe('');
  });
});
