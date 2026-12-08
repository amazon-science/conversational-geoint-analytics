/**
 * Inline code in rendered markdown.
 *
 * @tailwindcss/typography wraps every inline `code` element in literal
 * backtick pseudo-elements. The theme already draws inline code as a tinted
 * chip, so the backticks show up as stray characters around every identifier
 * in a chat answer. The prose theme must blank both pseudo-elements.
 */

import config from '../tailwind.config';

type TypographyCss = Record<string, Record<string, string>>;

const proseCss = (): TypographyCss => {
  const typography = config.theme?.extend?.typography as {
    DEFAULT: { css: TypographyCss };
  };
  return typography.DEFAULT.css;
};

describe('prose inline code', () => {
  it.each(['code::before', 'code::after'])(
    'draws no backtick in %s',
    (selector) => {
      expect(proseCss()[selector]).toEqual({ content: 'none' });
    },
  );
});
