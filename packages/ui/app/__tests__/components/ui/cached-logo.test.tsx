/**
 * Contract for CachedLogo (components/ui/cached-logo.tsx):
 * - Renders an image whose source is theme-dependent: /logo-dark.png when the
 *   resolved theme is "dark", otherwise /logo-light.png (including when the
 *   theme is still unresolved).
 * - When `forceReload` is truthy it appends a cache-busting `?v=<forceReload>`
 *   query string to the source; when 0/falsy (the default) no query string.
 * - Passes through `alt` (default "Logo"), `height`/`width` (default 20),
 *   and `className` to the rendered image.
 * - Memoized: re-renders only when height, width, or forceReload change —
 *   changes to other props alone (e.g. alt) do not produce new output.
 */

import { render, screen } from '@testing-library/react';
import { CachedLogo } from '@/components/ui/cached-logo';

let mockResolvedTheme: string | undefined = 'light';

jest.mock('next-themes', () => ({
  useTheme: () => ({ resolvedTheme: mockResolvedTheme }),
}));

// next/image is a framework boundary; render it as a plain img so the
// computed src/alt/dimensions are observable.
jest.mock('next/image', () => ({
  __esModule: true,
  default: (props: Record<string, unknown>) => {
    const { priority: _p, unoptimized: _u, ...rest } = props;
    // eslint-disable-next-line @next/next/no-img-element
    return <img {...(rest as React.ImgHTMLAttributes<HTMLImageElement>)} />;
  },
}));

describe('CachedLogo', () => {
  beforeEach(() => {
    mockResolvedTheme = 'light';
  });

  it('renders the light logo when the resolved theme is light', () => {
    render(<CachedLogo />);
    const img = screen.getByRole('img', { name: 'Logo' });
    expect(img).toHaveAttribute('src', '/logo-light.png');
  });

  it('renders the dark logo when the resolved theme is dark', () => {
    mockResolvedTheme = 'dark';
    render(<CachedLogo />);
    expect(screen.getByRole('img')).toHaveAttribute('src', '/logo-dark.png');
  });

  it('falls back to the light logo when the theme is not yet resolved', () => {
    mockResolvedTheme = undefined;
    render(<CachedLogo />);
    expect(screen.getByRole('img')).toHaveAttribute('src', '/logo-light.png');
  });

  it('appends a cache-busting query only when forceReload is truthy', () => {
    const { rerender } = render(<CachedLogo forceReload={0} />);
    expect(screen.getByRole('img')).toHaveAttribute('src', '/logo-light.png');

    rerender(<CachedLogo forceReload={42} />);
    expect(screen.getByRole('img')).toHaveAttribute(
      'src',
      '/logo-light.png?v=42',
    );
  });

  it('passes alt, dimensions and className through to the image', () => {
    render(
      <CachedLogo alt="Fangorn" height={32} width={48} className="my-logo" />,
    );
    const img = screen.getByRole('img', { name: 'Fangorn' });
    expect(img).toHaveAttribute('height', '32');
    expect(img).toHaveAttribute('width', '48');
    expect(img).toHaveClass('my-logo');
  });

  it('uses defaults: alt "Logo" and 20x20', () => {
    render(<CachedLogo />);
    const img = screen.getByRole('img', { name: 'Logo' });
    expect(img).toHaveAttribute('height', '20');
    expect(img).toHaveAttribute('width', '20');
  });

  it('memo: skips re-render when only alt changes', () => {
    const { rerender } = render(<CachedLogo alt="first" />);
    expect(screen.getByRole('img', { name: 'first' })).toBeInTheDocument();

    rerender(<CachedLogo alt="second" />);
    // height/width/forceReload unchanged -> comparator says equal -> stale alt
    expect(screen.getByRole('img', { name: 'first' })).toBeInTheDocument();
  });

  it.each([
    ['height', { height: 99 }],
    ['width', { width: 99 }],
    ['forceReload', { forceReload: 7 }],
  ])('memo: re-renders when %s changes', (_name, changed) => {
    const { rerender } = render(<CachedLogo alt="first" />);
    rerender(<CachedLogo alt="second" {...changed} />);
    expect(screen.getByRole('img', { name: 'second' })).toBeInTheDocument();
  });
});
