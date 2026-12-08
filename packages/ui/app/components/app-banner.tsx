'use client';

import { useRuntimeConfig } from '@/components/providers/runtime-config-provider';

/**
 * Persistent, deployment-configured banner.
 *
 * Renders a short line of text (e.g. "DEVELOPMENT", "STAGING") across the top
 * — and optionally the bottom — of every screen. The text, background color
 * and footer flag come from runtime config (see `lib/runtime-config.ts`), so a
 * single image can be promoted across environments without a rebuild. With no
 * text configured nothing renders.
 *
 * Display-only: it does not enforce access control or redact anything.
 */

const DEFAULT_BG = '#4b5563'; // gray-600
const LIGHT_FG = '#ffffff';
const DARK_FG = '#000000';

/**
 * Pick black or white text for legibility on a background. Only hex colors
 * (#rgb or #rrggbb) can be measured; anything else (named colors, rgb(),
 * hsl()) gets white text.
 */
function foregroundFor(bg: string): string {
  const hex = bg.trim().replace(/^#/, '');
  const full = /^[0-9a-f]{3}$/i.test(hex)
    ? hex.replace(/./g, (c) => c + c)
    : hex;
  if (!/^[0-9a-f]{6}$/i.test(full)) {
    return LIGHT_FG;
  }
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
  // Perceived brightness (ITU-R BT.601 luma), 0-255.
  const luma = 0.299 * r + 0.587 * g + 0.114 * b;
  return luma > 150 ? DARK_FG : LIGHT_FG;
}

/** A single banner bar. Kept internal; consumers use the exports below. */
function BannerBar({ text, color }: { text: string; color: string | null }) {
  const label = text.trim();
  if (!label) {
    return null;
  }
  const bg = color?.trim() ? color.trim() : DEFAULT_BG;

  return (
    <div
      role="note"
      aria-label={label}
      className="flex min-h-5 shrink-0 select-none items-center justify-center px-2 py-px text-center text-[11px] leading-[14px] font-bold uppercase tracking-[2px]"
      style={{ backgroundColor: bg, color: foregroundFor(bg) }}
    >
      {label}
    </div>
  );
}

/** Banner mounted at the top of the app shell. */
export function AppBanner() {
  const { bannerText, bannerColor } = useRuntimeConfig();
  return <BannerBar text={bannerText} color={bannerColor} />;
}

/**
 * Optional banner mounted at the bottom of the app shell. Renders only when
 * `bannerFooter` is enabled in runtime config.
 */
export function AppBannerFooter() {
  const { bannerText, bannerColor, bannerFooter } = useRuntimeConfig();
  if (!bannerFooter) {
    return null;
  }
  return <BannerBar text={bannerText} color={bannerColor} />;
}
