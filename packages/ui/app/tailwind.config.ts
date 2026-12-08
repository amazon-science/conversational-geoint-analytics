import type { Config } from 'tailwindcss';

const config: Config = {
  darkMode: 'class',
  content: [
    './pages/**/*.{ts,tsx}',
    './components/**/*.{ts,tsx}',
    './app/**/*.{ts,tsx}',
    './src/**/*.{ts,tsx}',
  ],
  prefix: '',
  theme: {
    container: {
      center: true,
      padding: '2rem',
      screens: {
        '2xl': '1400px',
      },
    },
    extend: {
      fontFamily: {
        sans: [
          'var(--font-ibm-plex-sans)',
          'IBM Plex Sans',
          '-apple-system',
          'BlinkMacSystemFont',
          'Segoe UI',
          'Roboto',
          'Helvetica',
          'Arial',
          'sans-serif',
        ],
        mono: [
          'var(--font-ibm-plex-mono)',
          'IBM Plex Mono',
          'Menlo',
          'Monaco',
          'Courier New',
          'monospace',
        ],
      },
      colors: {
        border: 'hsl(var(--border))',
        input: 'hsl(var(--input))',
        control: 'hsl(var(--control-border))',
        ring: 'hsl(var(--ring))',
        background: 'hsl(var(--background))',
        foreground: 'hsl(var(--foreground))',
        primary: {
          DEFAULT: 'hsl(var(--primary))',
          foreground: 'hsl(var(--primary-foreground))',
          text: 'hsl(var(--primary-text))',
        },
        secondary: {
          DEFAULT: 'hsl(var(--secondary))',
          foreground: 'hsl(var(--secondary-foreground))',
        },
        destructive: {
          DEFAULT: 'hsl(var(--destructive))',
          foreground: 'hsl(var(--destructive-foreground))',
          text: 'hsl(var(--destructive-text))',
        },
        muted: {
          DEFAULT: 'hsl(var(--muted))',
          foreground: 'hsl(var(--muted-foreground))',
        },
        accent: {
          DEFAULT: 'hsl(var(--accent))',
          foreground: 'hsl(var(--accent-foreground))',
          hover: 'hsl(var(--accent-hover))',
        },
        popover: {
          DEFAULT: 'hsl(var(--popover))',
          foreground: 'hsl(var(--popover-foreground))',
        },
        card: {
          DEFAULT: 'hsl(var(--card))',
          foreground: 'hsl(var(--card-foreground))',
        },
        // Semantic surface colors
        surface: {
          DEFAULT: 'hsl(var(--surface))',
          secondary: 'hsl(var(--surface-secondary))',
          tertiary: 'hsl(var(--surface-tertiary))',
          elevated: 'hsl(var(--surface-elevated))',
          accent: 'hsl(var(--surface-accent))',
          inverse: 'hsl(var(--surface-inverse))',
        },
        // Semantic content colors
        content: {
          primary: 'hsl(var(--content-primary))',
          secondary: 'hsl(var(--content-secondary))',
          tertiary: 'hsl(var(--content-tertiary))',
          muted: 'hsl(var(--content-muted))',
        },
        // Border hierarchy
        'border-subtle': 'hsla(var(--border-subtle))',
        'border-medium': 'hsla(var(--border-medium))',
        'border-strong': 'hsla(var(--border-strong))',
        // Status colors
        success: {
          DEFAULT: 'hsl(var(--success))',
          foreground: 'hsl(var(--success-foreground))',
          text: 'hsl(var(--success-text))',
          subtle: 'hsl(var(--success-subtle))',
        },
        warning: {
          DEFAULT: 'hsl(var(--warning))',
          foreground: 'hsl(var(--warning-foreground))',
          text: 'hsl(var(--warning-text))',
          subtle: 'hsl(var(--warning-subtle))',
        },
        info: {
          DEFAULT: 'hsl(var(--info))',
          foreground: 'hsl(var(--info-foreground))',
          text: 'hsl(var(--info-text))',
          subtle: 'hsl(var(--info-subtle))',
        },
        error: {
          DEFAULT: 'hsl(var(--error))',
          foreground: 'hsl(var(--error-foreground))',
          text: 'hsl(var(--error-text))',
          subtle: 'hsl(var(--error-subtle))',
        },
        neutral: {
          DEFAULT: 'hsl(var(--neutral))',
          foreground: 'hsl(var(--neutral-foreground))',
          subtle: 'hsl(var(--neutral-subtle))',
        },
        // Chrome — app bar, gutters, pills
        chrome: {
          DEFAULT: 'hsl(var(--chrome-bg))',
          border: 'hsl(var(--chrome-border))',
          pill: 'hsl(var(--chrome-pill))',
          text: 'hsl(var(--chrome-text))',
        },
        // Component-specific colors
        sidebar: {
          background: 'hsl(var(--sidebar-background))',
          hover: 'hsl(var(--sidebar-item-hover))',
          active: 'hsl(var(--sidebar-item-active))',
        },
        chat: {
          user: 'hsl(var(--chat-bubble-user))',
          assistant: 'hsl(var(--chat-bubble-assistant))',
        },
        document: {
          background: 'hsl(var(--document-background))',
          border: 'hsl(var(--document-border))',
        },
        'button-default': {
          DEFAULT: 'hsl(var(--button-default))',
          hover: 'hsl(var(--button-default-hover))',
          foreground: 'hsl(var(--button-default-foreground))',
        },
        'viewport-content': 'hsl(var(--viewport-content))',
        'viewport-header': 'hsl(var(--viewport-header))',
        'viewport-header-border': 'hsl(var(--viewport-header-border))',
        'viewport-border': 'hsl(var(--viewport-border))',
        'viewport-surface': 'hsl(var(--viewport-surface))',
        'app-header': 'hsl(var(--app-header))',
        'app-header-menu': 'hsl(var(--app-header-menu))',
        'app-header-menu-border': 'hsl(var(--app-header-menu-border))',
        'workspace-bg': 'hsl(var(--workspace-bg))',
      },
      stroke: {
        // Map all our colors to stroke colors
        border: 'hsl(var(--border))',
        foreground: 'hsl(var(--foreground))',
        primary: 'hsl(var(--primary))',
        secondary: 'hsl(var(--secondary))',
        destructive: 'hsl(var(--destructive))',
        muted: 'hsl(var(--muted))',
        accent: 'hsl(var(--accent))',
        // Content colors for stroke
        'content-primary': 'hsl(var(--content-primary))',
        'content-secondary': 'hsl(var(--content-secondary))',
        'content-tertiary': 'hsl(var(--content-tertiary))',
        'content-muted': 'hsl(var(--content-muted))',
        // Status colors for stroke
        success: 'hsl(var(--success))',
        warning: 'hsl(var(--warning))',
        info: 'hsl(var(--info))',
        error: 'hsl(var(--error))',
        neutral: 'hsl(var(--neutral))',
      },
      borderColor: {
        DEFAULT: 'hsla(var(--border))',
        subtle: 'hsla(var(--border-subtle))',
        medium: 'hsla(var(--border-medium))',
        strong: 'hsla(var(--border-strong))',
      },
      borderRadius: {
        lg: 'var(--radius)',
        md: 'calc(var(--radius) - 2px)',
        sm: 'calc(var(--radius) - 4px)',
      },
      boxShadow: {
        light: 'var(--shadow-light)',
        medium: 'var(--shadow-medium)',
        heavy: 'var(--shadow-heavy)',
      },
      keyframes: {
        'accordion-down': {
          from: { height: '0' },
          to: { height: 'var(--radix-accordion-content-height)' },
        },
        'accordion-up': {
          from: { height: 'var(--radix-accordion-content-height)' },
          to: { height: '0' },
        },
        'fade-in': {
          from: { opacity: '0' },
          to: { opacity: '1' },
        },
        'fade-out': {
          from: { opacity: '1' },
          to: { opacity: '0' },
        },
        'slide-in': {
          from: { transform: 'translateY(10px)', opacity: '0' },
          to: { transform: 'translateY(0)', opacity: '1' },
        },
        'slide-out': {
          from: { transform: 'translateY(0)', opacity: '1' },
          to: { transform: 'translateY(10px)', opacity: '0' },
        },
        'slide-in-right': {
          from: { transform: 'translateX(100%)' },
          to: { transform: 'translateX(0)' },
        },
        'slide-in-left': {
          from: { transform: 'translateX(-20px)', opacity: '0' },
          to: { transform: 'translateX(0)', opacity: '1' },
        },
        pulse: {
          '0%, 100%': { opacity: '1' },
          '50%': { opacity: '0.5' },
        },
        'pulse-subtle': {
          '0%': { boxShadow: '0 0 0 0 rgba(0, 0, 0, 0.05)' },
          '70%': { boxShadow: '0 0 0 6px rgba(0, 0, 0, 0)' },
          '100%': { boxShadow: '0 0 0 0 rgba(0, 0, 0, 0)' },
        },
        shimmer: {
          '0%': { backgroundPosition: '-200% 0' },
          '100%': { backgroundPosition: '200% 0' },
        },
        ripple: {
          '0%': { transform: 'scale(0)', opacity: '1' },
          '100%': { transform: 'scale(4)', opacity: '0' },
        },
        bounce: {
          '0%, 100%': { transform: 'translateY(0)' },
          '50%': { transform: 'translateY(-5px)' },
        },
        dash: {
          to: { strokeDashoffset: '-8' },
        },
      },
      animation: {
        'accordion-down': 'accordion-down 0.2s ease-out',
        'accordion-up': 'accordion-up 0.2s ease-out',
        'fade-in': 'fade-in 0.3s ease-in-out',
        'fade-out': 'fade-out 0.3s ease-in-out',
        'slide-in': 'slide-in 0.4s ease-out',
        'slide-out': 'slide-out 0.4s ease-in',
        'slide-in-right': 'slide-in-right 0.3s ease-in-out',
        'slide-in-left': 'slide-in-left 0.3s ease-in-out',
        pulse: 'pulse 2s ease-in-out infinite',
        'pulse-subtle': 'pulse-subtle 2s infinite',
        shimmer: 'shimmer 2s infinite',
        ripple: 'ripple 0.6s linear',
        bounce: 'bounce 1s ease-in-out infinite',
        dash: 'dash 0.7s linear infinite',
      },
      transitionDuration: {
        '400': '400ms',
        '600': '600ms',
      },
      transitionTimingFunction: {
        'bounce-in': 'cubic-bezier(0.175, 0.885, 0.32, 1.275)',
        'bounce-out': 'cubic-bezier(0.68, -0.55, 0.265, 1.55)',
      },
      typography: {
        DEFAULT: {
          css: {
            maxWidth: '100ch',
            color: 'hsl(var(--foreground))',
            a: {
              color: 'hsl(var(--primary-text))',
              '&:hover': {
                color: 'hsl(var(--primary-text))',
              },
            },
            pre: {
              backgroundColor: 'transparent',
              '--tw-prose-pre-bg': 'transparent',
            },
            code: {
              color: 'hsl(var(--primary-text))',
              backgroundColor: 'hsl(var(--muted))',
              padding: '0.2em 0.4em',
              borderRadius: '0.25rem',
              fontWeight: '500',
              fontFamily: 'IBM Plex Mono, Menlo, Monaco, monospace',
            },
            'code::before': { content: 'none' },
            'code::after': { content: 'none' },
            h1: {
              fontWeight: '600',
              letterSpacing: '-0.025em',
            },
            h2: {
              fontWeight: '600',
              letterSpacing: '-0.025em',
            },
            h3: {
              fontWeight: '500',
            },
            h4: {
              fontWeight: '500',
            },
          },
        },
      },
    },
  },
  plugins: [require('tailwindcss-animate'), require('@tailwindcss/typography')],
};

export default config;
