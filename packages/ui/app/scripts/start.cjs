#!/usr/bin/env node

/**
 * Minimal startup script for production containers
 *
 * Logs the effective configuration and starts the Next.js server. All
 * configuration comes from environment variables set by the Helm chart.
 */

const { spawn } = require('child_process');

async function start() {
  console.log('Starting Chat Workbench UI...');
  console.log('Environment:', process.env.NODE_ENV || 'development');

  // Log final configuration (without secrets)
  console.log('Configuration:');
  console.log('  API_URI:', process.env.NEXT_PUBLIC_API_URI || 'not set');
  console.log('  JWT_SECRET:', process.env.JWT_SECRET ? '[SET]' : 'not set');

  // Check which auth providers are configured
  const providers = [];
  if (process.env.NEXT_PUBLIC_KEYCLOAK_CLIENT_ID) providers.push('keycloak');
  if (process.env.NEXT_PUBLIC_COGNITO_CLIENT_ID) providers.push('cognito');
  if (process.env.NEXT_PUBLIC_MICROSOFT_CLIENT_ID) providers.push('microsoft');
  console.log('  Auth Providers:', providers.length ? providers.join(', ') : 'none');

  // Start the Next.js server
  console.log('Starting Next.js server...');

  // Determine the correct command based on what's available
  let serverCommand = 'node';
  let serverArgs = [];

  if (require('fs').existsSync('/app/server.js')) {
    // Standalone Next.js build
    serverArgs = ['server.js'];
    console.log('Using standalone server');
  } else if (require('fs').existsSync('/app/.next')) {
    // Regular Next.js build
    serverArgs = ['node_modules/.bin/next', 'start'];
    console.log('Using next start');
  } else {
    console.error('ERROR: No Next.js build found!');
    console.error('Looking for /app/server.js or /app/.next');
    process.exit(1);
  }

  // Spawn the server process
  const server = spawn(serverCommand, serverArgs, {
    stdio: 'inherit',
    env: process.env
  });

  server.on('error', (error) => {
    console.error('Failed to start server:', error);
    process.exit(1);
  });

  server.on('exit', (code) => {
    console.log(`Server exited with code ${code}`);
    process.exit(code || 0);
  });
}

// Handle graceful shutdown
process.on('SIGTERM', () => {
  console.log('Received SIGTERM, shutting down gracefully...');
  process.exit(0);
});

process.on('SIGINT', () => {
  console.log('Received SIGINT, shutting down gracefully...');
  process.exit(0);
});

// Start the application
start().catch((error) => {
  console.error('Startup failed:', error);
  process.exit(1);
});
