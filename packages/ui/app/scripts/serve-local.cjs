#!/usr/bin/env node

/**
 * Local production-like server for testing the built Next.js standalone output.
 *
 * Usage:
 *   npm run build && npm run serve:local
 *   # or with custom port:
 *   PORT=4000 npm run serve:local
 *
 * This script:
 * 1. Locates the standalone server.js from the Next.js build output
 * 2. Copies static assets into the standalone directory (required by standalone mode)
 * 3. Starts the standalone Node.js server on the specified port
 *
 * Backend services (xylem, entmoot, etc.) are accessed via the k3s cluster
 * running on localhost:3000 — the UI's client-side fetch uses relative paths
 * (e.g., /xylem/api/v1/...) which the browser resolves against the current origin.
 * Since the standalone server runs on a different port, you need the cluster
 * gateway running to handle those requests. Use the browser's DevTools or a
 * reverse proxy if you need to route API calls from the standalone server port
 * to the cluster.
 *
 * For full end-to-end testing, run behind the cluster gateway:
 *   make dev  # starts cluster with gateway on :3000
 *   # Then in the ui helm values, point to the locally built standalone server
 *
 * For quick visual/build testing:
 *   npm run serve:local
 *   # Open http://localhost:4000 — static pages render, API calls need cluster
 */

const { spawn, execSync } = require('child_process');
const { existsSync, cpSync, mkdirSync } = require('fs');
const { join, resolve } = require('path');

const PORT = process.env.PORT || '4000';
const APP_DIR = resolve(__dirname, '..');
const STANDALONE_DIR = join(APP_DIR, '.next', 'standalone');
const STANDALONE_SERVER = join(STANDALONE_DIR, 'server.js');
const STATIC_SRC = join(APP_DIR, '.next', 'static');
const STATIC_DEST = join(STANDALONE_DIR, '.next', 'static');
const PUBLIC_SRC = join(APP_DIR, 'public');
const PUBLIC_DEST = join(STANDALONE_DIR, 'public');

function die(msg) {
    console.error(`\x1b[31mERROR:\x1b[0m ${msg}`);
    process.exit(1);
}

function info(msg) {
    console.log(`\x1b[36m→\x1b[0m ${msg}`);
}

// --- Validate build output exists ---
if (!existsSync(STANDALONE_SERVER)) {
    die(
        `Standalone server not found at ${STANDALONE_SERVER}\n` +
        '  Run "npm run build" first to generate the standalone output.'
    );
}

// --- Copy static assets into standalone dir (Next.js standalone requires this) ---
if (existsSync(STATIC_SRC)) {
    info('Copying .next/static → standalone/.next/static');
    mkdirSync(join(STANDALONE_DIR, '.next'), { recursive: true });
    cpSync(STATIC_SRC, STATIC_DEST, { recursive: true });
} else {
    console.warn('WARN: .next/static not found — CSS/JS may not load');
}

if (existsSync(PUBLIC_SRC)) {
    info('Copying public/ → standalone/public/');
    cpSync(PUBLIC_SRC, PUBLIC_DEST, { recursive: true });
}

// --- Set environment for local production testing ---
// FANGORN_LOCAL_DEV bypasses production-only guards (e.g., JWT_SECRET must
// come from AWS Secrets Manager in real production). NODE_ENV is baked into
// the standalone build at compile time so it can't be overridden at runtime.
const env = {
    ...process.env,
    FANGORN_LOCAL_DEV: process.env.FANGORN_LOCAL_DEV || 'true',
    PORT,
    HOSTNAME: '0.0.0.0',
    // Point API at the cluster gateway for backend services
    NEXT_PUBLIC_APP_URL: `http://localhost:${PORT}`,
    // These relative paths resolve client-side; they work when the browser
    // can reach the cluster gateway (e.g., via a proxy or same origin)
    NEXT_PUBLIC_FANGORN_API_URL: '/fangorn-api',
    NEXT_PUBLIC_ENTMOOT_URL: '/entmoot',
};

info(`Starting standalone server on port ${PORT}`);
info(`  Server: ${STANDALONE_SERVER}`);
info(`  CWD:    ${STANDALONE_DIR}`);
info('');
info('The standalone server serves the built Next.js app.');
info('Backend API calls use relative paths — for full functionality,');
info('either run behind the cluster gateway or use a reverse proxy.');
info('');

const server = spawn('node', ['server.js'], {
    cwd: STANDALONE_DIR,
    stdio: 'inherit',
    env,
});

server.on('error', (err) => {
    die(`Failed to start server: ${err.message}`);
});

server.on('exit', (code) => {
    if (code !== 0 && code !== null) {
        console.log(`Server exited with code ${code}`);
    }
    process.exit(code || 0);
});

// Graceful shutdown
process.on('SIGTERM', () => server.kill('SIGTERM'));
process.on('SIGINT', () => server.kill('SIGINT'));
