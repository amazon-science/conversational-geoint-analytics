export const MAIN_CONTENT_ID = 'main-content';

/**
 * "Skip to main content" link: the first tab stop on every page, invisible
 * until focused. Lets keyboard and screen-reader users bypass the header and
 * navigation. Pair with `id={MAIN_CONTENT_ID}` and `tabIndex={-1}` on <main>.
 */
export function SkipLink() {
  return (
    <a
      href={`#${MAIN_CONTENT_ID}`}
      className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-[100] focus:rounded-md focus:bg-popover focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-popover-foreground focus:shadow-lg focus:ring-2 focus:ring-primary"
    >
      Skip to main content
    </a>
  );
}
