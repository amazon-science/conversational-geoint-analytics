import { fileURLToPath } from 'url';
import { dirname, resolve } from 'path';
import { existsSync } from 'fs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const candidateRoot = resolve(__dirname, '../../..');
// Only use monorepo root when running inside the actual monorepo (local dev).
// In containers, __dirname is /app and ../../.. resolves to / which breaks resolution.
const monorepoRoot = existsSync(resolve(candidateRoot, 'pyproject.toml'))
  ? candidateRoot
  : __dirname;

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Disable React StrictMode -- deck.gl v9 double-initializes the WebGL
  // device under StrictMode, causing "maxTextureDimension2D" errors.
  // See: https://github.com/visgl/deck.gl/discussions/9857
  reactStrictMode: false,

  // Enable standalone output for Node.js server deployment
  output: 'standalone',

  // Set output file tracing root to monorepo root so node_modules are found
  outputFileTracingRoot: monorepoRoot,

  // Type errors do not block `next build`. Production source IS type-checked
  typescript: {
    ignoreBuildErrors: true,
  },

  // Disable image optimization if needed
  images: {
    unoptimized: true,
  },

  // Pipe browser console logs to server terminal for debugging
  logging: {
    browserToTerminal: true,
  },

  // Hide Next.js dev indicator unless UI_DEV_TOOLS_ENABLED=true
  devIndicators: process.env.UI_DEV_TOOLS_ENABLED === 'true' ? undefined : false,

  // SWC compiler optimizations
  compiler: {
    // Only remove console.debug in production, keep log/warn/error for observability
    removeConsole:
      process.env.NODE_ENV === 'production'
        ? { exclude: ['log', 'warn', 'error'] }
        : false,
  },

  // Note: modularizeImports removed for Next.js 16 Turbopack compatibility
  // Turbopack handles tree-shaking natively

  // Note: Security headers (CSP, HSTS, etc.) are set in proxy.ts
  // This allows for nonce-based CSP which requires per-request generation

  // Transpile workspace SDK packages that export raw TypeScript (no pre-build step)
  transpilePackages: ['@fangorn/core', '@fangorn/react', '@fangorn/plugins'],

  turbopack: {
    // In containerized dev (k8s hostPath mount), __dirname is /app and
    // monorepoRoot resolves to / — Turbopack can't find next/package.json.
    // Use __dirname so it works both locally and in containers.
    root: __dirname,
  },

  // Server external packages (native modules that shouldn't be bundled)
  serverExternalPackages: ['@valkey/valkey-glide'],

  // The in-app guide is read from disk at request time (lib/help/content.ts),
  // which file tracing can't see. Ship it in the standalone output.
  outputFileTracingIncludes: {
    '/help': ['./content/help/**/*'],
    '/help/images/[name]': ['./content/help/images/*'],
  },
};

export default nextConfig;
