/**
 * ESLint Flat Config for Next.js 16 + ESLint 10
 *
 * eslint-config-next's bundled Babel parser is incompatible with ESLint 10
 * (missing scopeManager.addGlobals). This config uses typescript-eslint as the
 * parser and applies @next/eslint-plugin-next rules directly.
 *
 * @see https://nextjs.org/docs/app/guides/upgrading/version-16
 */

import { globalIgnores } from 'eslint/config';
import tseslint from 'typescript-eslint';
import nextPlugin from '@next/eslint-plugin-next';
import reactHooksPlugin from 'eslint-plugin-react-hooks';

export default tseslint.config(
  globalIgnores([
    '.next/**',
    'out/**',
    'build/**',
    'next-env.d.ts',
    'node_modules/**',
    'coverage/**',
    '.cache/**',
    'playwright-report/**',
    'test-results/**',
    'public/vendor/**',
  ]),
  // TypeScript files: typescript-eslint parser + recommended rules
  {
    files: ['**/*.ts', '**/*.tsx'],
    extends: [tseslint.configs.recommended],
    plugins: {
      '@next/next': nextPlugin,
      'react-hooks': reactHooksPlugin,
    },
    rules: {
      // Next.js core-web-vitals rules
      ...nextPlugin.configs['core-web-vitals'].rules,
      // React hooks
      ...reactHooksPlugin.configs.recommended.rules,
      // TypeScript overrides
      '@typescript-eslint/no-duplicate-enum-values': 'off',
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-require-imports': 'off',
      '@typescript-eslint/no-unused-vars': [
        'error',
        {
          argsIgnorePattern: '^_',
          varsIgnorePattern: '^_',
          caughtErrorsIgnorePattern: '^_',
        },
      ],
      // React 19 compiler rules - downgrade to warnings for now
      'react-hooks/set-state-in-effect': 'warn',
      'react-hooks/purity': 'warn',
      'react-hooks/static-components': 'warn',
      'react-hooks/globals': 'warn',
      'react-hooks/preserve-manual-memoization': 'warn',
      // crypto.randomUUID only exists in secure contexts (https/localhost).
      'no-restricted-properties': [
        'error',
        {
          object: 'crypto',
          property: 'randomUUID',
          message:
            'crypto.randomUUID is undefined in insecure contexts (plain-HTTP review envs). Use generateUUID from @fangorn/core instead.',
        },
      ],
    },
  },
  {
    // Ban useEffect in component files
    files: ['**/components/**/*.ts', '**/components/**/*.tsx', '**/app/**/*.ts', '**/app/**/*.tsx'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          paths: [
            {
              name: 'react',
              importNames: ['useEffect'],
              message:
                'useEffect is banned in component files. Use React Query for data fetching, useSyncExternalStore for subscriptions, ref callbacks for DOM, or a leaf hook in /hooks/.',
            },
          ],
        },
      ],
    },
  },
  {
    // Test files have different requirements
    files: ['**/__tests__/**/*.{ts,tsx}', '**/*.test.ts', '**/*.test.tsx'],
    rules: {
      '@typescript-eslint/no-unused-vars': 'warn',
      'react-hooks/purity': 'off',
      'react-hooks/globals': 'off',
    },
  },
  {
    // Mock files and config files
    files: ['**/__mocks__/**', '*.config.js', '*.config.mjs'],
    rules: {
      'import/no-anonymous-default-export': 'off',
    },
  },
  // JavaScript files (mocks, config)
  {
    files: ['**/*.js', '**/*.mjs', '**/*.cjs'],
    plugins: {
      '@next/next': nextPlugin,
    },
    rules: {
      ...nextPlugin.configs.recommended.rules,
    },
  },
);
