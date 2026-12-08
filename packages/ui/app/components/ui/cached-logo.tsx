'use client';

import { memo } from 'react';
import Image from 'next/image';
import { useTheme } from 'next-themes';

interface CachedLogoProps {
  className?: string;
  height?: number;
  width?: number;
  alt?: string;
  forceReload?: number | string;
}

const CachedLogoComponent = ({
  className = '',
  height = 20,
  width = 20,
  alt = 'Logo',
  forceReload = 0,
}: CachedLogoProps) => {
  const { resolvedTheme } = useTheme();

  // Add cache-busting query parameter when forceReload changes
  const logoSrc = `${
    resolvedTheme === 'dark' ? '/logo-dark.png' : '/logo-light.png'
  }${forceReload ? `?v=${forceReload}` : ''}`;

  return (
    <Image
      suppressHydrationWarning
      src={logoSrc}
      height={height}
      width={width}
      alt={alt}
      className={className}
      priority={true}
      unoptimized={false}
    />
  );
};

export const CachedLogo = memo(CachedLogoComponent, (prevProps, nextProps) => {
  // Return false (trigger re-render) if these props change
  return (
    prevProps.height === nextProps.height &&
    prevProps.width === nextProps.width &&
    prevProps.forceReload === nextProps.forceReload
  );
});
