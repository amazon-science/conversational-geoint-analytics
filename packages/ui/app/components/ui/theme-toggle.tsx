'use client';

import React from 'react';
import { Moon, Sun } from 'lucide-react';
import { useTheme } from 'next-themes';



export function ThemeToggle() {
  // resolvedTheme, not theme: with defaultTheme="system" the raw theme is
  // "system", so keying off it mislabels the button and makes the first
  // click a no-op when the system preference is dark.
  const { setTheme, resolvedTheme } = useTheme();
  const [mounted, setMounted] = React.useState(false);

  // next-themes resolves the theme client-side only; render a stable
  // placeholder until mounted to avoid a hydration mismatch.
  React.useEffect(() => setMounted(true), []);
  if (!mounted) {
    return (
      <button
        title="Toggle theme"
        className="relative flex items-center gap-[6px] text-[10px] font-medium px-3 py-1.5 rounded-[4px] bg-white/10 text-white/80"
      >
        <Sun className="h-3 w-3" />
        <span>Theme</span>
      </button>
    );
  }

  const isDark = resolvedTheme === 'dark';
  return (
    <button
      onClick={() => setTheme(isDark ? 'light' : 'dark')}
      title="Toggle theme"
      className="relative flex items-center gap-[6px] text-[10px] font-medium px-3 py-1.5 rounded-[4px] bg-white/10 text-white/80 hover:bg-white/20 hover:text-white transition-colors"
    >
      <Sun className="h-3 w-3 rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
      <Moon className="absolute left-3 h-3 w-3 rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100" />
      <span>{isDark ? 'Dark' : 'Light'}</span>
    </button>
  );
}
